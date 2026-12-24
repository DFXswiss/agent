package agent

// What a restart finds and what an order does when a file of its own cannot be written: the results that ended but
// were not sent wait again, the templates with boot data and the old markers go, every failed step of a start is the
// closed fault of the contract, and a crossed bound of L3 ends the loop.

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/images"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/orders"
	"github.com/DFXswiss/agent/launcher/internal/state"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
	"github.com/DFXswiss/agent/launcher/internal/whole"
)

const (
	sentID    = "0193002d-0000-7000-8000-000000000701"
	unsentID  = "0193002d-0000-7000-8000-000000000702"
	failedID  = "0193002d-0000-7000-8000-000000000703"
	unknownID = "0193002d-0000-7000-8000-000000000704"
	oddID     = "0193002d-0000-7000-8000-000000000705"
)

// A result that ended before a restart and was never sent is sent by the next launcher, also when the hub no longer
// hands the order out (its expires_at passed); one that was sent is not sent again; records that are no result of the
// contract are skipped.
func TestARestartSendsTheResultsThatWereNotSent(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	a := w.agent
	a.Note("order_ended", map[string]any{"order_id": sentID, "outcome": "done"})
	a.Note("result_sent", map[string]any{"order_id": sentID, "state": "done"})
	a.Note("order_ended", map[string]any{"order_id": unsentID, "outcome": "done"})
	a.Note("order_ended", map[string]any{"order_id": failedID, "outcome": "failed", "fault": "deadline"})
	a.Note("order_ended", map[string]any{"order_id": unknownID, "outcome": "failed", "fault": "no_such_fault"})
	a.Note("order_ended", map[string]any{"order_id": oddID, "outcome": "half"})
	a.Note("order_ended", map[string]any{"order_id": "not-an-id", "outcome": "done"})
	_ = a.Log.Write([]byte("{no json"))
	next := w.again(t)
	next.mu.Lock()
	waiting := len(next.outbox)
	_, unsent := next.outbox[unsentID]
	_, failedWaits := next.outbox[failedID]
	_, known := next.recorded[sentID]
	_, unknown := next.recorded[unknownID]
	_, odd := next.recorded[oddID]
	next.mu.Unlock()
	if waiting != 2 || !unsent || !failedWaits || !known || unknown || odd {
		t.Fatalf("outbox %d, unsent %v, failed %v, sent known %v, unknown %v, odd %v", waiting, unsent, failedWaits,
			known, unknown, odd)
	}
	// the hub hands out nothing; the round sends the two results all the same
	next.Round(context.Background())
	if got := w.result(t, unsentID); got.Outcome != "done" {
		t.Fatalf("%+v", got)
	}
	if got := w.result(t, failedID); faultOf(got) != "deadline" {
		t.Fatalf("%+v", got)
	}
	w.hub.mu.Lock()
	again := len(w.hub.results[sentID])
	w.hub.mu.Unlock()
	if again != 0 {
		t.Fatal("a result that was sent was sent again")
	}
	if (&Agent{}).Restore() != 0 {
		t.Fatal("a launcher without a log restores nothing")
	}
}

// A restart before the hub holds a result restores exactly the result the order ended with - its outcome, fault and
// tail -, so the hub gets the same result for the same order. A record whose tail is outside the contract's form (empty,
// too long, with a NUL) is given that form and restored, never dropped; a `done` with a tail is no result and skipped.
func TestARestartKeepsTheWholeResult(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	text, long := "FATA[0000] the disk is full", strings.Repeat("é", lima.TailMax)
	cut := strings.Repeat("é", lima.TailMax-1) + "x"
	ended := map[string]Result{
		"0193002d-0000-7000-8000-000000000711": done(),
		"0193002d-0000-7000-8000-000000000712": failed(orders.Deadline, nil),
		"0193002d-0000-7000-8000-000000000713": failed(orders.Limactl, &text),
		"0193002d-0000-7000-8000-000000000714": failed(orders.Deadline, &long),
	}
	for id, result := range ended {
		w.agent.record(id, result)
	}
	written := map[string]map[string]any{
		"0193002d-0000-7000-8000-000000000715": {"outcome": "done", "tail": text},
		"0193002d-0000-7000-8000-000000000716": {"outcome": "failed", "fault": "limactl", "tail": ""},
		"0193002d-0000-7000-8000-000000000717": {"outcome": "failed", "fault": "limactl", "tail": long + "x"},
		"0193002d-0000-7000-8000-000000000718": {"outcome": "failed", "fault": "limactl", "tail": "a\x00b"},
	}
	for id, fields := range written {
		fields["order_id"] = id
		w.agent.Note("order_ended", fields)
	}
	nul := "a?b"
	ended["0193002d-0000-7000-8000-000000000716"] = failed(orders.Limactl, nil)
	ended["0193002d-0000-7000-8000-000000000717"] = failed(orders.Limactl, &cut)
	ended["0193002d-0000-7000-8000-000000000718"] = failed(orders.Limactl, &nul)
	next := w.again(t)
	next.mu.Lock()
	defer next.mu.Unlock()
	if len(next.outbox) != len(ended) {
		t.Fatalf("%d results wait after the restart", len(next.outbox))
	}
	for id, result := range ended {
		if !reflect.DeepEqual(next.outbox[id].result, result) || !reflect.DeepEqual(next.recorded[id], result) {
			t.Errorf("%s: %+v became %+v", id, result, next.outbox[id].result)
		}
	}
	if got := next.outbox["0193002d-0000-7000-8000-000000000717"].result.Tail; got == nil || *got != cut {
		t.Fatal("a tail beyond the contract was not cut to its last characters")
	}
}

func TestTheStartRemovesTheTemplatesAndTheOldMarkersAndKeepsTheYoungOnes(t *testing.T) {
	w := newWorld(t)
	run := w.agent.Config.Run()
	write(t, filepath.Join(run, "vm-0000000a.yaml"), "content: \"boot data\"\n")
	write(t, filepath.Join(run, "vm-0000000a.order"), "young\n")
	write(t, filepath.Join(run, "vm-0000000b.order"), "old\n")
	write(t, filepath.Join(run, "vm-0000000c.delete"), "young\n")
	write(t, filepath.Join(run, "image-"+strings.Repeat("d", 64)+".delete"), "old\n")
	write(t, filepath.Join(run, "notes"), "kept\n")
	old := time.Now().Add(-2 * MarkerAge)
	for _, name := range []string{"vm-0000000b.order", "image-" + strings.Repeat("d", 64) + ".delete"} {
		if err := os.Chtimes(filepath.Join(run, name), old, old); err != nil {
			t.Fatal(err)
		}
	}
	if removed := w.agent.CleanRun(); removed != 3 {
		t.Fatalf("%d removed", removed)
	}
	entries, _ := os.ReadDir(run)
	var names []string
	for _, entry := range entries {
		names = append(names, entry.Name())
	}
	if strings.Join(names, " ") != "notes vm-0000000a.order vm-0000000c.delete" {
		t.Fatalf("left %v", names)
	}
}

// A launcher that ended while it replaced a file of its own (writeWhole) left only the temporary file beside it: the
// file itself is the previous complete one, and the next start removes the temporary files beside an instance and in
// the run directory, so the order's ID beside the VM is the one it was.
func TestAnInterruptedReplacementLeavesThePreviousFile(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	vm := "vm-0000abce"
	id := w.start(t, vm)
	w.settle(t)
	dir := filepath.Join(w.agent.Config.LimaHome(), vm)
	left := []string{
		filepath.Join(dir, whole.TempPrefix+state.OrderFile+"-4711"),
		filepath.Join(w.agent.Config.Run(), whole.TempPrefix+vm+deleteSuffix+"-4712"),
	}
	for _, path := range left {
		write(t, path, "0193002d-00")
	}
	w.again(t)
	for _, path := range left {
		if _, err := os.Lstat(path); err == nil {
			t.Fatalf("%s stayed", path)
		}
	}
	if got := state.ReadInstance(dir, vm).Order; got != id {
		t.Fatalf("the instance names the order %q", got)
	}
}

func write(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

// Every file a start writes of its own that cannot be written fails the order `disk`; a template Lima cannot be given
// fails it `schema`; an image that cannot be removed fails its delete `disk`. Nothing is left running.
func TestEveryFailedStepOfAnOrderIsItsClosedFault(t *testing.T) {
	cases := []struct {
		name  string
		vm    string
		setup func(w *world, vm string)
		fault string
	}{
		{"marker", "vm-0000a001", func(w *world, vm string) {
			os.MkdirAll(w.agent.marker(vm), 0o700)
		}, "disk"},
		{"template", "vm-0000a002", func(w *world, vm string) {
			os.MkdirAll(filepath.Join(w.agent.Config.Run(), vm+".yaml"), 0o700)
		}, "disk"},
		{"network", "vm-0000a003", func(w *world, vm string) { w.agent.Config.Network = "bridged" }, "schema"},
	}
	for _, c := range cases {
		w := newWorld(t)
		c.setup(w, c.vm)
		id := w.start(t, c.vm)
		w.settle(t)
		if got := faultOf(w.result(t, id)); got != c.fault {
			t.Errorf("%s: %q", c.name, got)
		}
		if strings.Contains(calls(t, w), " create ") {
			t.Errorf("%s: limactl create ran", c.name)
		}
		if info, err := os.Stat(w.agent.marker(c.vm)); err == nil && !info.IsDir() {
			t.Errorf("%s: the marker of a start that never created stayed", c.name)
		}
	}
}

// A restart finds the instance and the marker of its start, but cannot write the order's ID into the instance.
func TestAStartWhoseOrderIDCannotBeKeptFailsDisk(t *testing.T) {
	w := newWorld(t)
	id := w.start(t, "vm-0000a004")
	dir := filepath.Join(w.agent.Config.LimaHome(), "vm-0000a004")
	os.MkdirAll(filepath.Join(dir, state.OrderFile), 0o700)
	write(t, w.agent.marker("vm-0000a004"), id+"\n")
	w.settle(t)
	if got := faultOf(w.result(t, id)); got != "disk" {
		t.Fatalf("%q", got)
	}
}

// limactl create fails without an instance: the order fails `limactl` with the tail, and its marker goes; a create
// whose instance cannot take the order's ID fails `disk`.
func TestAFailedCreateLeavesNoMarkerAndAnInstanceThatCannotKeepItsIDFailsDisk(t *testing.T) {
	w := newWorld(t)
	failedCreate := w.start(t, "vm-0000fa11")
	noID := w.start(t, "vm-0000dead")
	w.settle(t)
	got := w.result(t, failedCreate)
	if faultOf(got) != "limactl" || got.Tail == nil || !strings.Contains(*got.Tail, "the disk is full") {
		t.Fatalf("%+v", got)
	}
	if _, err := os.Stat(w.agent.marker("vm-0000fa11")); err == nil {
		t.Fatal("the marker of a failed create stayed")
	}
	if got := faultOf(w.result(t, noID)); got != "disk" {
		t.Fatalf("%q", got)
	}
}

func TestTheFaultOfEveryFailedStep(t *testing.T) {
	cases := []struct {
		err     error
		expired bool
		fault   orders.Fault
	}{
		{nil, false, ""},
		{images.ErrDisk, false, orders.Disk},
		{images.ErrDigest, true, orders.ImageDigest},
		{images.ErrFetch, true, orders.Deadline},
		{images.ErrFetch, false, orders.ImageFetch},
		// the step's own deadline cut the fetch short while the order's context lived
		{fmt.Errorf("%w: %w", images.ErrDeadline, images.ErrFetch), false, orders.Deadline},
	}
	for _, c := range cases {
		if got := imageFault(c.err, c.expired); got != c.fault {
			t.Errorf("%v %v: %q", c.err, c.expired, got)
		}
	}
	if got := limaResult("", lima.ErrBudget); faultOf(got) != "budget" || got.Tail != nil {
		t.Fatalf("%+v", got)
	}
	if got := limaResult("stalled", lima.ErrDeadline); faultOf(got) != "deadline" || *got.Tail != "stalled" {
		t.Fatalf("%+v", got)
	}
	// a call whose record could not be kept was ended at once: the closed fault of the launcher's own file
	if got := limaResult("", fmt.Errorf("%w: no room", lima.ErrRecord)); faultOf(got) != "disk" || got.Tail != nil {
		t.Fatalf("%+v", got)
	}
	if got := limaResult("ok", nil); got.Outcome != "done" {
		t.Fatalf("%+v", got)
	}
}

func TestADeleteOfAnImageThatCannotBeRemovedFailsDisk(t *testing.T) {
	w := newWorld(t)
	sha := strings.Repeat("c", 64)
	os.MkdirAll(filepath.Join(w.agent.Config.Images(), sha, "x"), 0o700)
	id := w.order(t, "delete", map[string]any{"image_sha256": sha})
	w.settle(t)
	if got := faultOf(w.result(t, id)); got != "disk" {
		t.Fatalf("%q", got)
	}
}

func TestACrossedBoundEndsTheLoopAndTheLauncherIsWithinItsBounds(t *testing.T) {
	w := newWorld(t)
	crossed := errors.New("limits: memory above the bound")
	w.agent.Bounds = func() error { return crossed }
	done := make(chan error, 1)
	go func() { done <- w.agent.Run(context.Background()) }()
	select {
	case err := <-done:
		if !errors.Is(err, crossed) {
			t.Fatalf("%v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a crossed bound did not end the loop")
	}
	if err := Within(); err != nil {
		t.Fatalf("the test process is beyond the launcher's bounds: %v", err)
	}
}

func TestTheMeterReadsTheBusyShareAndTheCounters(t *testing.T) {
	w := newWorld(t)
	meter := NewMeter(w.agent.Config.LimaHome(), uint32(os.Getuid()), nil, nil, nil)
	busy := 0
	for end := time.Now().Add(300 * time.Millisecond); time.Now().Before(end); {
		busy++
	}
	_, _ = meter.Measure()
	capacity, health := meter.Measure()
	if capacity.CPUCores < 1 || capacity.MemoryMiB == 0 || capacity.DiskSizeMiB == 0 || health.Processes < 1 ||
		health.Threads < 1 || health.RSSMiB == 0 || busy == 0 {
		t.Fatalf("%+v %+v", capacity, health)
	}
	full := NewMeter(w.agent.Config.LimaHome(), 0, w.agent.Lima.Budget, w.agent.Lima, &watchdog.Taker{})
	if _, counted := full.Measure(); counted.SpawnsRunning != 0 || counted.Deadlines != 0 || counted.WatchdogSnapshots != 0 {
		t.Fatalf("%+v", counted)
	}
}
