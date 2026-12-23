package agent

// The pace of the loop (ADR-2020 section 3 point 4, L2, L7): the report every period and after every order that
// ended, never a round right after a round because the hub has work or results wait, never sooner than RoundFloor -
// and a beat every second meanwhile.

import (
	"context"
	"fmt"
	"math"
	"sync/atomic"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

func TestTheLoopNeverSpinsAndStillBeats(t *testing.T) {
	cases := []struct {
		name  string
		setup func(w *world)
		most  int
	}{
		// the first round only: the next one is due after the period of 15 s
		{"an idle hub", func(*world) {}, 1},
		// the hub hands out an order it holds a result of again and again (its open_orders stays 1): the first round
		// begins it, it ends at once (not_found) and asks for one more round; the repeats ask for none
		{"an order the hub hands out again and again", func(w *world) {
			w.order(t, "stop", map[string]any{"vm_id": "vm-000000ff"})
		}, 2},
		// more results than one round posts: they wait for the period, apart from the one round the ended orders ask for
		{"a full outbox", func(w *world) {
			for i := 0; i < 3*MaxResultsPerRound; i++ {
				w.agent.record(fmt.Sprintf("0193002d-0000-7000-8000-%012d", 950+i), done())
			}
		}, 2},
	}
	for _, c := range cases {
		w := newWorld(t)
		c.setup(w)
		var exited atomic.Int32
		dog := watchdog.New(nil)
		dog.Limit, dog.Tick = 1500*time.Millisecond, 50*time.Millisecond
		dog.Exit = func(code int) { exited.Store(int32(code)) }
		w.agent.Watchdog = dog
		ctx, cancel := context.WithTimeout(context.Background(), 3500*time.Millisecond)
		err := w.agent.Run(ctx)
		cancel()
		w.hub.mu.Lock()
		reports := len(w.hub.reports)
		w.hub.mu.Unlock()
		if err != nil || reports < 1 || reports > c.most {
			t.Errorf("%s: %d rounds in 3.5 s (%v)", c.name, reports, err)
		}
		if exited.Load() != 0 {
			t.Errorf("%s: the loop stopped beating", c.name)
		}
	}
}

// The hub names the report period in the answer of its orders route (report_s): the launcher starts with Period (E-71,
// the contract's 15), applies every period the hub names and keeps the one it has when an answer names none it can
// apply - no range of its own decides.
func TestThePeriodIsTheOneTheHubNames(t *testing.T) {
	w := newWorld(t)
	if got := w.agent.currentPeriod(); got != Period || Period != 15*time.Second {
		t.Fatalf("the first period is %v", got)
	}
	w.order(t, "stop", map[string]any{"vm_id": "vm-000000ff"})
	for _, step := range []struct {
		reportS any
		omit    bool
		want    time.Duration
	}{
		{reportS: 7, want: 7 * time.Second},
		{reportS: 600, want: 600 * time.Second},
		{omit: true, want: 600 * time.Second},
		{reportS: 0, want: 600 * time.Second},
		{reportS: -3, want: 600 * time.Second},
		{reportS: 15, want: 15 * time.Second},
	} {
		w.hub.mu.Lock()
		w.hub.reportS, w.hub.omitReportS = step.reportS, step.omit
		w.hub.mu.Unlock()
		w.agent.Round(context.Background())
		if got := w.agent.currentPeriod(); got != step.want {
			t.Fatalf("report_s %v (left out: %v): the period is %v, not %v", step.reportS, step.omit, got, step.want)
		}
	}
	if _, ok := reportPeriod(int64(math.MaxInt64 / time.Second)); !ok {
		t.Fatal("the longest period a duration holds was refused")
	}
	if _, ok := reportPeriod(int64(math.MaxInt64/time.Second) + 1); ok {
		t.Fatal("a period no duration holds was applied")
	}
	w.idle(t)
}

// Whatever asks for rounds, two of them start at least RoundFloor apart.
func TestTwoRoundsStartAtLeastTheFloorApart(t *testing.T) {
	w := newWorld(t)
	if !w.agent.due(time.Now()) {
		t.Fatal("the first round is due at once")
	}
	if !w.agent.startRound(context.Background()) {
		t.Fatal("the first round did not start")
	}
	for i := 0; i < 50 && w.agent.inRoundNow(); i++ {
		time.Sleep(20 * time.Millisecond)
	}
	if w.agent.due(time.Now()) {
		t.Fatal("a round was due right after the previous one")
	}
	w.agent.mu.Lock()
	w.agent.roundStarted = time.Now().Add(-RoundFloor)
	w.agent.mu.Unlock()
	if !w.agent.due(time.Now()) || w.agent.due(time.Now().Add(time.Minute)) {
		t.Fatal("the floor holds beyond its time, or a round is due before its time")
	}
}

func (a *Agent) inRoundNow() bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.inRound
}
