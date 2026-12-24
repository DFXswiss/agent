package host

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// vectorTicks is one reading of the vectors; wrap null is counters that only grow.
type vectorTicks struct {
	Idle  uint64  `json:"idle"`
	Total uint64  `json:"total"`
	Wrap  *uint64 `json:"wrap"`
}

func (t vectorTicks) reading() CPUTicks {
	reading := CPUTicks{Idle: t.Idle, Total: t.Total}
	if t.Wrap != nil {
		reading.Wrap = *t.Wrap
	}
	return reading
}

// testdata/load.json holds what the runner's own agent_runner.vm.hostload.busy_pct and percent give, written by
// tests/platform/launcher/test_order_vectors.py, which compares the file with those functions: BusyPct and Percent
// give the same for each of them - counters that grow, wrap at 2^32, stand still or go back, and the rounding half up
// with its bound of 100.
func TestBusyPctAndPercentAreTheRunners(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "load.json"))
	if err != nil {
		t.Fatal(err)
	}
	var vectors struct {
		Busy []struct {
			Before  vectorTicks `json:"before"`
			Now     vectorTicks `json:"now"`
			BusyPct *int        `json:"busy_pct"`
		} `json:"busy"`
		Percent []struct {
			Part    uint64 `json:"part"`
			Whole   uint64 `json:"whole"`
			Percent int    `json:"percent"`
		} `json:"percent"`
	}
	if err := json.Unmarshal(raw, &vectors); err != nil {
		t.Fatal(err)
	}
	if len(vectors.Busy) == 0 || len(vectors.Percent) == 0 {
		t.Fatal("no vectors")
	}
	for _, vector := range vectors.Busy {
		got, ok := BusyPct(vector.Before.reading(), vector.Now.reading())
		switch {
		case vector.BusyPct == nil && ok:
			t.Errorf("%+v -> %+v: the runner measures nothing, BusyPct gave %d", vector.Before, vector.Now, got)
		case vector.BusyPct != nil && (!ok || got != *vector.BusyPct):
			t.Errorf("%+v -> %+v: %d %v, the runner's %d", vector.Before, vector.Now, got, ok, *vector.BusyPct)
		}
	}
	for _, vector := range vectors.Percent {
		if got := Percent(vector.Part, vector.Whole); got != vector.Percent {
			t.Errorf("%d of %d: %d, the runner's %d", vector.Part, vector.Whole, got, vector.Percent)
		}
	}
}
