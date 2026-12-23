// Package spawn bounds the launcher's process creation (ADR-2020 L2): it starts only limactl, at most MaxConcurrent
// at a time and at most PerMinute in any minute. A start beyond either bound is refused and counted (the fault
// `budget` of the order and the counter `spawn_refusals` of the report), never queued.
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
	window    = time.Minute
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
}

// New is a budget of the bounds of L2 on the given clock (time.Now when nil).
func New(now func() time.Time) *Budget {
	return NewBounded(now, MaxConcurrent, PerMinute)
}

// NewBounded is a budget with other bounds (tests).
func NewBounded(now func() time.Time, max, perMinute int) *Budget {
	if now == nil {
		now = time.Now
	}
	return &Budget{now: now, max: max, perMinute: perMinute}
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
	if b.running >= b.max || len(b.starts) >= b.perMinute {
		b.refusals++
		return nil, ErrBudget
	}
	b.running++
	b.starts = append(b.starts, now)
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
