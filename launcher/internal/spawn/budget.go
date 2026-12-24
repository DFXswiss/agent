// Package spawn bounds the launcher's process creation (ADR-2020 L2): it starts only limactl, at most MaxConcurrent
// at a time and at most PerMinute in any minute. A start beyond either bound is refused and counted (the counter
// `spawn_refusals` of the report), never queued.
//
// The starts of the minute before a restart are kept nowhere (L5: no state of the launcher's own besides its key, its
// configuration and its log, and the log holds no record per start), so a new process cannot know how many starts of
// the process before it are still within the last minute. It therefore starts nothing during its first Hold, one whole
// window: every start of a new process comes at least one window after every start of the process before it (which
// had ended before the new one was made), so no 60 seconds ever hold starts of two processes, and PerMinute holds
// across any number of restarts. The hold delays a start and refuses none: a start that only the hold keeps back waits
// for it within its order's deadline (Wait), so no order fails for arriving in a new process's first minute.
package spawn

import (
	"context"
	"errors"
	"sync"
	"time"
)

const (
	// MaxConcurrent is the bound of limactl calls running at once (contracts/launcher/objects.json, health
	// spawns_running at most 4).
	MaxConcurrent = 4
	// PerMinute is the bound of limactl starts in any 60 seconds.
	PerMinute = 60
	// Hold is the first span of a new process in which it starts nothing: one whole window of PerMinute.
	Hold   = window
	window = time.Minute
)

// ErrBudget is the refusal of a start beyond a bound.
var ErrBudget = errors.New("spawn: budget")

// ErrEnded is a start whose caller's deadline ended before it was admitted (Wait): nothing was started.
var ErrEnded = errors.New("spawn: the caller's deadline ended")

// Budget is the bound of process starts; the zero value is not usable, use New.
type Budget struct {
	mu        sync.Mutex
	now       func() time.Time
	max       int
	perMinute int
	running   int
	starts    []time.Time
	refusals  uint64

	// born is when the budget was made, hold how long after it nothing starts (0: no hold)
	born time.Time
	hold time.Duration
}

// New is a budget of the bounds of L2 on the given clock (time.Now when nil), for a new process: it starts nothing
// during its first Hold.
func New(now func() time.Time) *Budget { return NewHeld(now, Hold) }

// NewHeld is a budget of the bounds of L2 that starts nothing during its first hold (tests take a shorter one).
func NewHeld(now func() time.Time, hold time.Duration) *Budget {
	budget := NewBounded(now, MaxConcurrent, PerMinute)
	budget.hold = hold
	return budget
}

// NewBounded is a budget with other bounds and without the hold of a new process (tests).
func NewBounded(now func() time.Time, max, perMinute int) *Budget {
	if now == nil {
		now = time.Now
	}
	return &Budget{now: now, max: max, perMinute: perMinute, born: now()}
}

// held is how long the hold of a new process still keeps a start back (0 or less: no longer).
func (b *Budget) held(now time.Time) time.Duration { return b.born.Add(b.hold).Sub(now) }

func (b *Budget) prune(now time.Time) {
	kept := b.starts[:0]
	for _, at := range b.starts {
		if now.Sub(at) < window {
			kept = append(kept, at)
		}
	}
	b.starts = kept
}

// full is whether a start now is beyond MaxConcurrent or PerMinute. The caller holds b.mu and pruned the starts.
func (b *Budget) full() bool { return b.running >= b.max || len(b.starts) >= b.perMinute }

// Acquire admits one start: its release must be called once the process ended. Beyond a bound, or within the hold of a
// new process, it returns ErrBudget and counts the refusal.
func (b *Budget) Acquire() (release func(), err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	now := b.now()
	b.prune(now)
	if b.full() || b.held(now) > 0 {
		b.refusals++
		return nil, ErrBudget
	}
	return b.admit(now), nil
}

// Wait admits one start like Acquire, except that a start the hold of a new process alone keeps back waits for the
// hold's end (on the real clock) instead of being refused; a start beyond MaxConcurrent or PerMinute is refused at once
// and counted (ErrBudget). A start whose ctx ended - before the call, or while it waits - is never admitted: it gets
// ErrEnded, which no bound caused, so it is no refusal of the budget.
func (b *Budget) Wait(ctx context.Context) (release func(), err error) {
	for {
		b.mu.Lock()
		now := b.now()
		b.prune(now)
		wait := b.held(now)
		switch {
		case ctx.Err() != nil:
			b.mu.Unlock()
			return nil, ErrEnded
		case b.full():
			b.refusals++
			b.mu.Unlock()
			return nil, ErrBudget
		case wait <= 0:
			release = b.admit(now)
			b.mu.Unlock()
			return release, nil
		}
		b.mu.Unlock()
		timer := time.NewTimer(wait)
		select {
		case <-ctx.Done():
			timer.Stop()
			return nil, ErrEnded
		case <-timer.C:
		}
	}
}

// admit counts one start now and returns its release. The caller holds b.mu.
func (b *Budget) admit(now time.Time) func() {
	b.running++
	b.starts = append(b.starts, now)
	var once sync.Once
	return func() {
		once.Do(func() {
			b.mu.Lock()
			b.running--
			b.mu.Unlock()
		})
	}
}

// Counts are the figures of the report's health: running now, started in the last minute and refused since start.
func (b *Budget) Counts() (running, lastMinute int, refusals uint64) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.prune(b.now())
	return b.running, len(b.starts), b.refusals
}
