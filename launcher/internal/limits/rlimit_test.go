package limits

// L2, L3 and D-2020-12 (ADR-2020 section 6): the limits set at start and their figures.

import (
	"encoding/json"
	"os"
	"os/exec"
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

// The limits are lowered soft and hard alike in a child process, so the test process keeps its own; a process that
// is not root cannot raise a lowered hard limit again.
func TestApplyLowersSoftAndHardAlikeAndTheyCannotBeRaisedAgain(t *testing.T) {
	if os.Getenv(rlimitChild) != "" {
		rlimitMain()
		return
	}
	command := exec.Command(os.Args[0], "-test.run=^TestApplyLowersSoftAndHardAlikeAndTheyCannotBeRaisedAgain$")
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
	want := map[string]uint64{"RLIMIT_NPROC": got.Figures.Processes, "RLIMIT_NOFILE": got.Figures.Files, "RLIMIT_CORE": 0}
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
	report := applied{}
	var nproc syscall.Rlimit
	_ = syscall.Getrlimit(rlimitNproc, &nproc)
	// the process figure of the child stays at its current soft limit: on Linux, where the tests run, the limit also
	// counts the threads of every process of the account, so a lower one could stop the test runner itself
	processes := nproc.Cur
	if processes > 1<<20 {
		processes = 1 << 20
	}
	report.Figures = Figures{Processes: processes, Files: 1024, Core: 0}
	if err := Apply(report.Figures); err != nil {
		report.Err = err.Error()
	}
	report.Limits, _ = Read()
	raise := syscall.Rlimit{Cur: 2048, Max: 2048}
	report.Raised = syscall.Setrlimit(syscall.RLIMIT_NOFILE, &raise) == nil
	line, _ := json.Marshal(report)
	os.Stdout.Write(append(line, '\n'))
	os.Exit(0)
}
