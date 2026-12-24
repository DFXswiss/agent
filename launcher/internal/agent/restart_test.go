package agent

// A restart loses only the launcher's memory (L5, L7): a re-delivered order finds what it did in the instance
// directories and the log, a stalling hub never makes a round outlive RoundLimit, and the report never reads the
// whole process table (ADR-2020 section 3).

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/images"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/logs"
	"github.com/DFXswiss/agent/launcher/internal/orders"
	"github.com/DFXswiss/agent/launcher/internal/spawn"
	"github.com/DFXswiss/agent/launcher/internal/state"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

// again is a new launcher process over the same home, hub double and log file, built as run of cmd/agent-launcher builds
// it: the log reopened, a new taker over it, a new runner with a new budget, a new image store and a new agent; then the
// start path of run - the calls of the first process ended (lima.Reap), the run directory and the partial downloads
// cleared, the recent results restored. Nothing of the first process's memory is kept.
func (w *world) again(t *testing.T) *Agent {
	t.Helper()
	old := w.agent
	var ring *logs.Ring
	if old.Log != nil {
		old.Log.Close()
		reopened, err := logs.Open(filepath.Join(w.home, "launcher.log"), 1<<20)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { reopened.Close() })
		ring = reopened
	}
	taker := watchdog.NewTaker(ring)
	runner := &lima.Runner{
		Limactl:    old.Lima.Limactl,
		Env:        old.Lima.Env,
		Dir:        old.Lima.Dir,
		Budget:     spawn.NewBounded(nil, spawn.MaxConcurrent, spawn.PerMinute),
		Records:    old.Lima.Records,
		OnDeadline: func() { taker.Take("deadline") },
	}
	store := &images.Store{Dir: old.Images.Dir, Fetch: old.Images.Fetch, Free: old.Images.Free}
	next := &Agent{
		Config: old.Config, DeviceID: old.DeviceID, HubKey: old.HubKey, Hub: old.Hub, Version: old.Version,
		Measure: old.Measure, Log: ring, Lima: runner, Images: store, Evidence: taker,
	}
	next.Init()
	if old.Lima.Records != "" {
		lima.Reap(old.Lima.Records)
	}
	next.CleanRun()
	store.Clean()
	next.Restore()
	w.agent = next
	return next
}

func (w *world) withLog(t *testing.T) {
	t.Helper()
	ring, err := logs.Open(filepath.Join(w.home, "launcher.log"), 1<<20)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ring.Close() })
	w.agent.Log = ring
}

// redeliver puts an order the hub double already holds a result of back into its queue, as the hub hands out an
// order again while it is queued (its first result never arrived).
func (w *world) redeliver(t *testing.T, raw []byte) {
	t.Helper()
	w.hub.mu.Lock()
	delete(w.hub.results, orders.ID(raw))
	w.hub.orders = append(w.hub.orders, raw)
	w.hub.mu.Unlock()
}

func (w *world) last(t *testing.T) []byte {
	t.Helper()
	w.hub.mu.Lock()
	defer w.hub.mu.Unlock()
	return w.hub.orders[len(w.hub.orders)-1]
}

func calls(t *testing.T, w *world) string {
	t.Helper()
	raw, _ := os.ReadFile(filepath.Join(w.home, "calls"))
	return string(raw)
}

// A restart between limactl create and the move of the order's ID into the instance directory: the re-delivered
// start is the same order (its marker names it), so it is finished, not refused `exists`.
func TestARestartDuringTheCreateFinishesTheSameStart(t *testing.T) {
	w := newWorld(t)
	id := w.start(t, "vm-0000abcd")
	raw := w.last(t)
	w.hub.orders = nil
	// what the first process left: its marker, the instance limactl created, no order file and no host agent
	os.WriteFile(w.agent.marker("vm-0000abcd"), []byte(id+"\n"), 0o600)
	dir := filepath.Join(w.agent.Config.LimaHome(), "vm-0000abcd")
	os.MkdirAll(dir, 0o700)
	os.WriteFile(filepath.Join(dir, "lima.yaml"), []byte("disk: \"40GiB\"\n"), 0o600)
	os.WriteFile(filepath.Join(dir, "disk"), []byte("disk"), 0o600)
	w.again(t)
	w.redeliver(t, raw)
	w.settle(t)
	if got := w.result(t, id); got.Outcome != "done" {
		t.Fatalf("the re-delivered start gave %+v", got)
	}
	instance := state.ReadInstance(dir, "vm-0000abcd")
	if instance.State != state.Running || instance.Order != id {
		t.Fatalf("instance %+v", instance)
	}
	if _, err := os.Stat(w.agent.marker("vm-0000abcd")); err == nil {
		t.Fatal("the marker stayed after the instance took the order's ID")
	}
	if strings.Count(calls(t, w), " create ") != 0 {
		t.Fatal("the same start created the VM twice")
	}
	// another start order of the same VM is still `exists`
	other := w.start(t, "vm-0000abcd")
	w.settle(t)
	if faultOf(w.result(t, other)) != "exists" {
		t.Fatal("another start of an existing VM must fail exists")
	}
}

// A restart during the create that left the instance Broken (its lima.yaml, no disk yet; or a pid file that names no
// process): the re-delivered start adopts the directory as its own and fails `disk` with the reason, and nothing is
// started on it.
func TestARestartThatFindsItsInstanceBrokenStartsNothing(t *testing.T) {
	for _, pid := range []string{"", "not a number\n"} {
		w := newWorld(t)
		id := w.start(t, "vm-0000abcd")
		raw := w.last(t)
		w.hub.orders = nil
		os.WriteFile(w.agent.marker("vm-0000abcd"), []byte(id+"\n"), 0o600)
		dir := filepath.Join(w.agent.Config.LimaHome(), "vm-0000abcd")
		os.MkdirAll(dir, 0o700)
		os.WriteFile(filepath.Join(dir, "lima.yaml"), []byte("disk: \"40GiB\"\n"), 0o600)
		if pid != "" {
			os.WriteFile(filepath.Join(dir, "disk"), []byte("disk"), 0o600)
			os.WriteFile(filepath.Join(dir, "ha.pid"), []byte(pid), 0o600)
		}
		w.again(t)
		w.redeliver(t, raw)
		w.settle(t)
		got := w.result(t, id)
		if faultOf(got) != string(orders.Disk) || got.Tail == nil || !strings.Contains(*got.Tail, "Broken") {
			t.Fatalf("the start of a Broken instance (pid file %q) gave %+v", pid, got)
		}
		if strings.Contains(calls(t, w), " start ") || strings.Contains(calls(t, w), " create ") {
			t.Fatalf("a Broken instance was created or started:\n%s", calls(t, w))
		}
		if instance := state.ReadInstance(dir, "vm-0000abcd"); instance.Order != id {
			t.Fatalf("the instance did not take the order's ID: %+v", instance)
		}
	}
}

func TestARestartBeforeTheCreateCreatesTheVM(t *testing.T) {
	w := newWorld(t)
	id := w.start(t, "vm-0000abcd")
	raw := w.last(t)
	w.hub.orders = nil
	os.WriteFile(w.agent.marker("vm-0000abcd"), []byte(id+"\n"), 0o600)
	w.again(t)
	w.redeliver(t, raw)
	w.settle(t)
	if got := w.result(t, id); got.Outcome != "done" || strings.Count(calls(t, w), " create ") != 1 {
		t.Fatalf("%+v\n%s", got, calls(t, w))
	}
}

// A start, a stop and a delete whose results the hub never got, re-delivered to a new process: each answers done
// again - the start and the stop from the instance directory, the delete from the log - and nothing runs twice.
func TestARestartAnswersReDeliveredOrdersWithoutRunningThemAgain(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	start := w.start(t, "vm-0000abcd")
	startRaw := w.last(t)
	w.settle(t)
	stop := w.order(t, "stop", map[string]any{"vm_id": "vm-0000abcd"})
	stopRaw := w.last(t)
	w.settle(t)
	del := w.order(t, "delete", map[string]any{"vm_id": "vm-0000abcd"})
	delRaw := w.last(t)
	w.settle(t)
	before := calls(t, w)
	for _, raw := range [][]byte{startRaw, stopRaw, delRaw} {
		w.again(t)
		w.redeliver(t, raw)
		w.settle(t)
	}
	for _, id := range []string{start, stop, del} {
		if got := w.result(t, id); got.Outcome != "done" {
			t.Fatalf("%s gave %+v after the restart", id, got)
		}
	}
	if calls(t, w) != before {
		t.Fatalf("a re-delivered order called limactl again:\n%s", strings.TrimPrefix(calls(t, w), before))
	}
}

func TestARestartWithoutTheLogStillFindsTheStartAndTheStop(t *testing.T) {
	w := newWorld(t)
	start := w.start(t, "vm-0000abcd")
	startRaw := w.last(t)
	w.settle(t)
	stop := w.order(t, "stop", map[string]any{"vm_id": "vm-0000abcd"})
	stopRaw := w.last(t)
	w.settle(t)
	before := calls(t, w)
	w.again(t)
	w.redeliver(t, stopRaw)
	w.settle(t)
	if got := w.result(t, stop); got.Outcome != "done" {
		t.Fatalf("stop %+v", got)
	}
	// the stopped VM of the same start order is started again, as the order asks
	w.redeliver(t, startRaw)
	w.settle(t)
	if got := w.result(t, start); got.Outcome != "done" {
		t.Fatalf("start %+v", got)
	}
	if strings.Contains(strings.TrimPrefix(calls(t, w), before), " create ") {
		t.Fatal("a re-delivered start created its VM again")
	}
}

// stallingHub answers every call after delay, the report and the fetch with nothing to do, and fails results.
type stallingHub struct {
	mu    sync.Mutex
	delay time.Duration
	fail  bool
	calls []string
}

func (h *stallingHub) Call(ctx context.Context, method, target string, _ any, into any) error {
	h.mu.Lock()
	h.calls = append(h.calls, method+" "+target)
	h.mu.Unlock()
	time.Sleep(h.delay)
	if h.fail && strings.HasSuffix(target, "/result") {
		return errors.New("hub: context deadline exceeded")
	}
	switch target {
	case ReportTarget:
		return json.Unmarshal([]byte(`{"open_orders":1}`), into)
	case OrdersTarget:
		return json.Unmarshal([]byte(`{"orders":[],"report_s":15}`), into)
	}
	return json.Unmarshal([]byte(`{"state":"done"}`), into)
}

func TestARoundPostsABoundedNumberOfResultsSoItNeverOutlivesItsLimit(t *testing.T) {
	if time.Duration(MaxResultsPerRound+2)*CallDeadline >= RoundLimit || MaxResultsPerRound < 1 {
		t.Fatalf("%d results and two calls of %v do not fit %v", MaxResultsPerRound, CallDeadline, RoundLimit)
	}
	w := newWorld(t)
	hub := &stallingHub{delay: 5 * time.Millisecond}
	w.agent.Hub = hub
	for i := 0; i < 3*MaxResultsPerRound; i++ {
		w.agent.record(fmt.Sprintf("0193002d-0000-7000-8000-%012d", 900+i), done())
	}
	w.agent.Round(context.Background())
	if len(hub.calls) == 0 || hub.calls[0] != "POST "+ReportTarget {
		t.Fatalf("the report must be the round's first call: %v", hub.calls)
	}
	results := 0
	for _, call := range hub.calls {
		if strings.HasSuffix(call, "/result") {
			results++
		}
	}
	if results != MaxResultsPerRound || len(hub.calls) > MaxResultsPerRound+2 {
		t.Fatalf("%d results in %d calls", results, len(hub.calls))
	}
	// a hub that fails the first result ends the round there: the rest waits, nothing is lost
	hub.calls, hub.fail = nil, true
	w.agent.Round(context.Background())
	if len(hub.calls) != 2 {
		t.Fatalf("a failing hub took %d calls: %v", len(hub.calls), hub.calls)
	}
	w.agent.mu.Lock()
	waiting := len(w.agent.outbox)
	w.agent.mu.Unlock()
	if waiting != 2*MaxResultsPerRound {
		t.Fatalf("%d results wait", waiting)
	}
}

func TestTheReportNeverReadsTheWholeProcessTable(t *testing.T) {
	w := newWorld(t)
	w.agent.Measure = NewMeter(w.agent.Config.LimaHome(), uint32(os.Getuid()), spawn.New(nil), w.agent.Lima, nil).Measure
	before := host.TableReads.Load()
	report := w.agent.Report()
	if host.TableReads.Load() != before {
		t.Fatal("the report read the process table (only the evidence snapshot may)")
	}
	if report.Health.Processes < 1 {
		t.Fatalf("the account's processes were not counted: %+v", report.Health)
	}
}
