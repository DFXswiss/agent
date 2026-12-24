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

// The bounds of the report's figures the meter keeps to, one constant each (contracts/launcher/objects.json and the
// hub's agent_hub.launcher.models; tests/platform/launcher/test_order_vectors.py ties each to both): a count of the
// health (`$defs/count`, the one constant watchdog.MaxCount that bounds the counts of a snapshot as well), the load and
// the cores of the capacity. A larger reading is reported at its bound.
const (
	maxCount     = watchdog.MaxCount
	maxLoadMilli = 10_000_000
	maxCores     = 1024
)

// The readings of the host the meter takes (package host); the tests replace them to reach a reading that failed or
// lies beyond its bound. readProcesses counts the launcher account's processes by KERN_PROC_RUID (host.ProcessesOf),
// never the whole table, which is the snapshot's alone.
var (
	readCPU        = host.CPU
	readMemory     = host.MemoryBytes
	readMemoryUsed = host.MemoryUsedBytes
	readLoad       = host.LoadMilli
	readVolume     = host.Volume
	readResident   = host.OwnResident
	readOpenFiles  = host.OpenFiles
	readProcesses  = func(m *Meter) (int, error) { return host.ProcessesOf(m.UID) }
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
	if ticks, err := readCPU(); err == nil {
		meter.previous, meter.have = ticks, true
	}
	return meter
}

func (m *Meter) cpu() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	ticks, err := readCPU()
	// an unreadable or unmoved reading keeps the last busy share
	if busy, ok := host.BusyPct(m.previous, ticks); err == nil && m.have && ok {
		m.lastCPU = busy
	}
	if err == nil {
		m.previous, m.have = ticks, true
	}
	return m.lastCPU
}

// Measure is the report's capacity (without the VM disks, which report.Build adds) and health. A figure that cannot be
// read is 0; the report stays within the contract.
func (m *Meter) Measure() (report.Capacity, report.Health) {
	var capacity report.Capacity
	cores, _ := host.Cores()
	capacity.CPUCores = min(max(cores, 1), maxCores)
	memory, _ := readMemory()
	capacity.MemoryMiB = report.MiB(memory)
	capacity.CPUUsePct = m.cpu()
	if used, err := readMemoryUsed(); err == nil && memory > 0 {
		capacity.MemoryUsePct = host.Percent(used, memory)
	}
	if load, err := readLoad(); err == nil && load >= 0 {
		capacity.LoadMilli = min(load, maxLoadMilli)
	}
	if size, free, err := readVolume(m.LimaHome); err == nil {
		capacity.DiskSizeMiB, capacity.DiskFreeMiB = report.MiB(size), report.MiB(free)
	}
	var health report.Health
	if resident, err := readResident(); err == nil {
		health.RSSMiB = report.MiB(resident)
	}
	health.Threads = min(limits.Measure().Threads, maxCount)
	if open, err := readOpenFiles(); err == nil {
		health.OpenFiles = min(open, maxCount)
	}
	// the launcher account's processes by KERN_PROC_RUID, never the whole table (that is the snapshot's alone)
	if count, err := readProcesses(m); err == nil {
		health.Processes = min(count, maxCount)
	}
	if m.Budget != nil {
		running, minute, refusals := m.Budget.Counts()
		health.SpawnsRunning, health.SpawnsLastMinute, health.SpawnRefusals = running, minute, min(refusals, maxCount)
	}
	if m.Lima != nil {
		health.Deadlines = min(m.Lima.Deadlines(), maxCount)
	}
	if m.Evidence != nil {
		health.WatchdogSnapshots = min(m.Evidence.Taken(), maxCount)
	}
	return capacity, health
}
