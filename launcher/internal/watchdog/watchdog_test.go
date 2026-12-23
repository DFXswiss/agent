package watchdog

// L7 (ADR-2020 section 6): a stalled loop ends the process within the limit.

import (
	"context"
	"os"
	"os/exec"
	"sync/atomic"
	"testing"
	"time"
)

func TestABeatingLoopIsNeverEnded(t *testing.T) {
	var exited atomic.Int32
	w := New(nil)
	w.Limit, w.Tick = 200*time.Millisecond, 10*time.Millisecond
	w.Exit = func(code int) { exited.Store(int32(code)) }
	ctx, cancel := context.WithCancel(context.Background())
	go w.Run(ctx)
	for i := 0; i < 50; i++ {
		w.Beat()
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	if exited.Load() != 0 {
		t.Fatal("a beating loop was ended")
	}
}

func TestAStalledLoopEndsTheProcessWithinTheLimitAfterOneSnapshot(t *testing.T) {
	var exited atomic.Int32
	var snapshots atomic.Int32
	w := New(func(trigger string) bool {
		if trigger != "watchdog" {
			t.Errorf("trigger %q", trigger)
		}
		snapshots.Add(1)
		return true
	})
	w.Limit, w.Tick = 100*time.Millisecond, 10*time.Millisecond
	ended := make(chan time.Time, 1)
	w.Exit = func(code int) { exited.Store(int32(code)); ended <- time.Now() }
	start := time.Now()
	w.Beat()
	go w.Run(context.Background())
	select {
	case at := <-ended:
		if at.Sub(start) > w.Limit+500*time.Millisecond {
			t.Fatalf("ended after %v", at.Sub(start))
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a stalled loop was not ended")
	}
	if exited.Load() != ExitCode || snapshots.Load() != 1 {
		t.Fatalf("exit %d after %d snapshots", exited.Load(), snapshots.Load())
	}
}

func TestAWatchdogWithoutASnapshotStillEndsAStalledLoop(t *testing.T) {
	ended := make(chan int, 1)
	w := New(nil)
	w.Limit, w.Tick = 50*time.Millisecond, 10*time.Millisecond
	w.Exit = func(code int) { ended <- code }
	go w.Run(context.Background())
	select {
	case code := <-ended:
		if code != ExitCode {
			t.Fatalf("exit %d", code)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a stalled loop was not ended")
	}
}

func TestASnapshotThatHangsDoesNotHoldTheExit(t *testing.T) {
	ended := make(chan struct{})
	w := New(func(string) bool { select {} })
	w.Limit, w.Tick = 50*time.Millisecond, 10*time.Millisecond
	w.Exit = func(int) { close(ended) }
	go w.Run(context.Background())
	select {
	case <-ended:
	case <-time.After(SnapshotLimit + 3*time.Second):
		t.Fatal("a hanging snapshot held the exit")
	}
}

const stallChild = "LAUNCHER_STALL_CHILD"

// The real exit: a process whose main loop stops beating ends itself with ExitCode while its main goroutine is still
// blocked.
func TestAStalledProcessEndsItselfWithItsExitCode(t *testing.T) {
	if os.Getenv(stallChild) != "" {
		w := New(nil)
		w.Limit, w.Tick = 300*time.Millisecond, 20*time.Millisecond
		go w.Run(context.Background())
		select {} // the main loop stalls
	}
	command := exec.Command(os.Args[0], "-test.run=^TestAStalledProcessEndsItselfWithItsExitCode$")
	command.Env = append(os.Environ(), stallChild+"=1")
	start := time.Now()
	err := command.Run()
	exit, ok := err.(*exec.ExitError)
	if !ok || exit.ExitCode() != ExitCode {
		t.Fatalf("the stalled child ended with %v", err)
	}
	if time.Since(start) > 10*time.Second {
		t.Fatalf("the stalled child ended after %v", time.Since(start))
	}
}
