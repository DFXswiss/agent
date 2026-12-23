package agent

// The spawn budget never ends an order that did not begin (ADR-2020 L2 and section 4): the hub ends a queued order with
// its first result for good (agent_hub.launcher.orders.record_result), so an order whose first limactl call the budget
// refuses gets no result and is taken again in a later round, the spacing of a new process delays calls and fails none,
// and only a call the budget refuses after the order began fails it `budget`.

import (
	"context"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/spawn"
)

// idle waits until no order runs any more (the goroutines of the orders a round began ended).
func (w *world) idle(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for w.agent.Running() != 0 {
		if time.Now().After(deadline) {
			t.Fatal("the orders did not leave the running orders")
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// results is every result the hub double holds of id.
func (w *world) results(id string) []Result {
	w.hub.mu.Lock()
	defer w.hub.mu.Unlock()
	return append([]Result(nil), w.hub.results[id]...)
}

// called counts the calls of the Lima double in made whose arguments begin with command (`create --name=vm-…`,
// `start vm-…`, `stop vm-…`), so an order carried out twice shows even where its results are equal.
func called(made, command string) int {
	count := 0
	for _, line := range strings.Split(made, "\n") {
		if strings.HasPrefix(line, "--tty=false "+command+" ") || line == "--tty=false "+command {
			count++
		}
	}
	return count
}

// A restart, then four orders handed out at once - three stops and a start, five limactl calls: the new process's
// budget holds every call until its hold ended, and every order ends done with one result, none failed. The hub ends an
// order with its first result like the real hub, so one result per order is what the hub gets; and the Lima double
// saw each order's calls once.
func TestARestartThenSeveralOrdersAtOnceAllEndDoneAndNoneFails(t *testing.T) {
	w := newWorld(t)
	w.hub.firstEnds = true
	vms := []string{"vm-0000a001", "vm-0000a002", "vm-0000a003"}
	for _, vm := range vms {
		w.start(t, vm)
	}
	w.settle(t)
	w.again(t)
	// the budget of a new process (cmd/agent-launcher builds it with spawn.New, whose hold is spawn.Hold): no call
	// within its hold, here a short one
	const hold = 2 * time.Second
	budget := spawn.NewHeld(nil, hold)
	w.agent.Lima.Budget = budget
	before := calls(t, w)
	var ids []string
	for _, vm := range vms {
		ids = append(ids, w.order(t, "stop", map[string]any{"vm_id": vm}))
	}
	ids = append(ids, w.start(t, "vm-0000a004"))
	began := time.Now()
	w.settle(t)
	elapsed := time.Since(began)
	for _, id := range ids {
		if results := w.results(id); len(results) != 1 || results[0].Outcome != "done" {
			t.Fatalf("%s ended %+v", id, results)
		}
	}
	running, minute, refusals := budget.Counts()
	if running != 0 || minute != 5 || refusals != 0 {
		t.Fatalf("budget: running %d, last minute %d, refusals %d", running, minute, refusals)
	}
	// the hold kept the five calls back and failed none
	if elapsed < hold/2 || elapsed >= spawn.Hold {
		t.Fatalf("the five calls took %v", elapsed)
	}
	made := strings.TrimPrefix(calls(t, w), before)
	if called(made, "create --name=vm-0000a004") != 1 || called(made, "start vm-0000a004") != 1 {
		t.Fatalf("the start was not carried out exactly once:\n%s", made)
	}
	for _, vm := range vms {
		if called(made, "stop "+vm) != 1 {
			t.Fatalf("the stop of %s was not carried out exactly once:\n%s", vm, made)
		}
	}
	if lines := strings.Count(made, "\n"); lines != 5 {
		t.Fatalf("%d limactl calls for five:\n%s", lines, made)
	}
	w.agent.Lima.Budget = spawn.NewBounded(nil, spawn.MaxConcurrent, spawn.PerMinute)
}

// A budget used up for the minute: a stop, a delete and a start whose first call it refuses get no result, start
// nothing and leave no marker; once the budget has room again, a later round takes each and ends it with one result.
func TestAnOrderTheBudgetCannotBeginGetsNoResultAndIsTakenLater(t *testing.T) {
	w := newWorld(t)
	w.hub.firstEnds = true
	w.withLog(t)
	w.start(t, "vm-0000b001")
	w.start(t, "vm-0000b002")
	w.settle(t)
	w.agent.Lima.Budget = spawn.NewBounded(nil, spawn.MaxConcurrent, 0)
	stop := w.order(t, "stop", map[string]any{"vm_id": "vm-0000b001"})
	del := w.order(t, "delete", map[string]any{"vm_id": "vm-0000b002"})
	start := w.start(t, "vm-0000b003")
	ids := []string{stop, del, start}
	before := calls(t, w)
	for round := 0; round < 2; round++ {
		w.agent.Round(context.Background())
		w.idle(t)
	}
	for _, id := range ids {
		if results := w.results(id); len(results) != 0 {
			t.Fatalf("an order that did not begin was answered %+v", results)
		}
	}
	if calls(t, w) != before {
		t.Fatalf("a refused order started limactl:\n%s", strings.TrimPrefix(calls(t, w), before))
	}
	if entries, _ := os.ReadDir(w.agent.Config.Run()); len(entries) != 0 {
		t.Fatalf("an order that did not begin left %v", entries)
	}
	records, _ := w.agent.Log.Records()
	putBack := 0
	for _, line := range records {
		text := string(line)
		if strings.Contains(text, `"event":"order_not_begun"`) {
			putBack++
		}
		for _, id := range ids {
			if strings.Contains(text, `"event":"order_ended"`) && strings.Contains(text, id) {
				t.Fatalf("an order that did not begin was recorded as ended: %s", text)
			}
		}
	}
	if putBack != 2*len(ids) {
		t.Fatalf("%d orders put back in two rounds of %d", putBack, len(ids))
	}
	w.agent.Lima.Budget = spawn.NewBounded(nil, spawn.MaxConcurrent, spawn.PerMinute)
	w.settle(t)
	for _, id := range ids {
		if results := w.results(id); len(results) != 1 || results[0].Outcome != "done" {
			t.Fatalf("%s ended %+v once the budget had room", id, results)
		}
	}
	made := strings.TrimPrefix(calls(t, w), before)
	for _, command := range []string{"stop vm-0000b001", "delete --force vm-0000b002", "create --name=vm-0000b003",
		"start vm-0000b003"} {
		if called(made, command) != 1 {
			t.Fatalf("%q was not called exactly once:\n%s", command, made)
		}
	}
}

// One start of a minute: the order's create takes it, so the order began, and the budget's refusal of its second call
// (limactl start) fails it `budget`.
func TestACallTheBudgetRefusesAfterTheOrderBeganFailsItBudget(t *testing.T) {
	w := newWorld(t)
	w.hub.firstEnds = true
	w.agent.Lima.Budget = spawn.NewBounded(nil, spawn.MaxConcurrent, 1)
	id := w.start(t, "vm-0000c001")
	w.settle(t)
	if results := w.results(id); len(results) != 1 || results[0].Outcome != "failed" || faultOf(results[0]) != "budget" {
		t.Fatalf("a start refused after its create ended %+v", results)
	}
	if made := calls(t, w); called(made, "create --name=vm-0000c001") != 1 || called(made, "start vm-0000c001") != 0 {
		t.Fatalf("calls:\n%s", made)
	}
	w.agent.Lima.Budget = spawn.NewBounded(nil, spawn.MaxConcurrent, spawn.PerMinute)
}
