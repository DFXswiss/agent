package lima

// L4 (ADR-2020 section 6): a limactl double that never returns is killed with its children at the deadline, and the
// next order runs.

import (
	"context"
	"encoding/base64"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
	"unicode/utf8"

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
		"linger) sleep 6 & echo \"$$ $!\" > " + pids + "; echo lingering; exit 0 ;;\n" +
		"leave) sleep 300 > /dev/null 2>&1 & echo \"$$ $!\" > " + pids + "; echo left; exit 0 ;;\n" +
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

// limactl ended with 0 and left a child that holds its output: the call ends after WaitDelay as a success, and the
// child, which is left in the call's group, is ended with it.
func TestAChildThatHoldsTheOutputDoesNotHoldTheCall(t *testing.T) {
	path, pids := double(t)
	r, _ := runner(path)
	start := time.Now()
	text, err := r.Run(context.Background(), time.Minute, "--tty=false", "linger")
	if err != nil || text != "lingering" {
		t.Fatalf("%q %v", text, err)
	}
	if elapsed := time.Since(start); elapsed > WaitDelay+3*time.Second {
		t.Fatalf("the call took %v", elapsed)
	}
	if child := member(t, pids); !gone(child) {
		t.Fatalf("the child %d of the call's group lives on", child)
	}
}

// member is the child the double left in the call's group (the second ID of its file).
func member(t *testing.T, pids string) int {
	t.Helper()
	raw, _ := os.ReadFile(pids)
	fields := strings.Fields(string(raw))
	if len(fields) != 2 {
		t.Fatalf("the double wrote %q", raw)
	}
	child, _ := strconv.Atoi(fields[1])
	return child
}

// A leader that ends while a child of its group lives on (its output let go): the call succeeds, the child is ended,
// and the record goes only once the group is gone. When the child cannot be ended, the leader's exit 0 is no success:
// the call fails ErrLingered as an *Unsettled whose Settled stays open, and its record and its place of the budget stay
// for the next launcher (Reap).
func TestALeaderThatEndsLeavesNoMemberOfItsGroup(t *testing.T) {
	path, pids := double(t)
	r, _ := runner(path)
	r.Records = t.TempDir()
	// the settle that cannot confirm the group's end below waits this bound
	replace(t, &endLimit, 300*time.Millisecond)
	if text, err := r.Run(context.Background(), time.Minute, "--tty=false", "leave"); err != nil || text != "left" {
		t.Fatalf("%q %v", text, err)
	}
	if child := member(t, pids); !gone(child) {
		t.Fatalf("the child %d of the call's group lives on", child)
	}
	if left := records(t, r.Records); len(left) != 0 {
		t.Fatalf("records left: %v", left)
	}
	replace(t, &signal, func(int, syscall.Signal) error { return syscall.EPERM })
	text, err := r.Run(context.Background(), time.Minute, "--tty=false", "leave")
	child := member(t, pids)
	t.Cleanup(func() { _ = syscall.Kill(child, syscall.SIGKILL) })
	var unsettled *Unsettled
	if !errors.Is(err, ErrLingered) || !errors.As(err, &unsettled) || text != "left" {
		t.Fatalf("a leader whose group lives on gave %q %v", text, err)
	}
	if err.Error() != ErrLingered.Error() {
		t.Fatalf("an unsettled call is not named by its own error: %q", err.Error())
	}
	select {
	case <-unsettled.Settled:
		t.Fatal("a group that lives on was taken as settled")
	default:
	}
	if tail := TailOf(err, text); tail == nil || *tail != "left "+ErrLingered.Error() {
		t.Fatalf("the tail of a group that lives on: %v", tail)
	}
	if syscall.Kill(child, 0) != nil {
		t.Fatal("a failed kill ended the child")
	}
	if left := records(t, r.Records); len(left) != 1 {
		t.Fatalf("the record of a group that lives on went: %v", left)
	}
	if running, _, _ := r.Budget.Counts(); running != 1 {
		t.Fatalf("%d places taken while the group lives on", running)
	}
}

// A kill at the deadline that fails leaves the leader running: the call still ends within its deadline and endLimit
// as an *Unsettled deadline failure, the record stays for the next launcher and the call's place of the budget stays
// taken; once the group ends and the kill works again, launch settles it, gives the place back and closes Settled.
func TestACallWhoseKillFailsEndsWithinItsBound(t *testing.T) {
	path, pids := double(t)
	r, deadlines := runner(path)
	r.Records = t.TempDir()
	replace(t, &endLimit, 300*time.Millisecond)
	var refused atomic.Bool
	refused.Store(true)
	replace(t, &signal, func(pid int, sig syscall.Signal) error {
		if refused.Load() {
			return syscall.EPERM
		}
		return syscall.Kill(pid, sig)
	})
	start := time.Now()
	_, err := r.Run(context.Background(), 300*time.Millisecond, "--tty=false", "hang")
	var unsettled *Unsettled
	if !errors.Is(err, ErrDeadline) || !errors.Is(err, errUnended) || !errors.As(err, &unsettled) ||
		deadlines.Load() != 1 {
		t.Fatalf("a call whose kill failed gave %v", err)
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("a call whose kill failed took %v", elapsed)
	}
	if left := records(t, r.Records); len(left) != 1 {
		t.Fatalf("records: %v", left)
	}
	if running, _, _ := r.Budget.Counts(); running != 1 {
		t.Fatalf("%d places taken while the leader runs", running)
	}
	refused.Store(false)
	_ = syscall.Kill(-leaderOf(t, pids), syscall.SIGKILL)
	select {
	case <-unsettled.Settled:
	case <-time.After(10 * time.Second):
		t.Fatal("the group that ended was not settled")
	}
	if running, _, _ := r.Budget.Counts(); running != 0 {
		t.Fatalf("%d places taken after the settle", running)
	}
	if left := records(t, r.Records); len(left) != 0 {
		t.Fatalf("records left: %v", left)
	}
}

// leaderOf is the leader the double wrote (the first ID of its file), the ID of the call's group.
func leaderOf(t *testing.T, pids string) int {
	t.Helper()
	raw, _ := os.ReadFile(pids)
	fields := strings.Fields(string(raw))
	if len(fields) != 2 {
		t.Fatalf("the double wrote %q", raw)
	}
	leader, _ := strconv.Atoi(fields[0])
	return leader
}

// The inspection of the leader for the call's record stalls past the call's deadline: the call ends at its deadline as
// a deadline failure, its group is killed then and not only once the inspection returns, and the call's place of the
// budget is given back only after the inspection returned and the group was settled.
func TestAStalledInspectionEndsTheCallAtItsDeadline(t *testing.T) {
	path, pids := double(t)
	r, deadlines := runner(path)
	r.Records = t.TempDir()
	stall := make(chan struct{})
	resume := sync.OnceFunc(func() { close(stall) })
	replace(t, &startTime, func(int) (string, error) {
		<-stall
		return "", errors.New("sysctl stalled")
	})
	// the stalled inspection is let go also when the test fails before it does so
	t.Cleanup(resume)
	start := time.Now()
	_, err := r.Run(context.Background(), 300*time.Millisecond, "--tty=false", "hang")
	if !errors.Is(err, ErrDeadline) || !errors.Is(err, errStalled) || deadlines.Load() != 1 || r.Deadlines() != 1 {
		t.Fatalf("a call whose inspection stalled gave %v, %d deadlines", err, deadlines.Load())
	}
	if elapsed := time.Since(start); elapsed > 300*time.Millisecond+time.Second {
		t.Fatalf("the call whose inspection stalled took %v", elapsed)
	}
	if child := member(t, pids); !gone(child) {
		t.Fatalf("the child %d of the stalled call lives on", child)
	}
	var unsettled *Unsettled
	if !errors.As(err, &unsettled) {
		t.Fatalf("a stalled call returned as settled: %v", err)
	}
	if running, _, _ := r.Budget.Counts(); running != 1 {
		t.Fatalf("%d places taken before the stalled inspection returned", running)
	}
	// the next call over the same budget, without a record, runs while the stalled one holds its place
	next := &Runner{Limactl: path, Env: r.Env, Dir: r.Dir, Budget: r.Budget}
	if text, err := next.Run(context.Background(), 5*time.Second, "--tty=false", "list"); err != nil ||
		text != "ok --tty=false list" {
		t.Fatalf("the next call during the stall: %q %v", text, err)
	}
	resume()
	select {
	case <-unsettled.Settled:
	case <-time.After(10 * time.Second):
		t.Fatal("the stalled call was not settled once its inspection returned")
	}
	if running, _, _ := r.Budget.Counts(); running != 0 {
		t.Fatalf("%d places taken after the settle", running)
	}
	if leader := leaderOf(t, pids); !gone(leader) {
		t.Fatalf("the leader %d of the stalled call lives on", leader)
	}
	if left := records(t, r.Records); len(left) != 0 {
		t.Fatalf("records left: %v", left)
	}
}

// A start that returns only after Run gave up on it (awaitStart: the deadline and endLimit passed), whose record's
// inspection then stalls: no receiver is left to end the call at its deadline, so launch ends the real group as soon as
// it has it, before the inspection begins, and the process does not run on for the stall; once the inspection
// returned, the group is settled and the call's place of the budget is given back.
func TestALateStartIsEndedBeforeItsRecord(t *testing.T) {
	path, _ := double(t)
	r, deadlines := runner(path)
	r.Records = t.TempDir()
	replace(t, &endLimit, 100*time.Millisecond)
	late := make(chan struct{})
	free := sync.OnceFunc(func() { close(late) })
	replace(t, &begin, func(command *exec.Cmd) error {
		<-late
		return command.Start()
	})
	var mu sync.Mutex
	var kills []int
	replace(t, &signal, func(pid int, sig syscall.Signal) error {
		if sig == syscall.SIGKILL {
			mu.Lock()
			kills = append(kills, pid)
			mu.Unlock()
		}
		return syscall.Kill(pid, sig)
	})
	stall := make(chan struct{})
	resume := sync.OnceFunc(func() { close(stall) })
	inspected := make(chan bool, 1)
	replace(t, &startTime, func(group int) (string, error) {
		mu.Lock()
		ended := slices.Contains(kills, -group)
		mu.Unlock()
		inspected <- ended
		<-stall
		return "", errors.New("sysctl stalled")
	})
	// the late start and the stalled inspection are let go also when the test fails before it does so
	t.Cleanup(resume)
	t.Cleanup(free)
	_, err := r.Run(context.Background(), 100*time.Millisecond, "--tty=false", "hang")
	var unsettled *Unsettled
	if !errors.Is(err, errStalled) || !errors.As(err, &unsettled) || deadlines.Load() != 1 {
		t.Fatalf("a start that outlasted its deadline gave %v, %d deadlines", err, deadlines.Load())
	}
	free()
	select {
	case ended := <-inspected:
		if !ended {
			t.Fatal("the group of a late start was not ended before its record's inspection")
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the late start was never inspected")
	}
	if running, _, _ := r.Budget.Counts(); running != 1 {
		t.Fatalf("%d places taken during the stalled inspection", running)
	}
	resume()
	select {
	case <-unsettled.Settled:
	case <-time.After(10 * time.Second):
		t.Fatal("the late start was not settled once its inspection returned")
	}
	if running, _, _ := r.Budget.Counts(); running != 0 {
		t.Fatalf("%d places taken after the settle", running)
	}
	if left := records(t, r.Records); len(left) != 0 {
		t.Fatalf("records left: %v", left)
	}
}

// After its leader ended, a member of the call's group lives on past the bound (the kill is lost: the signal double
// sends no SIGKILL, the probe is the kernel's): the call still ends within the bound as an *Unsettled ErrLingered, the
// group's record stays for the next launcher, and the call's place of the budget stays taken. Once the member is gone,
// a settle confirms it and removes the record.
func TestAGroupNotGoneAtTheBoundKeepsItsRecord(t *testing.T) {
	path, pids := double(t)
	r, _ := runner(path)
	r.Records = t.TempDir()
	replace(t, &endLimit, 300*time.Millisecond)
	replace(t, &signal, func(pid int, sig syscall.Signal) error {
		if sig == syscall.SIGKILL {
			return nil
		}
		return syscall.Kill(pid, sig)
	})
	start := time.Now()
	text, err := r.Run(context.Background(), time.Minute, "--tty=false", "leave")
	elapsed := time.Since(start)
	child := member(t, pids)
	// the test ends its own child in every case; the runner's init reaps it
	t.Cleanup(func() { _ = syscall.Kill(child, syscall.SIGKILL) })
	var unsettled *Unsettled
	if !errors.Is(err, ErrLingered) || !errors.As(err, &unsettled) || text != "left" {
		t.Fatalf("%q %v", text, err)
	}
	if elapsed < endLimit || elapsed > endLimit+2*time.Second {
		t.Fatalf("the settle of a group that lives on took %v", elapsed)
	}
	if syscall.Kill(child, 0) != nil {
		t.Fatal("the member of the group ended although no kill was sent")
	}
	left := records(t, r.Records)
	if len(left) != 1 {
		t.Fatalf("the record of a group that lives on went: %v", left)
	}
	if running, _, _ := r.Budget.Counts(); running != 1 {
		t.Fatalf("%d places taken while the group lives on", running)
	}
	if err := syscall.Kill(child, syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	if !gone(child) {
		t.Fatalf("the member %d was not reaped", child)
	}
	if !settle(leaderOf(t, pids), left[0]) || len(records(t, r.Records)) != 0 {
		t.Fatal("the settle of a group that is gone did not remove its record")
	}
}

// A call whose context ended before it starts nothing: no process, no kill, no place of the budget, no refusal.
func TestACallAfterItsDeadlineStartsNoProcess(t *testing.T) {
	path, pids := double(t)
	r, deadlines := runner(path)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := r.Run(ctx, time.Minute, "--tty=false", "hang"); !errors.Is(err, ErrDeadline) || errors.Is(err, ErrBudget) {
		t.Fatalf("a call after its deadline gave %v", err)
	}
	if _, err := r.Run(context.Background(), 0, "--tty=false", "hang"); !errors.Is(err, ErrDeadline) {
		t.Fatalf("a call without time gave %v", err)
	}
	if _, err := os.Stat(pids); err == nil {
		t.Fatal("a call after its deadline started limactl")
	}
	running, minute, refusals := r.Budget.Counts()
	if running != 0 || refusals != 0 || minute != 0 || r.Deadlines() != 0 || deadlines.Load() != 0 {
		t.Fatalf("counts %d %d %d, deadlines %d", running, minute, refusals, r.Deadlines())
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
	// limactl ended with 0 while a child it left held the output open past WaitDelay: a success with its output
	if text, err := (&Runner{}).ended(exec.ErrWaitDelay, output); text != "partial output" || err != nil {
		t.Fatalf("a wait cut by WaitDelay gave %q %v", text, err)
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
	if failed.Error() != "lima: limactl ended with 3" {
		t.Fatalf("a failed call is named %q", failed.Error())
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

// Every tail takes one form (Tail): the last TailMax characters - not bytes - of valid UTF-8 without a NUL, or nil. That
// holds for output of full length with a copy error after it, for a long error of a start and for output that holds
// invalid bytes, a NUL or a character cut by the bound of the kept output.
func TestTheTailIsBounded(t *testing.T) {
	var output tail
	for i := 0; i < 10000; i++ {
		output.Write([]byte("0123456789"))
	}
	if got := Tail(output.String()); got == nil || utf8.RuneCountInString(*got) != TailMax ||
		!strings.HasSuffix(*got, "0123456789") {
		t.Fatalf("tail %v", got)
	}
	_, err := (&Runner{}).ended(errors.New("copying the output failed"), &output)
	got := Tail(*TailOf(err, ""))
	if got == nil || utf8.RuneCountInString(*got) != TailMax || !strings.HasSuffix(*got, "copying the output failed") {
		t.Fatalf("the tail of full output with a copy error: %v", got)
	}
	start := &Failed{Exit: -1, Tail: "fork/exec " + strings.Repeat("/x", 3*TailMax) + ": no such file"}
	if got := Tail(*TailOf(start, "")); got == nil || utf8.RuneCountInString(*got) != TailMax ||
		!strings.HasSuffix(*got, ": no such file") {
		t.Fatalf("the tail of a long start error: %v", got)
	}
	var wide tail
	for i := 0; i < 3*TailMax; i++ {
		wide.Write([]byte("é"))
	}
	wide.Write([]byte("a\x00b\xff\xfec"))
	got = Tail(wide.String())
	if got == nil || !utf8.ValidString(*got) || strings.ContainsRune(*got, 0) ||
		utf8.RuneCountInString(*got) != TailMax || !strings.HasSuffix(*got, "éa?b?c") {
		t.Fatalf("the tail of output with a NUL and invalid bytes: %v", got)
	}
	if got := Tail("\x00"); got == nil || *got != "?" {
		t.Fatalf("a NUL alone: %v", got)
	}
	if TailOf(nil, "") != nil || Tail("") != nil || Tail(" \n\t") != nil {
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
	if !strings.Contains(text, "  arch: \""+limaArch(runtime.GOARCH)+"\"\n") {
		t.Fatalf("the template names another architecture than the host's:\n%s", text)
	}
	// a lima.yaml without the launcher's disk line, or with one that names no size of GiB, gives none
	for _, other := range []string{"cpus: 2\n", "disk: \"40MiB\"\n", "disk: \"0GiB\"\n"} {
		if size, ok := DiskGiB([]byte(other)); ok || size != 0 {
			t.Fatalf("the disk of %q read as %d", other, size)
		}
	}
}

// Lima names the architectures of Go by its own names: amd64 is x86_64, and the arm64 of a Mac is aarch64.
func TestTheArchitectureIsLimasName(t *testing.T) {
	if limaArch("amd64") != "x86_64" || limaArch("arm64") != "aarch64" {
		t.Fatalf("amd64 is %q, arm64 %q", limaArch("amd64"), limaArch("arm64"))
	}
}

// A start launch hands over after the deadline (awaitStart): one that waits before the bound ends is taken, as is one
// that waits when the bound ends (startNow); none is taken where none was handed over. The channels decide alone: a
// bound that never ends (nil) and one that ended (closed) leave no choice to the scheduler.
func TestAStartHandedOverAfterTheDeadlineIsTakenUntilItsBound(t *testing.T) {
	started := make(chan begun, 1)
	started <- begun{group: 7}
	if start, ok := lateStart(started, nil); !ok || start.group != 7 {
		t.Fatalf("a start before the bound ended: %+v %v", start, ok)
	}
	ended := make(chan time.Time)
	close(ended)
	if start, ok := lateStart(started, ended); ok {
		t.Fatalf("a start was taken where none was handed over: %+v", start)
	}
	started <- begun{group: 8}
	if start, ok := startNow(started); !ok || start.group != 8 {
		t.Fatalf("a start that waits when the bound ended: %+v %v", start, ok)
	}
}

// The end of a leader that Run takes after the call's deadline ended (its select found both ready) is a deadline
// failure, counted with its evidence, also for a leader that ended with 0: errUnended when its group was not confirmed
// gone, ErrDeadline when it was. Within the deadline the same end is the leader's own result.
func TestALateLeaderIsADeadlineFailure(t *testing.T) {
	r, deadlines := runner("/nonexistent/limactl")
	output := &tail{}
	output.Write([]byte("late"))
	settled := make(chan struct{})
	close(settled)
	ended, cancel := context.WithCancel(context.Background())
	cancel()
	text, err := r.outcome(ended, finished{gone: true}, output, settled)
	if text != "late" || !errors.Is(err, ErrDeadline) || errors.Is(err, errUnended) {
		t.Fatalf("a late leader whose group is gone gave %q %v", text, err)
	}
	if _, err := r.outcome(ended, finished{}, output, settled); !errors.Is(err, errUnended) {
		t.Fatalf("a late leader whose group lives on gave %v", err)
	}
	if r.Deadlines() != 2 || deadlines.Load() != 2 {
		t.Fatalf("%d deadlines counted, %d snapshots", r.Deadlines(), deadlines.Load())
	}
	text, err = r.outcome(context.Background(), finished{gone: true}, output, settled)
	if text != "late" || err != nil {
		t.Fatalf("a leader within the deadline gave %q %v", text, err)
	}
	if r.Deadlines() != 2 {
		t.Fatal("a leader within the deadline was counted as a deadline")
	}
}
