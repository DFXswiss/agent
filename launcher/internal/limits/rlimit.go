// Package limits holds the launcher's own bounds (ADR-2020 L2, L3, D-2020-12).
//
// The launcher lowers its own RLIMIT_NPROC, RLIMIT_NOFILE and RLIMIT_CORE (0) with setrlimit at its start, soft and
// hard alike, right after the drop of L1 and never through launchd: a launchd limit key in a system daemon's plist
// also sets kern.maxfiles, kern.maxfilesperproc, kern.maxproc and kern.maxprocperuid for the whole machine
// (launchd.plist(5)), so no plist of the platform names one. The limits bound only the launcher and the processes it
// starts; once the hard limit is lowered, the kernel refuses every further process of its account beyond it, even after
// a defect of the launcher.
package limits

import (
	"fmt"
	"syscall"

	"github.com/DFXswiss/agent/launcher/internal/spawn"
)

const (
	// HostAgentProcesses is what one running VM keeps of the launcher account's processes: Lima's host agent
	// (`limactl hostagent`), its SSH control master and one SSH call of a requirement check.
	HostAgentProcesses = 3
	// ProcessMargin is the fixed margin above the host agents and the short calls: the launcher itself and the
	// children a short limactl call starts for a moment.
	ProcessMargin = 16
	// Files is RLIMIT_NOFILE. It holds per process and is inherited, and Lima's Go programs raise their soft limit to
	// the inherited hard one, so it is sized for one Lima host agent (its disks, sockets, forwards and logs) as well as
	// for the launcher, which needs fewer than a hundred.
	Files = 4096
)

// Figures are the three limits the launcher sets.
type Figures struct {
	Processes uint64
	Files     uint64
	Core      uint64
}

// For is the figure of a device whose class table runs at most maxVMs VMs: RLIMIT_NPROC counts every process of the
// real user ID, the host agents included, so it is the host agents of every VM plus the concurrent short calls of L2
// plus the margin (D-2020-12).
func For(maxVMs int) Figures {
	return Figures{
		Processes: uint64(maxVMs*HostAgentProcesses + spawn.MaxConcurrent + ProcessMargin),
		Files:     Files,
		Core:      0,
	}
}

// resources are the limits in the order Apply sets them.
func (f Figures) resources() []struct {
	name     string
	resource int
	value    uint64
} {
	return []struct {
		name     string
		resource int
		value    uint64
	}{
		{"RLIMIT_NPROC", rlimitNproc, f.Processes},
		{"RLIMIT_NOFILE", syscall.RLIMIT_NOFILE, f.Files},
		{"RLIMIT_CORE", syscall.RLIMIT_CORE, f.Core},
	}
}

// setrlimit is the system call of Apply; the tests replace it to refuse a limit.
var setrlimit = syscall.Setrlimit

// Apply lowers the three limits, soft and hard alike.
func Apply(f Figures) error {
	for _, limit := range f.resources() {
		value := syscall.Rlimit{Cur: limit.value, Max: limit.value}
		if err := setrlimit(limit.resource, &value); err != nil {
			return fmt.Errorf("limits: setrlimit %s %d: %w", limit.name, limit.value, err)
		}
	}
	return nil
}

// Read is the soft and hard value of the three limits now (the tests read what Apply set); getrlimit of these three
// resources cannot fail.
func Read() map[string][2]uint64 {
	found := map[string][2]uint64{}
	for _, limit := range (Figures{}).resources() {
		var value syscall.Rlimit
		_ = syscall.Getrlimit(limit.resource, &value)
		found[limit.name] = [2]uint64{value.Cur, value.Max}
	}
	return found
}
