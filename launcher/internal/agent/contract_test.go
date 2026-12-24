package agent

// The hub's answers are taken only within their contracts (contracts/api device-launcher-*.response.json): a value out
// of them is noted (answer_invalid) and decides nothing. And nothing the launcher removes once a write succeeded goes
// when that write failed: a template that a failed write created goes with it, a delete marker stays while its
// `order_ended` could not be written.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/whole"
)

// counted answers like answering and counts the fetches of the orders.
type counted struct {
	answering
	fetches int
}

func (c *counted) Call(ctx context.Context, method, target string, body any, into any) error {
	if method == "GET" && target == OrdersTarget {
		c.fetches++
	}
	return c.answering.Call(ctx, method, target, body, into)
}

// stating answers the report and the orders route like answering and every result with the JSON object result.
type stating struct {
	answering
	result string
}

func (s stating) Call(ctx context.Context, method, target string, body any, into any) error {
	if strings.HasSuffix(target, "/result") {
		return json.Unmarshal([]byte(s.result), into)
	}
	return s.answering.Call(ctx, method, target, body, into)
}

// logged is whether a record of the log holds every one of parts.
func logged(t *testing.T, w *world, parts ...string) bool {
	t.Helper()
	records, err := w.agent.Log.Records()
	if err != nil {
		t.Fatal(err)
	}
	for _, record := range records {
		all := true
		for _, part := range parts {
			all = all && strings.Contains(string(record), part)
		}
		if all {
			return true
		}
	}
	return false
}

// open_orders at both bounds of its contract (0 and OpenOrdersMax) and their neighbours: within them it is reported
// and decides the fetch, beyond them (-1 and 33) it is noted, decides nothing and the orders are fetched anyway.
func TestOpenOrdersOutsideTheContractDecideNothing(t *testing.T) {
	if OpenOrdersMax != 32 {
		t.Fatalf("OpenOrdersMax %d", OpenOrdersMax)
	}
	for _, c := range []struct {
		openOrders       string
		invalid, fetched bool
	}{
		{"-1", true, true}, {"0", false, false}, {"1", false, true}, {"31", false, true}, {"32", false, true},
		{"33", true, true},
	} {
		w := newWorld(t)
		w.withLog(t)
		hubDouble := &counted{answering: answering{report: `{"open_orders":` + c.openOrders + `}`,
			orders: `{"orders":[],"report_s":15}`}}
		w.agent.Hub = hubDouble
		w.agent.Round(context.Background())
		noted := logged(t, w, `"event":"answer_invalid"`, `"field":"open_orders"`, `"value":`+c.openOrders)
		reported := logged(t, w, `"event":"reported"`, `"open_orders":`+c.openOrders)
		if noted != c.invalid || reported == c.invalid {
			t.Errorf("open_orders %s: noted %v, reported %v", c.openOrders, noted, reported)
		}
		if (hubDouble.fetches == 1) != c.fetched {
			t.Errorf("open_orders %s: %d fetches", c.openOrders, hubDouble.fetches)
		}
	}
}

// An orders answer with more orders than the hub's queue holds is outside its contract: none of them is taken, and the
// log names the count; one with OpenOrdersMax orders is taken.
func TestMoreOrdersThanTheQueueHoldsAreNotTaken(t *testing.T) {
	for _, count := range []int{OpenOrdersMax + 1, OpenOrdersMax} {
		w := newWorld(t)
		w.withLog(t)
		w.hub.firstEnds = true
		for i := 0; i < count; i++ {
			w.order(t, "stop", map[string]any{"vm_id": fmt.Sprintf("vm-0000f%03d", i)})
		}
		w.agent.Round(context.Background())
		w.idle(t)
		w.agent.mu.Lock()
		taken := len(w.agent.recorded)
		w.agent.mu.Unlock()
		noted := logged(t, w, `"event":"answer_invalid"`, `"field":"orders"`, `"value":33`)
		if count > OpenOrdersMax && (taken != 0 || !noted) {
			t.Errorf("%d orders: %d taken, noted %v", count, taken, noted)
		}
		if count == OpenOrdersMax && (taken == 0 || noted) {
			t.Errorf("%d orders: %d taken, noted %v", count, taken, noted)
		}
	}
}

// A result whose answer lacks the state, names null or a state outside the contract, or is not exactly the object with
// the one member `state` - another member beside it, the name in another case, the member twice, an array - stays
// waiting and the log names the answer; an answer with a state of the contract ends it.
func TestAResultAnsweredOutsideTheContractStaysWaiting(t *testing.T) {
	id := "0193002d-0000-7000-8000-000000000901"
	for _, c := range []struct {
		answer, field, value string
		waits                bool
	}{
		{`{}`, "state", `null`, true},
		{`{"state":null}`, "state", `null`, true},
		{`{"state":"queued"}`, "state", `"queued"`, true},
		{`{"state":"Done"}`, "state", `"Done"`, true},
		{`{"state":"done","extra":1}`, "answer", `null`, true},
		{`{"State":"done"}`, "answer", `null`, true},
		{`{"state":"done","state":"done"}`, "answer", `null`, true},
		{`["done"]`, "answer", `null`, true},
		{`{"state":"done"}`, "state", ``, false},
		{`{"state":"failed"}`, "state", ``, false},
		{`{"state":"expired"}`, "state", ``, false},
	} {
		w := newWorld(t)
		w.withLog(t)
		w.agent.record(id, done())
		w.agent.Hub = stating{answering: answering{report: `{"open_orders":0}`, orders: `{"orders":[],"report_s":15}`},
			result: c.answer}
		w.agent.Round(context.Background())
		w.agent.mu.Lock()
		_, waits := w.agent.outbox[id]
		w.agent.mu.Unlock()
		noted := logged(t, w, `"event":"answer_invalid"`, `"field":"`+c.field+`"`,
			`"target":"/v1/device/launcher/orders/`+id+`/result"`, `"value":`+c.value)
		sent := logged(t, w, `"event":"result_sent"`)
		if waits != c.waits || noted != c.waits || sent == c.waits {
			t.Errorf("%s: waits %v, noted %v, sent %v", c.answer, waits, noted, sent)
		}
	}
}

// A write of the template that created the file and then failed: the start fails `disk`, no limactl create runs, and
// neither the partial template with the boot data nor the start's marker is left.
func TestATemplateWhoseWriteFailedIsRemoved(t *testing.T) {
	w := newWorld(t)
	t.Cleanup(func() { writeWhole = whole.Write })
	templates := make(chan string, 1)
	writeWhole = func(path string, data []byte) error {
		if strings.HasSuffix(path, ".yaml") {
			select {
			case templates <- path:
			default:
			}
			if err := os.WriteFile(path, data[:len(data)/2], 0o600); err != nil {
				return err
			}
			return errors.New("write: no space left on device")
		}
		return whole.Write(path, data)
	}
	before := calls(t, w)
	id := w.start(t, "vm-0000abcf")
	w.settle(t)
	if got := faultOf(w.result(t, id)); got != "disk" {
		t.Fatalf("the start gave %q", got)
	}
	var written string
	select {
	case written = <-templates:
	default:
		t.Fatal("no template was written")
	}
	if _, err := os.Lstat(written); err == nil {
		t.Fatal("the partial template with the boot data stayed")
	}
	if _, err := os.Lstat(w.agent.marker("vm-0000abcf")); err == nil {
		t.Fatal("the start's marker stayed")
	}
	if made := strings.TrimPrefix(calls(t, w), before); strings.Contains(made, "create") {
		t.Fatalf("limactl create ran without a template:\n%s", made)
	}
	entries, _ := os.ReadDir(w.agent.Config.Run())
	for _, entry := range entries {
		if filepath.Ext(entry.Name()) == ".yaml" {
			t.Fatalf("a template stayed: %s", entry.Name())
		}
	}
}

// A delete whose `order_ended` could not be written keeps its marker: after the restart the re-delivered delete answers
// `done` from it and runs nothing, instead of `not_found`; once its record is written, the marker goes.
func TestADeleteWhoseRecordFailedKeepsItsMarkerAcrossARestart(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	w.start(t, "vm-0000abce")
	w.settle(t)
	id := w.order(t, "delete", map[string]any{"vm_id": "vm-0000abce"})
	raw := w.hold(t)
	// every write of the log fails from now on
	w.agent.Log.Close()
	w.agent.take(context.Background(), raw)
	deadline := time.Now().Add(20 * time.Second)
	for {
		w.agent.mu.Lock()
		_, known := w.agent.recorded[id]
		w.agent.mu.Unlock()
		if known {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the delete did not end")
		}
		time.Sleep(20 * time.Millisecond)
	}
	if _, err := os.Stat(w.agent.deleteMarker("vm-0000abce")); err != nil {
		t.Fatal("the marker went although its order_ended was not written")
	}
	before := calls(t, w)
	// the launcher ends before the result reached the hub
	w.again(t)
	w.redeliver(t, raw)
	w.settle(t)
	if got := w.result(t, id); got.Outcome != "done" {
		t.Fatalf("the re-delivered delete gave %+v", got)
	}
	if calls(t, w) != before {
		t.Fatalf("the re-delivered delete called limactl:\n%s", strings.TrimPrefix(calls(t, w), before))
	}
	if _, err := os.Stat(w.agent.deleteMarker("vm-0000abce")); err == nil {
		t.Fatal("the marker stayed after the record was written")
	}
}
