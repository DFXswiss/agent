package lima

// L4 (ADR-2020 section 6): a limactl double that never returns is killed with its children at the deadline, and the
// next order runs.

import (
	"context"
	"encoding/base64"
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/spawn"
)

// double writes a limactl double: with the argument `hang` it starts a child that sleeps, writes both process IDs
// and waits forever; with `fail` it ends with 3; otherwise it prints its arguments.
func double(t *testing.T) (string, string) {
	t.Helper()
	dir := t.TempDir()
	pids := filepath.Join(dir, "pids")
	script := "#!/bin/sh\n" +
		"case \"$2\" in\n" +
		"hang) sleep 300 & echo \"$$ $!\" > " + pids + "; echo started; wait ;;\n" +
		"fail) echo 'FATA[0000] instance \"vm-00000001\" already exists' >&2; exit 3 ;;\n" +
		"linger) sleep 6 & echo lingering; exit 0 ;;\n" +
		"env) env ;;\n" +
		"*) echo \"ok $*\" ;;\n" +
		"esac\n"
	path := filepath.Join(dir, "limactl")
	if err := os.WriteFile(path, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	return path, pids
}

func runner(path string) (*Runner, *atomic.Int32) {
	var deadlines atomic.Int32
	return &Runner{
		Limactl:    path,
		Env:        Environment("/nonexistent/lima", "/nonexistent"),
		Dir:        "/",
		Budget:     spawn.NewBounded(nil, spawn.MaxConcurrent, spawn.PerMinute),
		OnDeadline: func() { deadlines.Add(1) },
	}, &deadlines
}

func gone(pid int) bool {
	for i := 0; i < 100; i++ {
		if syscall.Kill(pid, 0) != nil {
			return true
		}
		time.Sleep(20 * time.Millisecond)
	}
	return false
}

func TestACallThatNeverReturnsIsKilledWithItsChildrenAndTheNextCallRuns(t *testing.T) {
	path, pids := double(t)
	r, deadlines := runner(path)
	start := time.Now()
	text, err := r.Run(context.Background(), 500*time.Millisecond, "--tty=false", "hang")
	if !errors.Is(err, ErrDeadline) {
		t.Fatalf("a hanging call ended with %v", err)
	}
	if elapsed := time.Since(start); elapsed > 500*time.Millisecond+WaitDelay+time.Second {
		t.Fatalf("the deadline took %v", elapsed)
	}
	if text != "started" || r.Deadlines() != 1 || deadlines.Load() != 1 {
		t.Fatalf("tail %q, deadlines %d %d", text, r.Deadlines(), deadlines.Load())
	}
	raw, _ := os.ReadFile(pids)
	for _, field := range strings.Fields(string(raw)) {
		pid, _ := strconv.Atoi(field)
		if !gone(pid) {
			t.Fatalf("process %d of the call's group lives on", pid)
		}
	}
	text, err = r.Run(context.Background(), 5*time.Second, "--tty=false", "list")
	if err != nil || text != "ok --tty=false list" {
		t.Fatalf("the next call: %q %v", text, err)
	}
	if running, _, _ := r.Budget.Counts(); running != 0 {
		t.Fatalf("%d places of the budget stay taken", running)
	}
}

// The end of the order's whole deadline (its context) kills the call like its own deadline.
func TestTheEndOfTheOrdersDeadlineKillsTheCall(t *testing.T) {
	path, pids := double(t)
	r, deadlines := runner(path)
	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		// no t.Fatal off the test's goroutine: it cancels once the child is there, or after ten seconds
		for i := 0; i < 500; i++ {
			raw, _ := os.ReadFile(pids)
			if len(strings.Fields(string(raw))) == 2 {
				break
			}
			time.Sleep(20 * time.Millisecond)
		}
		cancel()
	}()
	if _, err := r.Run(ctx, time.Hour, "--tty=false", "hang"); !errors.Is(err, ErrDeadline) || deadlines.Load() != 1 {
		t.Fatalf("the end of the order gave %v", err)
	}
}

func TestACallThatCannotStartFails(t *testing.T) {
	r, _ := runner(filepath.Join(t.TempDir(), "no-limactl"))
	_, err := r.Run(context.Background(), time.Second, "--tty=false", "list")
	var failed *Failed
	if !errors.As(err, &failed) || failed.Exit != -1 || failed.Tail == "" {
		t.Fatalf("%v", err)
	}
}

// limactl ended with 0 and left a child that holds its output: the call ends after WaitDelay as a success.
func TestAChildThatHoldsTheOutputDoesNotHoldTheCall(t *testing.T) {
	path, _ := double(t)
	r, _ := runner(path)
	start := time.Now()
	text, err := r.Run(context.Background(), time.Minute, "--tty=false", "linger")
	if err != nil || text != "lingering" {
		t.Fatalf("%q %v", text, err)
	}
	if elapsed := time.Since(start); elapsed > WaitDelay+3*time.Second {
		t.Fatalf("the call took %v", elapsed)
	}
}

func TestAnErrorOfTheWaitThatIsNoExitIsAFailure(t *testing.T) {
	output := &tail{}
	output.Write([]byte("partial output"))
	_, err := (&Runner{}).ended(errors.New("copying the output failed"), output)
	var failed *Failed
	if !errors.As(err, &failed) || failed.Exit != -1 || failed.Tail != "partial output copying the output failed" {
		t.Fatalf("%v", err)
	}
}

func TestAFailedCallGivesItsExitAndTail(t *testing.T) {
	path, _ := double(t)
	r, _ := runner(path)
	text, err := r.Run(context.Background(), 5*time.Second, "--tty=false", "fail")
	var failed *Failed
	if !errors.As(err, &failed) || failed.Exit != 3 || !strings.Contains(failed.Tail, "already exists") {
		t.Fatalf("%v %q", err, text)
	}
	if tail := TailOf(err, text); tail == nil || *tail != failed.Tail {
		t.Fatal("the tail of the result")
	}
}

func TestTheCallGetsOnlyTheFixedEnvironment(t *testing.T) {
	path, _ := double(t)
	r, _ := runner(path)
	t.Setenv("LAUNCHER_SECRET_OF_THE_TEST", "x")
	text, err := r.Run(context.Background(), 5*time.Second, "--tty=false", "env")
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"LIMA_HOME=/nonexistent/lima", "HOME=/nonexistent", "PATH=/usr/bin:/bin:/usr/sbin:/sbin"} {
		if !strings.Contains(text, want) {
			t.Fatalf("missing %s in %q", want, text)
		}
	}
	if strings.Contains(text, "LAUNCHER_SECRET_OF_THE_TEST") {
		t.Fatal("the launcher's environment reached limactl")
	}
}

func TestTheBudgetRefusesACallBeyondItsBound(t *testing.T) {
	path, _ := double(t)
	r, _ := runner(path)
	r.Budget = spawn.NewBounded(nil, 1, 60)
	release, _ := r.Budget.Acquire()
	defer release()
	if _, err := r.Run(context.Background(), time.Second, "list"); !errors.Is(err, ErrBudget) {
		t.Fatalf("a call beyond the budget ran: %v", err)
	}
}

func TestTheTailIsBounded(t *testing.T) {
	var output tail
	for i := 0; i < 10000; i++ {
		output.Write([]byte("0123456789"))
	}
	if got := output.String(); len(got) != TailMax {
		t.Fatalf("tail of %d characters", len(got))
	}
	if TailOf(nil, "") != nil {
		t.Fatal("an empty tail must be null")
	}
}

func TestTheTemplateCarriesExactlyTheOrder(t *testing.T) {
	// boot data of any bytes, not text: they pass in the order's b64u unchanged and decode to the same bytes
	boot := []byte{0x00, 0xff, 0xfe, '\n', '"', '\\', 0x80, 0x01, 'x'}
	encoded := base64.RawURLEncoding.EncodeToString(boot)
	yaml, err := Template(Spec{VMID: "vm-0000abcd", ImagePath: "/x/images/" + strings.Repeat("a", 64),
		ImageSHA256: strings.Repeat("a", 64), CPUs: 2, MemoryMiB: 4096, DiskGiB: 40, Network: "vznat",
		BootB64u: encoded})
	if err != nil {
		t.Fatal(err)
	}
	text := string(yaml)
	line := text[strings.Index(text, "  content: \"")+len("  content: \""):]
	carried := line[:strings.IndexByte(line, '"')]
	if decoded, err := base64.RawURLEncoding.DecodeString(carried); err != nil || string(decoded) != string(boot) {
		t.Fatalf("the boot data changed on their way: %q", carried)
	}
	for _, want := range []string{"plain: true\n", "cpus: 2\n", "memory: \"4096MiB\"\n", "disk: \"40GiB\"\n",
		"mounts: []\n", "- vzNAT: true\n", "digest: \"sha256:" + strings.Repeat("a", 64) + "\"",
		"path: \"" + BootPath + "\"", "loadDotSSHPubKeys: false"} {
		if !strings.Contains(text, want) {
			t.Fatalf("missing %q in\n%s", want, text)
		}
	}
	if size, ok := DiskGiB(yaml); !ok || size != 40 {
		t.Fatalf("disk read back %d", size)
	}
	if _, err := Template(Spec{Network: "bridged"}); err == nil {
		t.Fatal("an unknown network was written")
	}
	bad := Spec{VMID: "vm-0000abcd", ImagePath: "/x", ImageSHA256: strings.Repeat("a", 64), CPUs: 1, MemoryMiB: 1024,
		DiskGiB: 1, Network: "user", BootB64u: "not b64u\"\n- mode: system"}
	if _, err := Template(bad); err == nil {
		t.Fatal("boot text outside b64u reached the template")
	}
}
