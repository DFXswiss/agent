package limits

// L3 (ADR-2020 section 6): a fixed memory limit of the runtime with an exit above it and a fixed cap of threads with
// an exit above it.

import (
	"os"
	"os/exec"
	"runtime"
	"runtime/debug"
	"runtime/metrics"
	"testing"
)

func TestStartSetsTheMemoryLimitTheThreadCapAndTheProcs(t *testing.T) {
	memory, threads, procs := Start()
	t.Cleanup(func() {
		debug.SetMemoryLimit(memory)
		debug.SetMaxThreads(threads)
		runtime.GOMAXPROCS(procs)
	})
	if got := debug.SetMemoryLimit(-1); got != MemorySoft {
		t.Fatalf("memory limit %d", got)
	}
	if got := debug.SetMaxThreads(ThreadsHard); got != ThreadsHard {
		t.Fatalf("thread cap %d", got)
	}
	if got := runtime.GOMAXPROCS(0); got != Procs {
		t.Fatalf("GOMAXPROCS %d", got)
	}
	if MemorySoft >= MemoryExit || Threads >= ThreadsHard {
		t.Fatal("the clean exit must come before the runtime's own bound")
	}
}

func TestCheckRefusesAUseAboveEitherBound(t *testing.T) {
	if err := Check(Use{Memory: MemoryExit, Threads: Threads}, MemoryExit, Threads); err != nil {
		t.Fatalf("a use at the bounds was refused: %v", err)
	}
	if Check(Use{Memory: MemoryExit + 1, Threads: 1}, MemoryExit, Threads) == nil {
		t.Fatal("memory above the bound passed")
	}
	if Check(Use{Memory: 1, Threads: Threads + 1}, MemoryExit, Threads) == nil {
		t.Fatal("threads above the bound passed")
	}
}

func TestMeasureReadsTheRuntime(t *testing.T) {
	use := Measure()
	if use.Memory == 0 || use.Threads < 1 {
		t.Fatalf("measured %+v", use)
	}
}

// A runtime without the metric of the memory leaves the memory at 0: the launcher then exits on threads alone.
func TestMeasureLeavesTheMemoryAtZeroWithoutTheMetric(t *testing.T) {
	old := memoryTotal
	memoryTotal = []metrics.Sample{{Name: "/launcher/test/no-such-metric:bytes"}}
	t.Cleanup(func() { memoryTotal = old })
	if use := Measure(); use.Memory != 0 || use.Threads < 1 {
		t.Fatalf("measured %+v", use)
	}
}

const memoryChild = "LAUNCHER_MEMORY_CHILD"

var held [][]byte

// A process whose memory grows above the bound exits with the code its loop gives (here 3) - the launcher's loop
// checks every beat (package agent).
func TestMemoryAboveTheBoundEndsTheProcess(t *testing.T) {
	if os.Getenv(memoryChild) != "" {
		Start()
		for i := 0; i < 160; i++ {
			held = append(held, make([]byte, 1<<20))
			for j := range held[i] {
				held[i][j] = byte(j)
			}
			if Check(Measure(), MemoryExit, Threads) != nil {
				os.Exit(3)
			}
		}
		os.Exit(0)
	}
	command := exec.Command(os.Args[0], "-test.run=^TestMemoryAboveTheBoundEndsTheProcess$")
	command.Env = append(os.Environ(), memoryChild+"=1")
	err := command.Run()
	exit, ok := err.(*exec.ExitError)
	if !ok || exit.ExitCode() != 3 {
		t.Fatalf("the child did not end above the bound: %v", err)
	}
}
