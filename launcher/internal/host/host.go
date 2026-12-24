// Package host measures the device and the launcher by system calls only, never by starting a program (ADR-2020
// section 3): on macOS sysctl (cores, memory size, load, the process table, the kernel's file and process counts),
// host_statistics (CPU and memory use), statfs (the volume of the Lima home), the allocated blocks of a file (each
// VM's disk) and proc_pid_rusage (the launcher's resident memory). Nothing here resolves an account: user IDs stay
// numbers (L1). The Linux implementation reads /proc; it exists for the tests of the launcher, which run on Linux.
package host

import (
	"errors"
	"os"
	"sync/atomic"
	"syscall"
	"time"
)

// TableReads counts the reads of the whole process table (Processes): ADR-2020 section 3 allows them only for the
// evidence snapshot of a stall or of a limactl deadline (D-2020-17), never for a report.
var TableReads atomic.Uint64

// ErrNoProcess is the answer of StartTime for a process ID the kernel does not know.
var ErrNoProcess = errors.New("host: no such process")

// CPUTicks is one reading of the kernel's cumulative CPU time over all cores; Wrap is the modulus of counters that
// wrap (0: they only grow).
type CPUTicks struct {
	Idle, Total, Wrap uint64
}

// BusyPct is the busy share of all cores between two readings in whole percent, rounded half up; false when the
// counters went backwards or did not move (agent_runner.vm.hostload.busy_pct).
func BusyPct(before, now CPUTicks) (int, bool) {
	idle, total := now.Idle-before.Idle, now.Total-before.Total
	if now.Wrap != 0 {
		idle, total = idle%now.Wrap, total%now.Wrap
	} else if now.Idle < before.Idle || now.Total < before.Total {
		return 0, false
	}
	if total == 0 || idle > total {
		return 0, false
	}
	return Percent(total-idle, total), true
}

// Percent is part of whole in whole percent, rounded half up, 0 to 100.
func Percent(part, whole uint64) int {
	if whole == 0 {
		return 0
	}
	value := (200*part + whole) / (2 * whole)
	if value > 100 {
		return 100
	}
	return int(value)
}

// Proc is one living process of the process table: numbers only and the kernel's short command name (D-2020-17).
type Proc struct {
	PID, PPID int
	UID, EUID uint32
	Start     time.Time
	Command   string
}

// Kernel are the kernel's counts and limits of files and processes (D-2020-17).
type Kernel struct {
	FilesOpen, FilesCeiling, ProcsCeiling, ProcsCeilingPerUID uint64
}

// Volume is the size and the free space of the volume that holds path (statfs).
func Volume(path string) (size, free uint64, err error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return 0, 0, err
	}
	block := uint64(st.Bsize)
	return st.Blocks * block, st.Bavail * block, nil
}

// Allocated is the space the blocks of a file take on the disk (a thin VM disk takes less than its size).
func Allocated(path string) (uint64, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return 0, err
	}
	// a file of a Unix system always carries its stat; the launcher runs on macOS and tests on Linux
	return uint64(info.Sys().(*syscall.Stat_t).Blocks) * 512, nil
}

// OpenFiles is the number of the launcher's open file descriptors (the entries of /dev/fd, less the one that lists
// them).
func OpenFiles() (int, error) { return openFilesIn("/dev/fd") }

func openFilesIn(dir string) (int, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return 0, err
	}
	return max(len(entries)-1, 0), nil
}

// printable is the kernel's command name as printable ASCII of 1 to 16 characters (contracts/launcher/objects.json,
// evidence_process command).
func Printable(name string) string {
	out := make([]byte, 0, 16)
	for i := 0; i < len(name) && len(out) < 16; i++ {
		c := name[i]
		if c < 0x20 || c > 0x7e {
			c = '?'
		}
		out = append(out, c)
	}
	if len(out) == 0 {
		return "?"
	}
	return string(out)
}
