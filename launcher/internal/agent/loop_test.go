package agent

// The bounds of the loop: at most MaxRunning orders at once and one per VM, an order that comes again while it runs
// is not begun twice, a fetch that fails waits for the next round, a refusal of the hub ends a result, and the memory
// of results keeps the newest Remembered.

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/DFXswiss/agent/launcher/internal/hub"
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

// refusing refuses every result for good (an order of another device, 404).
type refusing struct{ calls int }

func (r *refusing) Call(_ context.Context, method, target string, _ any, _ any) error {
	r.calls++
	if strings.HasSuffix(target, "/result") {
		return &hub.Refusal{Status: 404, Code: "not_found"}
	}
	return nil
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
