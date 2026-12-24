// Package watchdog ends the launcher when its main loop stalls (ADR-2020 L7): the loop beats every second, and a
// separate goroutine ends the process when the beat stops for Limit; launchd's KeepAlive starts it again, and its job
// names no UserName, so the restart needs no directory lookup either. Before it ends the process the watchdog writes
// one evidence snapshot (D-2020-17, evidence.go), bounded in time itself: a snapshot that does not return within
// SnapshotLimit does not hold the exit.
package watchdog

import (
	"context"
	"os"
	"sync/atomic"
	"time"
)

const (
	// Limit is how long the beat may stop.
	Limit = 30 * time.Second
	// Tick is how often the watchdog looks.
	Tick = time.Second
	// SnapshotLimit bounds the snapshot before the exit.
	SnapshotLimit = 5 * time.Second
	// ExitCode is the exit of a stalled launcher.
	ExitCode = 73
)

// Watchdog watches the beat.
type Watchdog struct {
	// last is Clock at the last beat
	last  atomic.Int64
	Limit time.Duration
	Tick  time.Duration
	// Clock is the time since the watchdog was made on Go's monotonic clock (time.Since of a time.Now): a step of the
	// wall clock neither stretches the limit of a stalled loop nor ends a beating one.
	Clock func() time.Duration
	// Snapshot takes the evidence (Taker.Take); Exit ends the process (os.Exit).
	Snapshot func(trigger string) bool
	Exit     func(code int)
}

// New is a watchdog of the limits of L7.
func New(snapshot func(string) bool) *Watchdog {
	made := time.Now()
	w := &Watchdog{Limit: Limit, Tick: Tick, Snapshot: snapshot, Exit: os.Exit}
	w.Clock = func() time.Duration { return time.Since(made) }
	w.Beat()
	return w
}

// Beat records that the main loop is alive.
func (w *Watchdog) Beat() { w.last.Store(int64(w.Clock())) }

// Stalled is how long the beat stopped, on the monotonic clock.
func (w *Watchdog) Stalled() time.Duration { return w.Clock() - time.Duration(w.last.Load()) }

// Run watches until ctx ends; it ends the process when the beat stopped for Limit.
func (w *Watchdog) Run(ctx context.Context) {
	ticker := time.NewTicker(w.Tick)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
		if w.Stalled() < w.Limit {
			continue
		}
		done := make(chan struct{})
		go func() {
			if w.Snapshot != nil {
				w.Snapshot("watchdog")
			}
			close(done)
		}()
		select {
		case <-done:
		case <-time.After(SnapshotLimit):
		}
		w.Exit(ExitCode)
		return
	}
}
