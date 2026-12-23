package spawn

// L2 (ADR-2020 section 6): the budget refuses and reports the 5th concurrent and the 61st start in a minute.

import (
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
	c.advance(Settle)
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
	c.advance(Settle)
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

// A process that ends after 60 starts and the process launchd starts at once in its place: the new one starts no
// fresh 60 at once but at most one a second until its first minute has passed, then its bounds of L2 alone; a budget
// for tests (NewBounded) has no such spacing.
func TestTwoProcessesWithinOneMinuteNeverStartAFreshMinuteAtOnce(t *testing.T) {
	c := &clock{now: time.Unix(1_800_000_000, 0)}
	first := New(c.Now)
	c.advance(Settle)
	for i := 0; i < PerMinute; i++ {
		release, err := first.Acquire()
		if err != nil {
			t.Fatalf("start %d of the first process refused: %v", i+1, err)
		}
		release()
		c.advance(100 * time.Millisecond)
	}
	second := New(c.Now)
	admitted := 0
	for i := 0; i < 10*PerMinute; i++ {
		if release, err := second.Acquire(); err == nil {
			admitted++
			release()
		}
		c.advance(100 * time.Millisecond)
	}
	// 60 s of tries every 100 ms: one a second, the first at once
	if admitted != int(Settle/Spacing) {
		t.Fatalf("the new process started %d calls in its first minute", admitted)
	}
	if _, _, refusals := second.Counts(); refusals != uint64(10*PerMinute-admitted) {
		t.Fatalf("refusals %d", refusals)
	}
	// past its first minute the spacing ends: four at once, once the starts of that minute left the window
	c.advance(Settle)
	for i := 0; i < MaxConcurrent; i++ {
		if _, err := second.Acquire(); err != nil {
			t.Fatalf("start %d after the first minute refused: %v", i+1, err)
		}
	}
	plain := NewBounded(c.Now, MaxConcurrent, PerMinute)
	for i := 0; i < MaxConcurrent; i++ {
		if _, err := plain.Acquire(); err != nil {
			t.Fatalf("a budget without spacing refused start %d: %v", i+1, err)
		}
	}
}

func TestTheBudgetHoldsUnderRacingStarts(t *testing.T) {
	budget := New(nil)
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
	if admitted > MaxConcurrent {
		t.Fatalf("%d starts ran at once", admitted)
	}
	if _, _, refusals := budget.Counts(); refusals != uint64(32-admitted) {
		t.Fatalf("refusals %d for %d admitted", refusals, admitted)
	}
}
