package agent

// The bounds of the loop: at most MaxRunning orders at once and one per VM, an order that comes again while it runs
// is not begun twice, a fetch that fails waits for the next round, only a refusal of ResultFinal ends a result, and the
// memory of results keeps the newest Remembered.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/hub"
	"github.com/DFXswiss/agent/launcher/internal/orders"
)

func TestAtMostFourOrdersRunAndOnePerVM(t *testing.T) {
	w := newWorld(t)
	var deletes []string
	var stop string
	for i := 0; i < MaxRunning+1; i++ {
		vm := fmt.Sprintf("vm-000051%02d", i)
		os.MkdirAll(filepath.Join(w.agent.Config.LimaHome(), vm), 0o700)
		deletes = append(deletes, w.order(t, "delete", map[string]any{"vm_id": vm}))
		if i == 0 {
			// the VM of the first delete is busy while it runs: this stop waits although places are free
			stop = w.order(t, "stop", map[string]any{"vm_id": vm})
		}
	}
	w.agent.Round(context.Background())
	if running := w.agent.Running(); running != MaxRunning {
		t.Fatalf("%d orders run", running)
	}
	// a second fetch while they run begins none of them again
	w.agent.Round(context.Background())
	if running := w.agent.Running(); running != MaxRunning {
		t.Fatalf("%d orders run after a second fetch", running)
	}
	w.hub.mu.Lock()
	early := len(w.hub.results[deletes[MaxRunning]]) + len(w.hub.results[stop])
	w.hub.mu.Unlock()
	if early != 0 {
		t.Fatal("an order beyond the bound or on a busy VM ran")
	}
	w.settle(t)
	for _, id := range deletes {
		if got := w.result(t, id); got.Outcome != "done" {
			t.Fatalf("%s: %+v", id, got)
		}
	}
	if got := faultOf(w.result(t, stop)); got != "not_found" {
		t.Fatalf("the stop after the delete gave %q", got)
	}
	if strings.Count(calls(t, w), " delete ") != MaxRunning+1 {
		t.Fatalf("calls:\n%s", calls(t, w))
	}
}

// failingFetch fails the fetch of the orders and nothing else.
type failingFetch struct{ *fakeHub }

func (f failingFetch) Call(ctx context.Context, method, target string, body any, into any) error {
	if method == "GET" && target == OrdersTarget {
		return errors.New("hub: connection reset")
	}
	return f.fakeHub.Call(ctx, method, target, body, into)
}

func TestAFetchThatFailsBeginsNothingAndTheNextRoundTriesAgain(t *testing.T) {
	w := newWorld(t)
	id := w.order(t, "stop", map[string]any{"vm_id": "vm-000000ff"})
	w.agent.Hub = failingFetch{w.hub}
	w.agent.Round(context.Background())
	if w.agent.Running() != 0 || len(w.hub.results[id]) != 0 {
		t.Fatal("an order began without a fetch")
	}
	w.agent.Hub = w.hub
	w.settle(t)
	if faultOf(w.result(t, id)) != "not_found" {
		t.Fatal("the next round did not take the order")
	}
}

// refusing answers the report without open orders and refuses every result for good (an order of another device,
// 404).
type refusing struct{ calls int }

func (r *refusing) Call(_ context.Context, method, target string, _ any, into any) error {
	r.calls++
	if strings.HasSuffix(target, "/result") {
		return &hub.Refusal{Status: 404, Code: "not_found"}
	}
	return json.Unmarshal([]byte(`{"open_orders":0}`), into)
}

func TestAResultTheHubRefusesForGoodIsNotSentAgain(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	hubDouble := &refusing{}
	w.agent.Hub = hubDouble
	w.agent.record("0193002d-0000-7000-8000-000000000801", done())
	w.agent.Round(context.Background())
	w.agent.mu.Lock()
	waiting := len(w.agent.outbox)
	w.agent.mu.Unlock()
	if waiting != 0 || hubDouble.calls != 2 {
		t.Fatalf("%d waiting after %d calls", waiting, hubDouble.calls)
	}
	records, _ := w.agent.Log.Records()
	if !strings.Contains(string(records[len(records)-1]), `"refused":"hub refused: 404 not_found"`) {
		t.Fatalf("%s", records[len(records)-1])
	}
}

// refusingWith answers the report without open orders and every result with its refusal.
type refusingWith struct{ refusal *hub.Refusal }

func (r refusingWith) Call(_ context.Context, _, target string, _ any, into any) error {
	if strings.HasSuffix(target, "/result") {
		return r.refusal
	}
	return json.Unmarshal([]byte(`{"open_orders":0}`), into)
}

// Only a refusal of ResultFinal shows that the hub will never hold a result: a nonce the hub saw, a key, a right or a
// body it refuses, or a code of another status, shows nothing about it, so the result waits - also across a restart -
// and the hub gets the same result once it takes it; a refusal of ResultFinal ends it, also across a restart.
func TestAResultARefusalShowsNothingAboutWaitsAcrossARestart(t *testing.T) {
	text := "FATA[0000] the disk is full"
	for _, c := range []struct {
		refusal *hub.Refusal
		waits   bool
	}{
		{&hub.Refusal{Status: 401, Code: "nonce_replayed"}, true},
		{&hub.Refusal{Status: 401, Code: "unknown_key"}, true},
		{&hub.Refusal{Status: 403, Code: "forbidden"}, true},
		{&hub.Refusal{Status: 400, Code: "invalid_request"}, true},
		{&hub.Refusal{Status: 404, Code: "unknown"}, true},
		{&hub.Refusal{Status: 409, Code: "not_found"}, true},
		{&hub.Refusal{Status: ResultFinalStatus, Code: ResultFinal[0]}, false},
	} {
		w := newWorld(t)
		w.withLog(t)
		id := "0193002d-0000-7000-8000-000000000803"
		w.agent.Hub = refusingWith{c.refusal}
		w.agent.record(id, failed(orders.Limactl, &text))
		w.agent.Round(context.Background())
		next := w.again(t)
		next.mu.Lock()
		_, waits := next.outbox[id]
		next.mu.Unlock()
		if waits != c.waits {
			t.Errorf("%v: the result waits %v after a restart", c.refusal, waits)
			continue
		}
		next.Hub = w.hub
		next.Round(context.Background())
		w.hub.mu.Lock()
		got := w.hub.results[id]
		w.hub.mu.Unlock()
		switch {
		case !c.waits && len(got) != 0:
			t.Errorf("%v: a result the hub refused for good was sent again", c.refusal)
		case c.waits && (len(got) != 1 || faultOf(got[0]) != "limactl" || got[0].Tail == nil || *got[0].Tail != text):
			t.Errorf("%v: the hub got %+v", c.refusal, got)
		}
	}
}

// waitingOrder is the IDs of the waiting results of a, in the order they are sent.
func waitingOrder(a *Agent) []string {
	a.mu.Lock()
	defer a.mu.Unlock()
	ids := make([]string, 0, len(a.outbox))
	for id := range a.outbox {
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool { return a.outbox[ids[i]].place < a.outbox[ids[j]].place })
	return ids
}

// A refusal that shows nothing about a result puts it behind the other waiting results, so it never holds them back:
// with one result more than a round posts, every posted one is refused and goes behind, in its order, the one the
// round did not reach, which comes first in the next round. An answer outside its contract does the same, round after
// round, and every restart between them finds the results in the order they had; the hub then gets each one once.
func TestAResultARefusalShowsNothingAboutGoesBehindTheOthers(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	ids := make([]string, MaxResultsPerRound+1)
	for i := range ids {
		ids[i] = fmt.Sprintf("0193002d-0000-7000-8000-%012d", 804+i)
		w.agent.record(ids[i], done())
	}
	w.agent.Hub = refusingWith{&hub.Refusal{Status: 401, Code: "nonce_replayed"}}
	w.agent.Round(context.Background())
	w.agent.mu.Lock()
	places := make([]uint64, len(ids))
	for i, id := range ids {
		places[i] = w.agent.outbox[id].place
	}
	w.agent.mu.Unlock()
	unreached := places[len(ids)-1]
	for i := range len(ids) - 1 {
		if places[i] <= unreached {
			t.Fatalf("the refused result %d kept its place before the one the round did not reach: %v", i, places)
		}
		if i > 0 && places[i] <= places[i-1] {
			t.Fatalf("the refused results changed their order among themselves: %v", places)
		}
	}
	want := waitingOrder(w.agent)
	next := w.again(t)
	if got := waitingOrder(next); !slices.Equal(got, want) {
		t.Fatalf("a restart changed the order of the waiting results: %v, before %v", got, want)
	}
	listed := answering{report: `{"open_orders":0}`, orders: `{"orders":[],"report_s":15}`}
	for _, answer := range []string{`{"state":"done","extra":1}`, `{"state":"queued"}`, `{"state":"done","extra":1}`} {
		next.Hub = stating{answering: listed, result: answer}
		before := waitingOrder(next)
		next.Round(context.Background())
		after := waitingOrder(next)
		behind := append(slices.Clone(before[MaxResultsPerRound:]), before[:MaxResultsPerRound]...)
		if !slices.Equal(after, behind) {
			t.Fatalf("%s: the results answered outside the contract did not go behind: %v, before %v", answer, after,
				before)
		}
		next = w.again(t)
		if got := waitingOrder(next); !slices.Equal(got, after) {
			t.Fatalf("%s: a restart changed the order of the waiting results: %v, before %v", answer, got, after)
		}
	}
	next.Hub = w.hub
	next.Round(context.Background())
	next.Round(context.Background())
	for _, id := range ids {
		if got := w.results(id); len(got) != 1 || got[0].Outcome != "done" {
			t.Fatalf("%s: the hub got %+v", id, got)
		}
	}
	if waiting := waitingOrder(next); len(waiting) != 0 {
		t.Fatalf("%v still wait", waiting)
	}
}

// withholding answers the report and the orders route like the hub double and refuses every result with a refusal
// that shows nothing about it, so the results the launcher holds for the hub never end.
type withholding struct{ *fakeHub }

func (h withholding) Call(ctx context.Context, method, target string, body any, into any) error {
	if strings.HasSuffix(target, "/result") {
		return &hub.Refusal{Status: 401, Code: "nonce_replayed"}
	}
	return h.fakeHub.Call(ctx, method, target, body, into)
}

// outstandingOf is the results of a that wait for the hub and the orders that run.
func outstandingOf(a *Agent) int {
	a.mu.Lock()
	defer a.mu.Unlock()
	return len(a.running) + len(a.outbox)
}

// While the hub refuses every result, the hub hands out more orders than the memory of results holds (Remembered):
// the launcher takes orders only while fewer than OpenOrdersMax results wait or run, the others stay at the hub and the
// log names them (order_held); no waiting result is dropped, also not by a restart, and once the hub takes the results
// it gets each one once and the orders held come again and are taken.
func TestOrdersBeyondTheOutstandingBoundStayAtTheHub(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	w.agent.Hub = withholding{w.hub}
	var first []string
	for batch := 0; batch*OpenOrdersMax <= Remembered; batch++ {
		w.hub.mu.Lock()
		w.hub.orders = nil
		w.hub.mu.Unlock()
		for i := range OpenOrdersMax {
			id := w.order(t, "stop", map[string]any{"vm_id": fmt.Sprintf("vm-%08x", batch*OpenOrdersMax+i)})
			if batch == 0 {
				first = append(first, id)
			}
		}
		for range OpenOrdersMax/MaxRunning + 1 {
			w.agent.Round(context.Background())
			w.idle(t)
			if count := outstandingOf(w.agent); count > OpenOrdersMax {
				t.Fatalf("%d results outstanding", count)
			}
		}
	}
	if w.serial <= Remembered {
		t.Fatalf("only %d orders were handed out", w.serial)
	}
	if !logged(t, w, `"event":"order_held"`, `"outstanding":32`) {
		t.Fatal("no order held at the bound was noted")
	}
	next := w.again(t)
	waiting := waitingOrder(next)
	slices.Sort(waiting)
	if !slices.Equal(waiting, first) {
		t.Fatalf("after a restart %d results wait, not the %d of the first orders", len(waiting), len(first))
	}
	next.Hub = w.hub
	w.hub.mu.Lock()
	w.hub.firstEnds = true
	held := slices.Clone(w.hub.orders)
	w.hub.mu.Unlock()
	w.settle(t)
	for _, id := range first {
		if got := w.results(id); len(got) != 1 || faultOf(got[0]) != "not_found" {
			t.Fatalf("%s: the hub got %+v", id, got)
		}
	}
	for _, raw := range held {
		if got := w.results(orders.ID(raw)); len(got) != 1 {
			t.Fatalf("the held order %s: the hub got %+v", orders.ID(raw), got)
		}
	}
}

// A result that waits for the hub answers its order when the hub hands it out again, also once the memory of results
// (Remembered) no longer holds it and after a restart: the order is neither carried out again nor queued a second
// time, and the result keeps its place. The stop of a running VM made one limactl call, and once the hub takes the
// result it gets the original one, once.
func TestAWaitingResultWhoseOrderLeftTheMemoryIsNotRunAgain(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	// like the real hub, the double hands out no order it holds a result of: the start's result is taken once and is
	// not queued again (queueAgain), so only the stop below waits for the hub
	w.hub.mu.Lock()
	w.hub.firstEnds = true
	w.hub.mu.Unlock()
	w.start(t, "vm-0000fe01")
	w.settle(t)
	if waiting := waitingOrder(w.agent); len(waiting) != 0 {
		t.Fatalf("after the start %v wait", waiting)
	}
	w.agent.Hub = withholding{w.hub}
	id := w.order(t, "stop", map[string]any{"vm_id": "vm-0000fe01"})
	raw := w.last(t)
	w.agent.take(context.Background(), raw)
	w.idle(t)
	for i := range Remembered {
		w.agent.remember(fmt.Sprintf("0193002d-0000-7000-8000-%012d", 900000+i), done())
	}
	w.agent.mu.Lock()
	_, known := w.agent.recorded[id]
	place := w.agent.outbox[id].place
	w.agent.mu.Unlock()
	if known || place == 0 {
		t.Fatalf("known %v, place %d", known, place)
	}
	w.agent.take(context.Background(), raw)
	w.idle(t)
	next := w.again(t)
	next.take(context.Background(), raw)
	w.idle(t)
	begun, queued := 0, 0
	records, _ := next.Log.Records()
	for _, record := range records {
		line := string(record)
		if strings.Contains(line, id) && strings.Contains(line, `"event":"order_begun"`) {
			begun++
		}
		if strings.Contains(line, id) && strings.Contains(line, `"event":"result_queued"`) {
			queued++
		}
	}
	if begun != 1 || queued != 0 {
		t.Fatalf("the order began %d times and its result was queued again %d times", begun, queued)
	}
	if waiting := waitingOrder(next); !slices.Equal(waiting, []string{id}) {
		t.Fatalf("%v wait", waiting)
	}
	next.Hub = w.hub
	w.settle(t)
	if got := w.results(id); len(got) != 1 || got[0].Outcome != "done" {
		t.Fatalf("the hub got %+v", got)
	}
	if stops := called(calls(t, w), "stop vm-0000fe01"); stops != 1 {
		t.Fatalf("%d limactl stops of the VM", stops)
	}
}

// limiting answers every call with the hub's 429 rate_limited and its Retry-After: the hub took nothing.
type limiting struct{ calls int }

func (l *limiting) Call(context.Context, string, string, any, any) error {
	l.calls++
	return &hub.Refusal{Status: 429, Code: "rate_limited", RetryAfter: 30 * time.Second}
}

// A result the hub answers with 429 waits for the next round, and no round starts before the hub's Retry-After ended
// (the runner's client keeps it as well); the log names the pause.
func TestARateLimitedResultWaitsAndTheHubsPauseIsKept(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	id := "0193002d-0000-7000-8000-000000000802"
	w.agent.record(id, done())
	w.agent.Hub = &posting{fakeHub: w.hub, limited: &limiting{}}
	w.agent.Round(context.Background())
	w.agent.mu.Lock()
	_, waits := w.agent.outbox[id]
	paused := w.agent.pausedUntil
	w.agent.mu.Unlock()
	if !waits || len(w.hub.results[id]) != 0 {
		t.Fatal("a rate-limited result left the outbox")
	}
	if left := time.Until(paused); left < 25*time.Second || left > 30*time.Second {
		t.Fatalf("the pause ends in %v", left)
	}
	if w.agent.due(w.agent.Now()) {
		t.Fatal("a round is due within the hub's pause")
	}
	records, _ := w.agent.Log.Records()
	if !strings.Contains(string(records[len(records)-1]), `"event":"hub_paced","seconds":30,"status":429`) {
		t.Fatalf("%s", records[len(records)-1])
	}
	w.agent.mu.Lock()
	w.agent.pausedUntil = time.Time{}
	w.agent.mu.Unlock()
	w.agent.Hub = w.hub
	w.agent.Round(context.Background())
	if len(w.hub.results[id]) != 1 {
		t.Fatal("the result was not sent after the pause")
	}
}

// posting answers the report like the hub double and every result with limited.
type posting struct {
	*fakeHub
	limited *limiting
}

func (p *posting) Call(ctx context.Context, method, target string, body any, into any) error {
	if strings.HasSuffix(target, "/result") {
		return p.limited.Call(ctx, method, target, body, into)
	}
	return p.fakeHub.Call(ctx, method, target, body, into)
}

// answering answers the report and the orders route with fixed JSON objects.
type answering struct{ report, orders string }

func (a answering) Call(_ context.Context, method, target string, _ any, into any) error {
	switch {
	case method == "POST" && target == ReportTarget:
		return json.Unmarshal([]byte(a.report), into)
	case method == "GET" && target == OrdersTarget:
		return json.Unmarshal([]byte(a.orders), into)
	}
	return nil
}

// An answer of the hub without a field its contract requires, or with a report_s the launcher cannot apply, is
// named in the log (answer_invalid); a report answer without open_orders still fetches the orders.
func TestAnAnswerOutOfItsContractIsNoted(t *testing.T) {
	for _, c := range []struct {
		report, orders, want string
	}{
		{`{}`, `{"orders":[],"report_s":15}`, `"field":"open_orders","target":"/v1/device/launcher/report","value":null`},
		{`{"open_orders":1}`, `{"report_s":15}`, `"field":"orders","target":"/v1/device/launcher/orders","value":null`},
		{`{"open_orders":1}`, `{"orders":[]}`, `"field":"report_s","target":"/v1/device/launcher/orders","value":null`},
		{`{"open_orders":1}`, `{"orders":[],"report_s":0}`, `"field":"report_s","target":"/v1/device/launcher/orders","value":0`},
	} {
		w := newWorld(t)
		w.withLog(t)
		w.agent.Hub = answering{report: c.report, orders: c.orders}
		w.agent.Round(context.Background())
		records, _ := w.agent.Log.Records()
		found := false
		for _, record := range records {
			found = found || strings.Contains(string(record), `"event":"answer_invalid"`) &&
				strings.Contains(string(record), c.want)
		}
		if !found {
			t.Errorf("%s / %s: no answer_invalid with %s", c.report, c.orders, c.want)
		}
		if w.agent.currentPeriod() != Period {
			t.Errorf("%s / %s: the period changed to %v", c.report, c.orders, w.agent.currentPeriod())
		}
	}
}

func TestAnOrderWithoutAnIDIsNotedAndTheMemoryKeepsTheNewest(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	w.hub.orders = append(w.hub.orders, []byte(`[1]`))
	w.agent.Round(context.Background())
	records, _ := w.agent.Log.Records()
	if !strings.Contains(string(records[len(records)-1]), `"event":"order_unreadable"`) {
		t.Fatalf("%s", records[len(records)-1])
	}
	for i := 0; i <= Remembered; i++ {
		w.agent.remember(fmt.Sprintf("0193002d-0000-7000-8000-%012d", i), done())
	}
	w.agent.mu.Lock()
	_, oldest := w.agent.recorded["0193002d-0000-7000-8000-000000000000"]
	kept := len(w.agent.recorded)
	w.agent.mu.Unlock()
	if oldest || kept != Remembered {
		t.Fatalf("%d kept, the oldest %v", kept, oldest)
	}
}

func TestAKickIsKeptOnceAndARoundRunsOneAtATime(t *testing.T) {
	w := newWorld(t)
	w.agent.Kick()
	w.agent.Kick()
	if len(w.agent.kick) != 1 {
		t.Fatal("kicks pile up")
	}
	w.agent.mu.Lock()
	w.agent.inRound = true
	w.agent.mu.Unlock()
	if w.agent.startRound(context.Background()) {
		t.Fatal("a second round started beside the running one")
	}
}
