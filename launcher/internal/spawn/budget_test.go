package spawn

// L2 (ADR-2020 section 6): the budget refuses and reports the 5th concurrent and the 61st start in a minute.

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"
)

type clock struct {
	mu  sync.Mutex
	now time.Time
}

func (c *clock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

func (c *clock) advance(d time.Duration) {
	c.mu.Lock()
	c.now = c.now.Add(d)
	c.mu.Unlock()
}

func TestTheFifthConcurrentStartIsRefusedAndReported(t *testing.T) {
	c := &clock{now: time.Unix(1_800_000_000, 0)}
	budget := New(c.Now)
	// a process past its first minute: the bounds of L2 alone
	c.advance(Hold)
	var releases []func()
	for i := 0; i < MaxConcurrent; i++ {
		release, err := budget.Acquire()
		if err != nil {
			t.Fatalf("start %d refused: %v", i+1, err)
		}
		releases = append(releases, release)
	}
	if _, err := budget.Acquire(); !errors.Is(err, ErrBudget) {
		t.Fatalf("the 5th concurrent start was not refused: %v", err)
	}
	running, minute, refusals := budget.Counts()
	if running != 4 || minute != 4 || refusals != 1 {
		t.Fatalf("counts %d %d %d", running, minute, refusals)
	}
	releases[0]()
	releases[0]() // a second release changes nothing
	if running, _, _ := budget.Counts(); running != 3 {
		t.Fatalf("running %d after one release", running)
	}
	if _, err := budget.Acquire(); err != nil {
		t.Fatalf("a start after a release was refused: %v", err)
	}
}

func TestTheSixtyFirstStartInAMinuteIsRefusedAndReported(t *testing.T) {
	c := &clock{now: time.Unix(1_800_000_000, 0)}
	budget := New(c.Now)
	c.advance(Hold)
	for i := 0; i < PerMinute; i++ {
		release, err := budget.Acquire()
		if err != nil {
			t.Fatalf("start %d refused: %v", i+1, err)
		}
		release()
		c.advance(500 * time.Millisecond)
	}
	if _, err := budget.Acquire(); !errors.Is(err, ErrBudget) {
		t.Fatalf("the 61st start within a minute was not refused: %v", err)
	}
	if _, minute, refusals := budget.Counts(); minute != PerMinute || refusals != 1 {
		t.Fatalf("last minute %d, refusals %d", minute, refusals)
	}
	// the first start leaves the window after 60 s: one more start is admitted
	c.advance(30*time.Second + time.Millisecond)
	release, err := budget.Acquire()
	if err != nil {
		t.Fatalf("a start after the window moved was refused: %v", err)
	}
	release()
}

// A process that ends after 60 starts and the process launchd starts at once in its place, which tries a start every
// 100 ms: the starts of both processes together never exceed PerMinute in any 60 seconds of the shared clock, the new
// one starts nothing during its Hold and its bounds of L2 alone after it; a budget for tests (NewBounded) has no hold.
func TestTwoProcessesNeverExceedTheMinuteBoundTogether(t *testing.T) {
	c := &clock{now: time.Unix(1_800_000_000, 0)}
	var starts []time.Time
	try := func(budget *Budget) bool {
		release, err := budget.Acquire()
		if err != nil {
			return false
		}
		starts = append(starts, c.Now())
		release()
		return true
	}
	first := New(c.Now)
	c.advance(Hold)
	for i := 0; i < PerMinute; i++ {
		if !try(first) {
			t.Fatalf("start %d of the first process refused", i+1)
		}
		c.advance(100 * time.Millisecond)
	}
	second := New(c.Now)
	held := 0
	for i := 0; i < 20*PerMinute; i++ {
		if !try(second) && c.Now().Sub(time.Unix(1_800_000_000, 0)) < 3*Hold {
			held++
		}
		c.advance(100 * time.Millisecond)
	}
	for i, at := range starts {
		within := 0
		for _, other := range starts[i:] {
			if other.Sub(at) < window {
				within++
			}
		}
		if within > PerMinute {
			t.Fatalf("%d starts of both processes within the minute from %v", within, at)
		}
	}
	if len(starts) <= PerMinute {
		t.Fatalf("the new process started nothing after its hold: %d starts", len(starts))
	}
	if after := starts[PerMinute]; after.Sub(starts[PerMinute-1]) < window {
		t.Fatalf("the new process started %v after the last start of the process before it", after.Sub(starts[PerMinute-1]))
	}
	if held == 0 {
		t.Fatal("the hold of the new process refused nothing")
	}
	plain := NewBounded(c.Now, MaxConcurrent, PerMinute)
	for i := 0; i < MaxConcurrent; i++ {
		if _, err := plain.Acquire(); err != nil {
			t.Fatalf("a budget without hold refused start %d: %v", i+1, err)
		}
	}
}

// Wait, on the real clock: a start of a new process within its hold waits for the hold's end and is admitted, one whose
// context ends meanwhile is refused, and a start beyond a bound is refused at once without a wait.
func TestAStartWithinTheHoldWaitsAndAStartBeyondABoundIsRefusedAtOnce(t *testing.T) {
	ctx := context.Background()
	const hold = 300 * time.Millisecond
	budget := NewHeld(nil, hold)
	began := time.Now()
	first, err := budget.Wait(ctx)
	if err != nil {
		t.Fatalf("a start within the hold was refused: %v", err)
	}
	first()
	if waited := time.Since(began); waited < hold/2 {
		t.Fatalf("a start within the hold waited only %v", waited)
	}
	if _, _, refusals := budget.Counts(); refusals != 0 {
		t.Fatalf("the hold refused %d starts", refusals)
	}
	if _, err := budget.Wait(ctx); err != nil {
		t.Fatalf("a start after the hold was refused: %v", err)
	}
	// a context that ends while its start waits for a hold of an hour: the wait ends with it, not with the hold
	held := NewHeld(nil, time.Hour)
	if _, err := held.Wait(&endingContext{Context: ctx, done: make(chan struct{})}); !errors.Is(err, ErrEnded) {
		t.Fatalf("a start whose deadline ended within the hold was admitted: %v", err)
	}
	if running, minute, refusals := held.Counts(); running != 0 || minute != 0 || refusals != 0 {
		t.Fatalf("an ended deadline counted %d %d %d", running, minute, refusals)
	}
	one := NewBounded(nil, 1, PerMinute)
	running, err := one.Wait(ctx)
	if err != nil {
		t.Fatal(err)
	}
	// a hold of an hour would keep a start that waits: the refusal beyond the bound comes before any wait
	one.hold = time.Hour
	if _, err := one.Wait(ctx); !errors.Is(err, ErrBudget) {
		t.Fatalf("a start beyond the bound: %v", err)
	}
	running()
}

// endingContext is a context that ends while Wait waits: its first look (Err) finds it running and ends it, so Done is
// closed before Wait's select and every later look finds it ended.
type endingContext struct {
	context.Context
	done   chan struct{}
	looked bool
}

func (c *endingContext) Err() error {
	if !c.looked {
		c.looked = true
		close(c.done)
		return nil
	}
	return context.Canceled
}

func (c *endingContext) Done() <-chan struct{} { return c.done }

// A start whose context ended before the call is never admitted, also when the hold is over and a place is free: it
// is ErrEnded, not a refusal of the budget, and nothing is counted.
func TestAStartWhoseDeadlineEndedIsNeverAdmitted(t *testing.T) {
	ended, cancel := context.WithCancel(context.Background())
	cancel()
	for _, budget := range []*Budget{NewBounded(nil, MaxConcurrent, PerMinute), NewHeld(nil, time.Millisecond)} {
		time.Sleep(2 * time.Millisecond)
		if release, err := budget.Wait(ended); !errors.Is(err, ErrEnded) || release != nil {
			t.Fatalf("a start after its deadline: %v", err)
		}
		if running, minute, refusals := budget.Counts(); running != 0 || minute != 0 || refusals != 0 {
			t.Fatalf("counts %d %d %d", running, minute, refusals)
		}
	}
}

// 32 starts race for the four places: exactly MaxConcurrent run at once. The budget has no hold of a new process
// (NewBounded), which would admit none of them.
func TestTheBudgetHoldsUnderRacingStarts(t *testing.T) {
	budget := NewBounded(nil, MaxConcurrent, PerMinute)
	var wg, tried sync.WaitGroup
	var mu sync.Mutex
	admitted := 0
	hold := make(chan struct{})
	for i := 0; i < 32; i++ {
		wg.Add(1)
		tried.Add(1)
		go func() {
			defer wg.Done()
			release, err := budget.Acquire()
			tried.Done()
			if err != nil {
				return
			}
			mu.Lock()
			admitted++
			mu.Unlock()
			<-hold
			release()
		}()
	}
	tried.Wait()
	close(hold)
	wg.Wait()
	if admitted != MaxConcurrent {
		t.Fatalf("%d starts ran at once, not %d", admitted, MaxConcurrent)
	}
	if _, _, refusals := budget.Counts(); refusals != uint64(32-admitted) {
		t.Fatalf("refusals %d for %d admitted", refusals, admitted)
	}
}
