package agent

// The meter's readings of the host that fail, do not move or lie beyond their bounds (ADR-2020 section 3): a figure
// that cannot be read is 0, a busy share that cannot be measured keeps the last one, and a larger reading is reported
// at its bound, so the report stays within its contract.

import (
	"errors"
	"testing"

	"github.com/DFXswiss/agent/launcher/internal/host"
)

// errReading is the failure of a replaced reading of the host.
var errReading = errors.New("host: the reading failed")

// Every figure of a reading that failed is 0, the busy share without a first reading as well; a memory use without the
// size of the memory and a negative load are no figure either.
func TestTheMeterReportsAReadingThatFailedAs0(t *testing.T) {
	replace(t, &readCPU, func() (host.CPUTicks, error) { return host.CPUTicks{}, errReading })
	replace(t, &readMemory, func() (uint64, error) { return 0, errReading })
	replace(t, &readMemoryUsed, func() (uint64, error) { return 0, errReading })
	replace(t, &readLoad, func() (int64, error) { return 0, errReading })
	replace(t, &readVolume, func(string) (uint64, uint64, error) { return 0, 0, errReading })
	replace(t, &readResident, func() (uint64, error) { return 0, errReading })
	replace(t, &readOpenFiles, func() (int, error) { return 0, errReading })
	replace(t, &readProcesses, func(*Meter) (int, error) { return 0, errReading })
	meter := NewMeter(t.TempDir(), 0, nil, nil, nil)
	capacity, health := meter.Measure()
	if meter.have || capacity.CPUCores < 1 || capacity.CPUUsePct != 0 || capacity.MemoryMiB != 0 ||
		capacity.MemoryUsePct != 0 || capacity.LoadMilli != 0 || capacity.DiskSizeMiB != 0 ||
		capacity.DiskFreeMiB != 0 || health.RSSMiB != 0 || health.OpenFiles != 0 || health.Processes != 0 {
		t.Fatalf("the failed readings gave %+v %+v", capacity, health)
	}
	replace(t, &readMemoryUsed, func() (uint64, error) { return 1 << 30, nil })
	replace(t, &readLoad, func() (int64, error) { return -1, nil })
	if capacity, _ := meter.Measure(); capacity.MemoryUsePct != 0 || capacity.LoadMilli != 0 {
		t.Fatalf("a memory use without the size of the memory or a negative load was reported: %+v", capacity)
	}
}

// A reading beyond its bound is reported at the bound: the load, the open files and the processes.
func TestTheMeterReportsALargeReadingAtItsBound(t *testing.T) {
	replace(t, &readLoad, func() (int64, error) { return maxLoadMilli + 1, nil })
	replace(t, &readOpenFiles, func() (int, error) { return maxCount + 1, nil })
	replace(t, &readProcesses, func(*Meter) (int, error) { return maxCount + 1, nil })
	capacity, health := NewMeter(t.TempDir(), 0, nil, nil, nil).Measure()
	if capacity.LoadMilli != maxLoadMilli || health.OpenFiles != maxCount || health.Processes != maxCount {
		t.Fatalf("the large readings gave %+v %+v", capacity, health)
	}
}

// The busy share is measured between two readings: none before the first, and a reading that failed or did not move
// keeps the last share.
func TestTheBusyShareKeepsTheLastOneWithoutAMeasurement(t *testing.T) {
	readings := []struct {
		ticks host.CPUTicks
		err   error
	}{
		// NewMeter: no first reading
		{err: errReading},
		// the first reading: no share yet
		{ticks: host.CPUTicks{Idle: 50, Total: 100}},
		{err: errReading},
		// 25 of 100 ticks idle: 75 %
		{ticks: host.CPUTicks{Idle: 75, Total: 200}},
		// the counters did not move
		{ticks: host.CPUTicks{Idle: 75, Total: 200}},
		{err: errReading},
	}
	next := 0
	replace(t, &readCPU, func() (host.CPUTicks, error) {
		reading := readings[next]
		next++
		return reading.ticks, reading.err
	})
	meter := NewMeter(t.TempDir(), 0, nil, nil, nil)
	for index, want := range []int{0, 0, 75, 75, 75} {
		if got := meter.cpu(); got != want {
			t.Fatalf("reading %d gave a busy share of %d, not %d", index+2, got, want)
		}
	}
}
