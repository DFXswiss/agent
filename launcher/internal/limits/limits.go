package limits

// L3 (ADR-2020 section 6): a fixed memory limit of the runtime with an exit above it and a fixed cap of threads with
// an exit above it. An exit is a restart by launchd (L7); the hub sees the missing report.

import (
	"fmt"
	"runtime"
	"runtime/debug"
	"runtime/metrics"
	"runtime/pprof"
)

const (
	// MemorySoft is the runtime's memory limit: above it the garbage collector works harder.
	MemorySoft = 48 << 20
	// MemoryExit is the bound of the memory the runtime holds from the system; above it the launcher exits.
	MemoryExit = 96 << 20
	// Threads is the cap of threads with a clean exit above it.
	Threads = 48
	// ThreadsHard is the runtime's own cap (debug.SetMaxThreads): beyond it the runtime ends the process at once.
	ThreadsHard = 64
	// Procs is GOMAXPROCS: the launcher's work is waiting, two threads run Go code at most.
	Procs = 2
)

// Start sets the runtime's bounds; it returns the values that held before (tests).
func Start() (memory int64, threads int, procs int) {
	return debug.SetMemoryLimit(MemorySoft), debug.SetMaxThreads(ThreadsHard), runtime.GOMAXPROCS(Procs)
}

// Use is the launcher's own use of memory and threads.
type Use struct {
	// Memory is the memory the Go runtime holds from the system (runtime/metrics /memory/classes/total:bytes).
	Memory uint64
	// Threads is the number of OS threads the runtime created; the runtime keeps every thread it created.
	Threads int
}

var memoryTotal = []metrics.Sample{{Name: "/memory/classes/total:bytes"}}

// Measure reads Use.
func Measure() Use {
	samples := make([]metrics.Sample, len(memoryTotal))
	copy(samples, memoryTotal)
	metrics.Read(samples)
	use := Use{Threads: pprof.Lookup("threadcreate").Count()}
	if samples[0].Value.Kind() == metrics.KindUint64 {
		use.Memory = samples[0].Value.Uint64()
	}
	return use
}

// Check is an error when a use lies above its bound; the main loop then exits (ExitLimits of package agent).
func Check(use Use, memoryExit uint64, threads int) error {
	if use.Memory > memoryExit {
		return fmt.Errorf("limits: memory %d bytes above %d", use.Memory, memoryExit)
	}
	if use.Threads > threads {
		return fmt.Errorf("limits: %d threads above %d", use.Threads, threads)
	}
	return nil
}
