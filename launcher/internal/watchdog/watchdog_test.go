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

// The beat is measured on the watchdog's own clock alone: while the injected monotonic clock stands still, no time
// passes for the watchdog whatever the wall clock does (a step back or forward of the system time changes neither), and
// once it passed the limit the stalled loop ends.
func TestOnlyTheMonotonicClockMeasuresTheBeat(t *testing.T) {
	var elapsed atomic.Int64
	ended := make(chan int, 1)
	w := New(nil)
	w.Clock = func() time.Duration { return time.Duration(elapsed.Load()) }
	w.Limit, w.Tick = 100*time.Millisecond, 10*time.Millisecond
	w.Exit = func(code int) { ended <- code }
	w.Beat()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go w.Run(ctx)
	select {
	case <-ended:
		t.Fatal("the loop was ended while its clock stood still")
	case <-time.After(10 * w.Limit):
	}
	elapsed.Store(int64(w.Limit - time.Millisecond))
	if w.Stalled() != w.Limit-time.Millisecond {
		t.Fatalf("stalled %v", w.Stalled())
	}
	elapsed.Store(int64(w.Limit))
	select {
	case code := <-ended:
		if code != ExitCode {
			t.Fatalf("exit %d", code)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a stalled loop was not ended")
	}
}

// The default clock is the time since New on Go's monotonic clock: it starts near zero and never goes back.
func TestTheDefaultClockIsMonotonic(t *testing.T) {
	w := New(nil)
	first := w.Clock()
	time.Sleep(10 * time.Millisecond)
	second := w.Clock()
	if first < 0 || first > time.Second || second < first+10*time.Millisecond {
		t.Fatalf("clock %v then %v", first, second)
	}
}

// A watchdog whose context ended stops without a look and ends nothing: its tick of an hour never comes, so only the
// end of the context can end Run.
func TestAWatchdogStopsWhenItsContextEnds(t *testing.T) {
	w := New(nil)
	w.Tick = time.Hour
	exited := false
	w.Exit = func(int) { exited = true }
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	w.Run(ctx)
	if exited {
		t.Fatal("a watchdog whose context ended ended the process")
	}
}

// A look that finds the beat within the limit looks again at the next tick; a look that finds it at the limit ends the
// process. The clock counts the looks, so the order of the looks decides alone, not their time.
func TestAWatchdogLooksAgainWhileTheBeatIsWithinTheLimit(t *testing.T) {
	w := New(nil)
	w.Tick = time.Millisecond
	var looks atomic.Int32
	w.Clock = func() time.Duration {
		// the beat below and the first look find no time passed, the second look the whole limit
		if looks.Add(1) < 3 {
			return 0
		}
		return w.Limit
	}
	w.Beat()
	code := 0
	w.Exit = func(exit int) { code = exit }
	w.Run(context.Background())
	if code != ExitCode || looks.Load() != 3 {
		t.Fatalf("exit %d after %d readings of the clock", code, looks.Load())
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
