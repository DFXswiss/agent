package agent

// The edges of the loop and of an order's files the other tests do not reach: a record that cannot be encoded, a delete
// whose marker cannot be written, an image that goes before its removal, a target given free once its call settled, an
// instance no order made, a restarted start whose instance runs, a create that failed after it made its
// instance, a restored result that waits already, a round beyond its limit and the clean-up of what the launcher cannot
// remove.

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/orders"
	"github.com/DFXswiss/agent/launcher/internal/state"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
	"github.com/DFXswiss/agent/launcher/internal/whole"
)

// replace sets variable to value for the test and gives it its value back at the test's end.
func replace[T any](t *testing.T, variable *T, value T) {
	t.Helper()
	saved := *variable
	*variable = value
	t.Cleanup(func() { *variable = saved })
}

// parsed is the checked order of the hub double's newest order, as take hands it to Execute.
func (w *world) parsed(t *testing.T) *orders.Order {
	t.Helper()
	order, fault := orders.Parse(w.last(t), device, w.agent.HubKey, time.Now())
	if fault != "" {
		t.Fatalf("the order was refused %s", fault)
	}
	return order
}

// A record that cannot be encoded is not written, and Note gives the encoder's error, so a caller that removes
// something once its record is written (end) keeps it.
func TestARecordThatCannotBeEncodedIsNotWritten(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	err := w.agent.Note("unencodable", map[string]any{"value": make(chan int)})
	var unsupported *json.UnsupportedTypeError
	if !errors.As(err, &unsupported) {
		t.Fatalf("the record gave %v", err)
	}
	if logged(t, w, `"event":"unencodable"`) {
		t.Fatal("a record that cannot be encoded was written")
	}
}

// A delete whose marker cannot be written fails `disk` and removes nothing: no limactl delete of the VM runs, and the
// image file stays.
func TestADeleteWhoseMarkerCannotBeWrittenFailsDiskAndRemovesNothing(t *testing.T) {
	w := newWorld(t)
	replace(t, &writeWhole, func(path string, data []byte) error {
		if strings.HasSuffix(path, deleteSuffix) {
			return errors.New("write: no space left on device")
		}
		return whole.Write(path, data)
	})
	vm := "vm-0000de01"
	if err := os.MkdirAll(w.agent.instanceDir(vm), 0o700); err != nil {
		t.Fatal(err)
	}
	got := w.agent.deleteVM(context.Background(), "0193002d-0000-7000-8000-000000000a01", vm)
	if got.Outcome != "failed" || faultOf(got) != string(orders.Disk) || got.Tail != nil {
		t.Fatalf("the delete of the VM gave %+v", got)
	}
	if _, err := os.Lstat(w.agent.instanceDir(vm)); err != nil || called(calls(t, w), "delete --force "+vm) != 0 {
		t.Fatalf("the VM was deleted without its marker:\n%s", calls(t, w))
	}
	w.holdImage(t)
	sha := w.digest()
	got = w.agent.deleteImage(context.Background(), "0193002d-0000-7000-8000-000000000a02", sha)
	if got.Outcome != "failed" || faultOf(got) != string(orders.Disk) || got.Tail != nil {
		t.Fatalf("the delete of the image gave %+v", got)
	}
	if _, err := os.Lstat(w.agent.Images.Path(sha)); err != nil {
		t.Fatal("the image was removed without its marker")
	}
}

// An image that goes between the delete's check and its removal - another hand removed it - fails the delete
// `not_found`.
func TestAnImageThatGoesBeforeItsRemovalFailsTheDeleteNotFound(t *testing.T) {
	w := newWorld(t)
	w.holdImage(t)
	sha := w.digest()
	replace(t, &writeWhole, func(path string, data []byte) error {
		if path == w.agent.deleteMarker("image:"+sha) {
			if err := os.Remove(w.agent.Images.Path(sha)); err != nil {
				return err
			}
		}
		return whole.Write(path, data)
	})
	got := w.agent.deleteImage(context.Background(), "0193002d-0000-7000-8000-000000000a03", sha)
	if got.Outcome != "failed" || faultOf(got) != string(orders.NotFound) || got.Tail != nil {
		t.Fatalf("the delete of an image that went gave %+v", got)
	}
}

// A target whose holding call was confirmed gone since (its settled channel is closed) is given free by the next order
// on it: the log names the release, and the order begins and ends.
func TestATargetWhoseCallSettledIsGivenFreeToTheNextOrder(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	vm := "vm-000000fe"
	settled := make(chan struct{})
	close(settled)
	w.agent.mu.Lock()
	w.agent.held[vm], w.agent.busy[vm] = settled, true
	w.agent.mu.Unlock()
	id := w.order(t, "stop", map[string]any{"vm_id": vm})
	w.agent.take(context.Background(), w.hold(t))
	w.agent.mu.Lock()
	_, held := w.agent.held[vm]
	w.agent.mu.Unlock()
	if held || !logged(t, w, `"event":"target_released"`, `"target":"`+vm+`"`) ||
		!logged(t, w, `"event":"order_begun"`, id) {
		t.Fatal("the target whose call settled was not given free")
	}
	w.idle(t)
	w.agent.mu.Lock()
	result := w.agent.recorded[id]
	w.agent.mu.Unlock()
	if faultOf(result) != string(orders.NotFound) {
		t.Fatalf("the order on the freed target gave %+v", result)
	}
}

// An instance whose directory names no start order - no order file beside it and no marker - is no VM of this order:
// the start fails `exists` and calls nothing.
func TestAnInstanceNoOrderNamesFailsTheStartExists(t *testing.T) {
	w := newWorld(t)
	vm := "vm-0000e001"
	if err := os.MkdirAll(w.agent.instanceDir(vm), 0o700); err != nil {
		t.Fatal(err)
	}
	w.start(t, vm)
	got := w.agent.Execute(context.Background(), w.parsed(t))
	if got.Outcome != "failed" || faultOf(got) != string(orders.Exists) || got.Tail != nil {
		t.Fatalf("the start of an instance no order names gave %+v", got)
	}
	if made := calls(t, w); made != "" {
		t.Fatalf("limactl ran:\n%s", made)
	}
}

// A re-delivered start whose instance its marker names and whose host agent lives (its pid file names a live process of
// the launcher's account, here a child of the test that the world's clean-up may end) is done: the instance takes the
// order's ID, the marker goes and limactl is not called.
func TestARestartedStartWhoseInstanceRunsIsDone(t *testing.T) {
	w := newWorld(t)
	host := exec.Command("sleep", "60")
	if err := host.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = host.Process.Kill()
		_ = host.Wait()
	})
	vm := "vm-0000e002"
	dir := w.agent.instanceDir(vm)
	write(t, filepath.Join(dir, "lima.yaml"), "disk: \"40GiB\"\n")
	write(t, filepath.Join(dir, "disk"), "disk")
	write(t, filepath.Join(dir, "ha.pid"), strconv.Itoa(host.Process.Pid)+"\n")
	id := w.start(t, vm)
	write(t, w.agent.marker(vm), id+"\n")
	got := w.agent.Execute(context.Background(), w.parsed(t))
	if !reflect.DeepEqual(got, done()) {
		t.Fatalf("the start of a running instance gave %+v", got)
	}
	if made := calls(t, w); made != "" {
		t.Fatalf("limactl ran:\n%s", made)
	}
	if instance := state.ReadInstance(dir, vm); instance.State != state.Running || instance.Order != id {
		t.Fatalf("instance %+v", instance)
	}
	if _, err := os.Lstat(w.agent.marker(vm)); err == nil {
		t.Fatal("the marker stayed after the instance took the order's ID")
	}
}

// A create that failed after it made the instance directory keeps the marker of its start, so a restart finds the order
// that made the directory; the order fails `limactl` with the tail.
func TestAFailedCreateThatLeftItsInstanceKeepsItsMarker(t *testing.T) {
	w := newWorld(t)
	failing := "#!/bin/sh\n" +
		"echo \"$*\" >> \"$LIMA_HOME/../calls\"\n" +
		"[ \"$2\" = create ] || exit 0\n" +
		"mkdir -p \"$LIMA_HOME/${3#--name=}\"\n" +
		"echo \"FATA[0000] the disk is full\" >&2\n" +
		"exit 3\n"
	if err := os.WriteFile(w.agent.Lima.Limactl, []byte(failing), 0o755); err != nil {
		t.Fatal(err)
	}
	vm := "vm-0000fa12"
	id := w.start(t, vm)
	got := w.agent.Execute(context.Background(), w.parsed(t))
	if faultOf(got) != string(orders.Limactl) || got.Tail == nil || !strings.Contains(*got.Tail, "the disk is full") {
		t.Fatalf("the failed create gave %+v", got)
	}
	if _, err := os.Lstat(w.agent.instanceDir(vm)); err != nil {
		t.Fatal("the create made no instance directory")
	}
	if raw, err := os.ReadFile(w.agent.marker(vm)); err != nil || strings.TrimSpace(string(raw)) != id {
		t.Fatalf("the marker of the start is %q (%v)", raw, err)
	}
}

// A log that names the result of an order twice before it was sent - its end, then the same order's result queued again
// with another outcome - restores the later result at the place of the first: a result that waits keeps its place.
func TestARestoredResultThatWaitsAlreadyKeepsItsPlace(t *testing.T) {
	w := newWorld(t)
	w.withLog(t)
	first, second := "0193002d-0000-7000-8000-000000000a21", "0193002d-0000-7000-8000-000000000a22"
	w.agent.Note(endedEvent, map[string]any{"order_id": first, "outcome": "done"})
	w.agent.Note(endedEvent, map[string]any{"order_id": second, "outcome": "done"})
	w.agent.Note(queuedEvent, map[string]any{"order_id": first, "outcome": "failed", "fault": "deadline"})
	next := w.again(t)
	if got := waitingOrder(next); !slices.Equal(got, []string{first, second}) {
		t.Fatalf("the results wait in the order %v", got)
	}
	next.mu.Lock()
	result := next.outbox[first].result
	next.mu.Unlock()
	if !reflect.DeepEqual(result, failed(orders.Deadline, nil)) {
		t.Fatalf("the restored result is %+v", result)
	}
}

// The loop beats only while no round outlived RoundLimit, so the watchdog ends a process whose round hangs; and while a
// round runs the loop starts no second one beside it, also when the next one is due.
func TestTheLoopStopsBeatingForARoundBeyondItsLimit(t *testing.T) {
	now := time.Date(2026, 12, 24, 12, 0, 0, 0, time.UTC)
	crossed := errors.New("limits: memory above the bound")
	for _, c := range []struct {
		name    string
		started time.Time
		beats   bool
	}{
		{"a round beyond its limit", now.Add(-RoundLimit - time.Second), false},
		{"a round within its limit", now.Add(-2 * RoundFloor), true},
	} {
		// a beat stores the watchdog's clock, which stands at a minute: a watchdog never beaten has stalled since
		dog := &watchdog.Watchdog{Limit: time.Hour, Tick: time.Hour, Clock: func() time.Duration { return time.Minute }}
		checks := 0
		a := &Agent{Watchdog: dog, Now: func() time.Time { return now }, Bounds: func() error {
			// the check of the second pass ends the loop; the kick below makes that pass follow the first at once
			checks++
			if checks == 2 {
				return crossed
			}
			return nil
		}}
		a.Init()
		a.inRound, a.roundStarted = true, c.started
		a.Kick()
		if err := a.Run(context.Background()); !errors.Is(err, crossed) {
			t.Fatalf("%s: the loop ended with %v", c.name, err)
		}
		if beaten := dog.Stalled() == 0; beaten != c.beats {
			t.Errorf("%s: the loop beat %v", c.name, beaten)
		}
		if !a.inRound || !a.roundStarted.Equal(c.started) {
			t.Errorf("%s: a second round started beside the running one", c.name)
		}
	}
}

// The clean-up at the start keeps what it does not own and what it cannot remove: a file beside the VMs is no instance
// directory, and a template that is a directory with content stays and is not counted.
func TestTheCleanUpKeepsWhatItCannotRemove(t *testing.T) {
	w := newWorld(t)
	kept := []string{
		filepath.Join(w.agent.Config.LimaHome(), "notes"),
		filepath.Join(w.agent.Config.Run(), "vm-0000000e.yaml", "content"),
	}
	for _, path := range kept {
		write(t, path, "kept\n")
	}
	if removed := w.agent.CleanRun(); removed != 0 {
		t.Fatalf("%d removed", removed)
	}
	for _, path := range kept {
		if _, err := os.Lstat(path); err != nil {
			t.Fatalf("%s went", path)
		}
	}
}
