package agent

// The capacity and health of the report, measured by system calls only (ADR-2020 section 3, package host).

import (
	"sync"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/limits"
	"github.com/DFXswiss/agent/launcher/internal/report"
	"github.com/DFXswiss/agent/launcher/internal/spawn"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

// Meter measures; it keeps the previous CPU reading for the busy share since the last report.
type Meter struct {
	LimaHome string
	UID      uint32
	Budget   *spawn.Budget
	Lima     *lima.Runner
	Evidence *watchdog.Taker

	mu       sync.Mutex
	previous host.CPUTicks
	have     bool
	lastCPU  int
}

// NewMeter takes the first CPU reading, so the first report already has a busy share.
func NewMeter(limaHome string, uid uint32, budget *spawn.Budget, runner *lima.Runner, taker *watchdog.Taker) *Meter {
	meter := &Meter{LimaHome: limaHome, UID: uid, Budget: budget, Lima: runner, Evidence: taker}
	if ticks, err := host.CPU(); err == nil {
		meter.previous, meter.have = ticks, true
	}
	return meter
}

func (m *Meter) cpu() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	ticks, err := host.CPU()
	if err != nil {
		return m.lastCPU
	}
	if m.have {
		if busy, ok := host.BusyPct(m.previous, ticks); ok {
			m.lastCPU = busy
		}
	}
	m.previous, m.have = ticks, true
	return m.lastCPU
}

// Measure is the report's capacity (without the VM disks, which report.Build adds) and health. A figure that cannot be
// read is 0; the report stays within the contract.
func (m *Meter) Measure() (report.Capacity, report.Health) {
	var capacity report.Capacity
	capacity.CPUCores, _ = host.Cores()
	if capacity.CPUCores < 1 {
		capacity.CPUCores = 1
	}
	memory, _ := host.MemoryBytes()
	capacity.MemoryMiB = report.MiB(memory)
	capacity.CPUUsePct = m.cpu()
	if used, err := host.MemoryUsedBytes(); err == nil && memory > 0 {
		capacity.MemoryUsePct = host.Percent(used, memory)
	}
	if load, err := host.LoadMilli(); err == nil && load >= 0 {
		capacity.LoadMilli = min(load, 10_000_000)
	}
	if size, free, err := host.Volume(m.LimaHome); err == nil {
		capacity.DiskSizeMiB, capacity.DiskFreeMiB = report.MiB(size), report.MiB(free)
	}
	var health report.Health
	if resident, err := host.OwnResident(); err == nil {
		health.RSSMiB = report.MiB(resident)
	}
	health.Threads = min(limits.Measure().Threads, 1_000_000)
	health.OpenFiles, _ = host.OpenFiles()
	if table, err := host.Processes(); err == nil {
		health.Processes = host.Count(table, m.UID)
	}
	if m.Budget != nil {
		running, minute, refusals := m.Budget.Counts()
		health.SpawnsRunning, health.SpawnsLastMinute, health.SpawnRefusals = running, minute, refusals
	}
	if m.Lima != nil {
		health.Deadlines = m.Lima.Deadlines()
	}
	if m.Evidence != nil {
		health.WatchdogSnapshots = m.Evidence.Taken()
	}
	return capacity, health
}
