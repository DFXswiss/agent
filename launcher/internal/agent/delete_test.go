package agent

// The edges of an order's end and of a restart: a re-delivery at any moment of an order's end finds it running or finds
// its result and never runs it twice; a delete whose launcher ended between the removal and the record of the result
// answers `done` after the restart (its marker names it); an image a start holds is never removed; a snapshot stays
// pending until a report the hub accepted carried it, also across a restart.

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

// hold takes the order of the hub double's queue away from it, so only the test hands it to the launcher.
func (w *world) hold(t *testing.T) []byte {
	t.Helper()
	raw := w.last(t)
	w.hub.mu.Lock()
	w.hub.orders = nil
	w.hub.mu.Unlock()
	return raw
}

func TestAnOrderThatEndsIsAlwaysRunningOrRecorded(t *testing.T) {
	w := newWorld(t)
	w.start(t, "vm-00005100")
	w.settle(t)
	// the limactl double takes a second to delete vm-000051*: the order's end comes while it is re-delivered
	id := w.order(t, "delete", map[string]any{"vm_id": "vm-00005100"})
	raw := w.hold(t)
	ctx := context.Background()
	w.agent.take(ctx, raw)
	gaps := 0
	deadline := time.Now().Add(20 * time.Second)
	for time.Now().Before(deadline) {
		w.agent.mu.Lock()
		_, runs := w.agent.running[id]
		_, known := w.agent.recorded[id]
		w.agent.mu.Unlock()
		if !runs && !known {
			gaps++
		}
		if known {
			break
		}
		// the hub hands the order out again at any moment while it runs
		w.agent.take(ctx, raw)
	}
	if gaps != 0 {
		t.Fatalf("the order was neither running nor recorded %d times", gaps)
	}
	if got := strings.Count(calls(t, w), "delete --force vm-00005100"); got != 1 {
		t.Fatalf("the delete ran %d times:\n%s", got, calls(t, w))
	}
	w.agent.mu.Lock()
	result := w.agent.recorded[id]
	w.agent.mu.Unlock()
	if result.Outcome != "done" {
		t.Fatalf("%+v", result)
	}
}

// A delete of a VM whose launcher ended after limactl removed the instance and before the result was recorded: the
// marker names the order, so the re-delivered order answers `done` and runs nothing; another delete of the same VM
// is `not_found`.
func TestARestartBetweenTheRemovalOfAVMAndTheRecordAnswersTheDeleteDone(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	w.start(t, "vm-0000abcd")
	w.settle(t)
	id := w.order(t, "delete", map[string]any{"vm_id": "vm-0000abcd"})
	raw := w.hold(t)
	// what the first process did before it ended: the marker, then the removal - no `order_ended`
	if err := w.agent.markDelete(id, "vm-0000abcd"); err != nil {
		t.Fatal(err)
	}
	if _, err := w.agent.Lima.Run(context.Background(), 5*time.Second, "--tty=false", "delete", "--force",
		"vm-0000abcd"); err != nil {
		t.Fatal(err)
	}
	before := calls(t, w)
	w.again(t)
	w.redeliver(t, raw)
	w.settle(t)
	if got := w.result(t, id); got.Outcome != "done" {
		t.Fatalf("the re-delivered delete gave %+v", got)
	}
	if calls(t, w) != before {
		t.Fatalf("the re-delivered delete called limactl:\n%s", strings.TrimPrefix(calls(t, w), before))
	}
	if _, err := os.Stat(w.agent.deleteMarker("vm-0000abcd")); err == nil {
		t.Fatal("the marker stayed after the result was recorded")
	}
	other := w.order(t, "delete", map[string]any{"vm_id": "vm-0000abcd"})
	w.settle(t)
	if faultOf(w.result(t, other)) != "not_found" {
		t.Fatalf("another delete of a VM that is gone gave %+v", w.result(t, other))
	}
}

// The same for an image: the file is gone, the marker names the order, the re-delivery answers `done`.
func TestARestartBetweenTheRemovalOfAnImageAndTheRecordAnswersTheDeleteDone(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	w.start(t, "vm-0000abcd")
	w.settle(t)
	sha := w.digest()
	id := w.order(t, "delete", map[string]any{"image_sha256": sha})
	raw := w.hold(t)
	if err := w.agent.markDelete(id, "image:"+sha); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(w.agent.Images.Path(sha)); err != nil {
		t.Fatal(err)
	}
	if name := filepath.Base(w.agent.deleteMarker("image:" + sha)); name != "image-"+sha+".delete" {
		t.Fatalf("marker %s", name)
	}
	w.again(t)
	w.redeliver(t, raw)
	w.settle(t)
	if got := w.result(t, id); got.Outcome != "done" {
		t.Fatalf("the re-delivered delete of the image gave %+v", got)
	}
	if _, err := os.Stat(w.agent.deleteMarker("image:" + sha)); err == nil {
		t.Fatal("the marker stayed after the result was recorded")
	}
}

// A marker that names another order proves nothing about this one: its delete of a target that is gone is `not_found`,
// and the marker stays until it ages out.
func TestADeleteMarkerOfAnotherOrderAnswersNotFound(t *testing.T) {
	w := newWorld(t)
	write(t, w.agent.deleteMarker("vm-0000abcd"), "0193002d-0000-7000-8000-000000000777\n")
	id := w.order(t, "delete", map[string]any{"vm_id": "vm-0000abcd"})
	w.settle(t)
	if faultOf(w.result(t, id)) != "not_found" {
		t.Fatalf("%+v", w.result(t, id))
	}
	if _, err := os.Stat(w.agent.deleteMarker("vm-0000abcd")); err != nil {
		t.Fatal("the marker of another order was removed")
	}
}

// A delete of an image a start holds (from the check until limactl create read it) waits within its deadline, then fails
// `deadline` and leaves the file; once the start let go, the delete removes it.
func TestADeleteOfAnImageAStartHoldsFailsDeadlineAndKeepsIt(t *testing.T) {
	w := newWorld(t)
	sha := w.digest()
	path, release, err := w.agent.Images.Ensure(context.Background(), sha, int64(len(w.image)), 1<<30, imageAddress,
		10*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	id := "0193002d-0000-7000-8000-000000000778"
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	if got := w.agent.deleteImage(ctx, id, sha); faultOf(got) != "deadline" {
		t.Fatalf("a delete of an image in use gave %+v", got)
	}
	if _, err := os.Stat(path); err != nil {
		t.Fatal("an image a start holds was removed")
	}
	release()
	if got := w.agent.deleteImage(context.Background(), id, sha); got.Outcome != "done" {
		t.Fatalf("a delete after the start let go gave %+v", got)
	}
	if _, err := os.Stat(path); err == nil {
		t.Fatal("the image stayed")
	}
}

// A snapshot goes with the next report and stays pending while the hub does not accept a report; after a restart the
// snapshot no accepted report carried is pending again, and an accepted report ends it.
func TestASnapshotStaysPendingUntilAnAcceptedReportCarriedIt(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	taker := watchdog.NewTaker(w.agent.Log)
	taker.Table = func() ([]host.Proc, error) { return nil, nil }
	taker.Kernel = func() (host.Kernel, error) { return host.Kernel{}, nil }
	w.agent.Evidence = taker
	if !taker.Take("watchdog") {
		t.Fatal("no snapshot")
	}
	w.hub.mu.Lock()
	w.hub.down = true
	w.hub.mu.Unlock()
	w.agent.Round(context.Background())
	if taker.Pending() == nil {
		t.Fatal("a report that failed ended the snapshot")
	}
	// the launcher ends before a report reached the hub
	next := w.again(t)
	if next.Evidence.Pending() == nil || next.Evidence.Pending().Trigger != "watchdog" {
		t.Fatal("the snapshot no report carried was lost with the restart")
	}
	w.hub.mu.Lock()
	w.hub.down = false
	w.hub.mu.Unlock()
	next.Round(context.Background())
	w.hub.mu.Lock()
	sent := w.hub.reports[len(w.hub.reports)-1].Evidence
	w.hub.mu.Unlock()
	if sent == nil || sent.Trigger != "watchdog" || next.Evidence.Pending() != nil {
		t.Fatalf("the accepted report did not carry and end the snapshot: %+v", sent)
	}
	if w.again(t).Evidence.Pending() != nil {
		t.Fatal("a snapshot an accepted report carried is pending again after a restart")
	}
}

// Kernel readings above the contract's count (a kern.maxfiles of 1,048,576) are given at its bound, so the snapshot is
// one of the contract, a report carries it and its acceptance ends it.
func TestOversizedKernelReadingsAreGivenAtTheContractsBoundAndDelivered(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	taker := watchdog.NewTaker(w.agent.Log)
	taker.Table = func() ([]host.Proc, error) { return nil, nil }
	taker.Kernel = func() (host.Kernel, error) {
		return host.Kernel{FilesOpen: 2_000_000, FilesCeiling: 1_048_576, ProcsCeiling: 1 << 40,
			ProcsCeilingPerUID: watchdog.MaxCount + 1}, nil
	}
	w.agent.Evidence = taker
	if !taker.Take("deadline") {
		t.Fatal("no snapshot")
	}
	w.agent.Round(context.Background())
	w.hub.mu.Lock()
	sent := w.hub.reports[len(w.hub.reports)-1].Evidence
	w.hub.mu.Unlock()
	if sent == nil || taker.Pending() != nil {
		t.Fatalf("the snapshot was not delivered: %+v", sent)
	}
	for _, value := range []uint64{sent.FilesOpen, sent.FilesCeiling, sent.ProcsCeiling, sent.ProcsCeilingPerUID} {
		if value != watchdog.MaxCount {
			t.Fatalf("a kernel reading went out as %d: %+v", value, sent)
		}
	}
}

// A signed answer outside the report's contract - no open_orders, one beyond OpenOrdersMax, or not exactly the object
// with the one member `open_orders` (another member beside it, the name in another case, the member twice, an array)
// - shows no acceptance: the snapshot stays pending, also across a restart, until an answer of the contract comes.
func TestASnapshotStaysPendingAfterAnAnswerOutsideTheContract(t *testing.T) {
	for _, answer := range []string{
		`{}`, `{"open_orders":33}`, `{"open_orders":-1}`, `{"open_orders":null}`, `{"open_orders":0,"extra":1}`,
		`{"Open_Orders":0}`, `{"open_orders":0,"open_orders":0}`, `[0]`,
	} {
		w := newWorld(t)
		w.withLog(t)
		taker := watchdog.NewTaker(w.agent.Log)
		taker.Table = func() ([]host.Proc, error) { return nil, nil }
		taker.Kernel = func() (host.Kernel, error) { return host.Kernel{}, nil }
		w.agent.Evidence = taker
		if !taker.Take("watchdog") {
			t.Fatal("no snapshot")
		}
		listed := `{"orders":[],"report_s":15}`
		w.agent.Hub = answering{report: answer, orders: listed}
		w.agent.Round(context.Background())
		if taker.Pending() == nil {
			t.Errorf("%s ended the snapshot", answer)
			continue
		}
		next := w.again(t)
		if next.Evidence.Pending() == nil {
			t.Errorf("%s: the snapshot was lost with the restart", answer)
			continue
		}
		next.Hub = answering{report: `{"open_orders":0}`, orders: listed}
		next.Round(context.Background())
		if next.Evidence.Pending() != nil {
			t.Errorf("%s: an answer of the contract did not end the snapshot", answer)
		}
	}
}
