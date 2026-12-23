// Package spawn bounds the launcher's process creation (ADR-2020 L2): it starts only limactl, at most MaxConcurrent
// at a time and at most PerMinute in any minute. A start beyond either bound is refused and counted (the fault
// `budget` of the order and the counter `spawn_refusals` of the report), never queued.
//
// The starts of the minute before a restart are kept nowhere (L5: no state of the launcher's own besides its log, and
// the log holds no record per start). So a new process starts at most one call per Spacing until its first minute has
// passed (Settle): in any 60 seconds across a restart at most PerMinute starts of the process before it and at most one
// a second of the new one, never a fresh PerMinute at once after a crash.
package spawn

import (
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
	// Settle is the first span of a new process in which its starts are spaced by Spacing.
	Settle = time.Minute
	// Spacing is the least time between two starts of a new process during Settle.
	Spacing = time.Second
	window  = time.Minute
)

// ErrBudget is the refusal of a start beyond a bound.
var ErrBudget = errors.New("spawn: budget")

// Budget is the bound of process starts; the zero value is not usable, use New.
type Budget struct {
	mu        sync.Mutex
	now       func() time.Time
	max       int
	perMinute int
	running   int
	starts    []time.Time
	refusals  uint64

	// born is when the budget was made, settle how long after it starts are spaced (0: never), last the newest start
	born   time.Time
	settle time.Duration
	last   time.Time
}

// New is a budget of the bounds of L2 on the given clock (time.Now when nil), for a new process: during its first
// Settle it admits at most one start per Spacing.
func New(now func() time.Time) *Budget {
	budget := NewBounded(now, MaxConcurrent, PerMinute)
	budget.settle = Settle
	return budget
}

// NewBounded is a budget with other bounds and without the spacing of a new process (tests).
func NewBounded(now func() time.Time, max, perMinute int) *Budget {
	if now == nil {
		now = time.Now
	}
	return &Budget{now: now, max: max, perMinute: perMinute, born: now()}
}

// settling is whether a start now comes within Spacing of the last one during the first Settle of the process.
func (b *Budget) settling(now time.Time) bool {
	return now.Sub(b.born) < b.settle && !b.last.IsZero() && now.Sub(b.last) < Spacing
}

func (b *Budget) prune(now time.Time) {
	kept := b.starts[:0]
	for _, at := range b.starts {
		if now.Sub(at) < window {
			kept = append(kept, at)
		}
	}
	b.starts = kept
}

// Acquire admits one start: its release must be called once the process ended. Beyond a bound it returns ErrBudget
// and counts the refusal.
func (b *Budget) Acquire() (release func(), err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	now := b.now()
	b.prune(now)
	if b.running >= b.max || len(b.starts) >= b.perMinute || b.settling(now) {
		b.refusals++
		return nil, ErrBudget
	}
	b.running++
	b.starts = append(b.starts, now)
	b.last = now
	var once sync.Once
	return func() {
		once.Do(func() {
			b.mu.Lock()
			b.running--
			b.mu.Unlock()
		})
	}, nil
}

// Counts are the figures of the report's health: running now, started in the last minute and refused since start.
func (b *Budget) Counts() (running, lastMinute int, refusals uint64) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.prune(b.now())
	return b.running, len(b.starts), b.refusals
}
