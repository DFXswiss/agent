package limits

// L2, L3 and D-2020-12 (ADR-2020 section 6): the limits set at start and their figures.

import (
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"slices"
	"strings"
	"syscall"
	"testing"
)

func TestTheProcessFigureIsTheHostAgentsOfEveryVMPlusTheShortCallsAndAMargin(t *testing.T) {
	for _, c := range []struct {
		vms  int
		want uint64
	}{{1, 3 + 4 + 16}, {16, 16*3 + 4 + 16}, {64, 64*3 + 4 + 16}} {
		got := For(c.vms)
		if got.Processes != c.want || got.Files != 4096 || got.Core != 0 {
			t.Fatalf("For(%d) = %+v", c.vms, got)
		}
	}
}

const rlimitChild = "LAUNCHER_RLIMIT_CHILD"

type applied struct {
	Err     string               `json:"err"`
	Limits  map[string][2]uint64 `json:"limits"`
	Raised  bool                 `json:"raised"`
	Figures Figures              `json:"figures"`
}

// testVMs is the class table of the child: on Linux, where the tests run, RLIMIT_NPROC also counts the threads of
// every process of the account, so the figure of a small table could stop the test runner's own account; the figure
// of this one is far above it and still For's.
const testVMs = 2000

// The figures of For(maxVMs) are what the kernel holds after Apply, soft and hard alike, in a child process (the test
// process keeps its own); a process that is not root cannot raise a lowered hard limit again.
func TestApplySetsTheFiguresOfTheClassTableSoftAndHardAlike(t *testing.T) {
	if os.Getenv(rlimitChild) != "" {
		rlimitMain()
		return
	}
	command := exec.Command(os.Args[0], "-test.run=^TestApplySetsTheFiguresOfTheClassTableSoftAndHardAlike$")
	command.Env = append(os.Environ(), rlimitChild+"=1")
	out, err := command.Output()
	if err != nil {
		t.Fatalf("child: %v\n%s", err, out)
	}
	var got applied
	if err := json.Unmarshal([]byte(strings.SplitN(string(out), "\n", 2)[0]), &got); err != nil {
		t.Fatalf("child answered %q", out)
	}
	if got.Err != "" {
		t.Fatal(got.Err)
	}
	figures := For(testVMs)
	want := map[string]uint64{"RLIMIT_NPROC": figures.Processes, "RLIMIT_NOFILE": figures.Files, "RLIMIT_CORE": 0}
	for name, value := range want {
		if got.Limits[name] != [2]uint64{value, value} {
			t.Fatalf("%s is %v, not soft and hard %d", name, got.Limits[name], value)
		}
	}
	if got.Raised && os.Getuid() != 0 {
		t.Fatal("a lowered hard limit was raised again without root")
	}
}

func rlimitMain() {
	report := applied{Figures: For(testVMs)}
	if err := Apply(report.Figures); err != nil {
		report.Err = err.Error()
	}
	report.Limits = Read()
	raise := syscall.Rlimit{Cur: 2 * Files, Max: 2 * Files}
	report.Raised = syscall.Setrlimit(syscall.RLIMIT_NOFILE, &raise) == nil
	line, _ := json.Marshal(report)
	os.Stdout.Write(append(line, '\n'))
	os.Exit(0)
}

func TestAnApplyTheKernelRefusesNamesTheLimit(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("root may raise every limit")
	}
	var nproc, nofile syscall.Rlimit
	if syscall.Getrlimit(rlimitNproc, &nproc) != nil || syscall.Getrlimit(syscall.RLIMIT_NOFILE, &nofile) != nil {
		t.Fatal("the limits cannot be read")
	}
	if nofile.Max == ^uint64(0) {
		// RLIM_INFINITY: a figure above it does not exist (one more would wrap to 0 and take this process's files)
		t.Skip("the hard limit of files is unlimited here")
	}
	// the process figure at its hard limit changes nothing that matters; a file figure above the hard limit is refused
	// and named, before the core limit is touched
	err := Apply(Figures{Processes: nproc.Max, Files: nofile.Max + 1, Core: 0})
	if err == nil || !strings.Contains(err.Error(), "RLIMIT_NOFILE") {
		t.Fatalf("%v", err)
	}
	var after syscall.Rlimit
	if syscall.Getrlimit(syscall.RLIMIT_NOFILE, &after) != nil || after.Max != nofile.Max {
		t.Fatal("a refused limit changed")
	}
}

// Apply stops at the first limit the kernel refuses and names it, and sets the three limits in their order, soft and
// hard alike - on a replaced system call, so the refusal of every limit runs on every machine and account.
func TestApplyStopsAtTheFirstRefusedLimitAndNamesIt(t *testing.T) {
	old := setrlimit
	t.Cleanup(func() { setrlimit = old })
	figures := Figures{Processes: 100, Files: 200, Core: 0}
	for refused, name := range []string{"RLIMIT_NPROC", "RLIMIT_NOFILE", "RLIMIT_CORE"} {
		asked := 0
		setrlimit = func(int, *syscall.Rlimit) error {
			asked++
			if asked == refused+1 {
				return syscall.EPERM
			}
			return nil
		}
		err := Apply(figures)
		if !errors.Is(err, syscall.EPERM) || !strings.Contains(err.Error(), name) || asked != refused+1 {
			t.Fatalf("refusing %s: %v after %d calls", name, err, asked)
		}
	}
	type call struct {
		resource int
		value    syscall.Rlimit
	}
	var calls []call
	setrlimit = func(resource int, value *syscall.Rlimit) error {
		calls = append(calls, call{resource, *value})
		return nil
	}
	want := []call{
		{rlimitNproc, syscall.Rlimit{Cur: 100, Max: 100}},
		{syscall.RLIMIT_NOFILE, syscall.Rlimit{Cur: 200, Max: 200}},
		{syscall.RLIMIT_CORE, syscall.Rlimit{}},
	}
	if err := Apply(figures); err != nil || !slices.Equal(calls, want) {
		t.Fatalf("%v %+v", err, calls)
	}
}
