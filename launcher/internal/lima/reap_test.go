package lima

// A limactl call must not outlive the launcher that owned it (L4): its group is recorded while it runs, and the next
// launcher kills every recorded group whose leader is still that process - and nothing else.

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/spawn"
)

func records(t *testing.T, dir string) []string {
	t.Helper()
	found, _ := filepath.Glob(filepath.Join(dir, recordPrefix+"*"+recordSuffix))
	return found
}

func waitFor(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for i := 0; i < 250; i++ {
		if ok() {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("%s did not happen", what)
}

// The launcher that started the call is gone (its timer with it); a new launcher over the same home ends the call's
// whole group, and the record goes.
func TestTheNextLauncherKillsTheGroupOfACallItsPredecessorLeft(t *testing.T) {
	path, pids := double(t)
	dir := t.TempDir()
	first := &Runner{Limactl: path, Env: Environment("/nonexistent/lima", "/nonexistent"), Dir: "/",
		Budget: spawn.NewBounded(nil, spawn.MaxConcurrent, spawn.PerMinute), Records: dir}
	ended := make(chan error, 1)
	go func() {
		_, err := first.Run(context.Background(), time.Hour, "--tty=false", "hang")
		ended <- err
	}()
	waitFor(t, "the record and the child", func() bool {
		raw, _ := os.ReadFile(pids)
		return len(records(t, dir)) == 1 && len(strings.Fields(string(raw))) == 2
	})
	raw, _ := os.ReadFile(pids)
	if killed := Reap(dir); killed != 1 {
		t.Fatalf("%d groups killed", killed)
	}
	for _, field := range strings.Fields(string(raw)) {
		pid, _ := strconv.Atoi(field)
		if !gone(pid) {
			t.Fatalf("process %d of the left call lives on", pid)
		}
	}
	select {
	case err := <-ended:
		var failed *Failed
		if !errors.As(err, &failed) {
			t.Fatalf("the killed call ended with %v", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the killed call did not end")
	}
	if left := records(t, dir); len(left) != 0 {
		t.Fatalf("records left: %v", left)
	}
}

// startAlone is a process in a group of its own, as a Lima host agent is; it is ended at the test's end.
func startAlone(t *testing.T, ownGroup bool) *exec.Cmd {
	t.Helper()
	command := exec.Command("/bin/sleep", "30")
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: ownGroup}
	if err := command.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = command.Process.Kill()
		_, _ = command.Process.Wait()
	})
	return command
}

func writeRecord(t *testing.T, dir, name, text string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

// A record whose ID now belongs to another process (another start time), a process that leads no group of that ID,
// a record of a process that ended and records that are no records: each is removed, nothing is killed.
func TestARecordOfAnotherProcessIsRemovedWithoutAKill(t *testing.T) {
	dir := t.TempDir()
	reused := startAlone(t, true)
	member := startAlone(t, false)
	ended := exec.Command("/bin/true")
	if err := ended.Run(); err != nil {
		t.Fatal(err)
	}
	memberStart, err := host.StartTime(member.Process.Pid)
	if err != nil {
		t.Fatal(err)
	}
	writeRecord(t, dir, "call-1.group", strconv.Itoa(reused.Process.Pid)+" 1.0\n")
	writeRecord(t, dir, "call-2.group", strconv.Itoa(member.Process.Pid)+" "+memberStart+"\n")
	writeRecord(t, dir, "call-3.group", strconv.Itoa(ended.Process.Pid)+" 1.0\n")
	writeRecord(t, dir, "call-4.group", "one field\n")
	writeRecord(t, dir, "call-5.group", "x 1.0\n")
	writeRecord(t, dir, "call-6.group", "1 1.0\n")
	writeRecord(t, dir, "notes.txt", "kept")
	if killed := Reap(dir); killed != 0 {
		t.Fatalf("%d groups killed", killed)
	}
	for _, alive := range []*exec.Cmd{reused, member} {
		if syscall.Kill(alive.Process.Pid, 0) != nil {
			t.Fatalf("process %d was hit", alive.Process.Pid)
		}
	}
	if left := records(t, dir); len(left) != 0 {
		t.Fatalf("records left: %v", left)
	}
	if _, err := os.Stat(filepath.Join(dir, "notes.txt")); err != nil {
		t.Fatal("a file that is no record was removed")
	}
	if Reap(filepath.Join(dir, "missing")) != 0 {
		t.Fatal("a missing directory holds no records")
	}
}

func TestARecordIsKeptOnlyWhereItCanBe(t *testing.T) {
	alive := startAlone(t, true)
	if path, err := (&Runner{}).record(alive.Process.Pid); path != "" || err != nil {
		t.Fatal("a runner without a record directory wrote one")
	}
	if path, err := (&Runner{Records: filepath.Join(t.TempDir(), "missing")}).record(alive.Process.Pid); path != "" || err == nil {
		t.Fatal("a record in a missing directory passed")
	}
	ended := exec.Command("/bin/true")
	_ = ended.Run()
	if path, err := (&Runner{Records: t.TempDir()}).record(ended.Process.Pid); path != "" || err == nil {
		t.Fatal("a record of a process whose start time cannot be read passed")
	}
	dir := t.TempDir()
	path, err := (&Runner{Records: dir}).record(alive.Process.Pid)
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(path)
	start, _ := host.StartTime(alive.Process.Pid)
	if string(raw) != strconv.Itoa(alive.Process.Pid)+" "+start+"\n" {
		t.Fatalf("record %q", raw)
	}
	// the record of a live group leader with its start time is what Reap kills
	if Reap(dir) != 1 {
		t.Fatal("the recorded group was not killed")
	}
	state, err := alive.Process.Wait()
	if err != nil || state.Sys().(syscall.WaitStatus).Signal() != syscall.SIGKILL {
		t.Fatalf("the recorded leader ended with %v %v", state, err)
	}
}

// A call whose record cannot be kept would outlive a launcher that ends meanwhile without a deadline: it is ended at
// once with its whole group, and the call fails ErrRecord; the next call with a record directory runs.
func TestACallWhoseRecordCannotBeKeptIsEndedAtOnce(t *testing.T) {
	path, pids := double(t)
	r, _ := runner(path)
	r.Records = filepath.Join(t.TempDir(), "missing")
	start := time.Now()
	if _, err := r.Run(context.Background(), time.Hour, "--tty=false", "hang"); !errors.Is(err, ErrRecord) {
		t.Fatalf("a call without its record gave %v", err)
	}
	if time.Since(start) > 10*time.Second {
		t.Fatal("the call without its record was not ended at once")
	}
	raw, _ := os.ReadFile(pids)
	for _, field := range strings.Fields(string(raw)) {
		pid, _ := strconv.Atoi(field)
		if !gone(pid) {
			t.Fatalf("process %d of the call lives on", pid)
		}
	}
	// a start time that cannot be read is the same
	replace(t, &startTime, func(int) (string, error) { return "", errors.New("sysctl refused") })
	r.Records = t.TempDir()
	if _, err := r.Run(context.Background(), time.Hour, "--tty=false", "list"); !errors.Is(err, ErrRecord) {
		t.Fatalf("a call whose leader cannot be read gave %v", err)
	}
	startTime = host.StartTime
	if text, err := r.Run(context.Background(), time.Minute, "--tty=false", "list"); err != nil || text != "ok --tty=false list" {
		t.Fatalf("%q %v", text, err)
	}
	if left := records(t, r.Records); len(left) != 0 {
		t.Fatalf("records left: %v", left)
	}
}

// replace sets a function variable of the package for one test.
func replace[T any](t *testing.T, variable *T, value T) {
	t.Helper()
	saved := *variable
	*variable = value
	t.Cleanup(func() { *variable = saved })
}

// A record whose inspection or kill failed stays for the next start and counts no kill; an unreadable record stays.
func TestARecordWhoseInspectionOrKillFailedStays(t *testing.T) {
	alive := startAlone(t, true)
	start, err := host.StartTime(alive.Process.Pid)
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	writeRecord(t, dir, "call-1.group", strconv.Itoa(alive.Process.Pid)+" "+start+"\n")
	if err := os.MkdirAll(filepath.Join(dir, "call-2.group", "x"), 0o700); err != nil {
		t.Fatal(err)
	}
	replace(t, &startTime, func(int) (string, error) { return "", errors.New("sysctl refused") })
	if Reap(dir) != 0 || len(records(t, dir)) != 2 {
		t.Fatal("a record whose inspection failed was removed or counted")
	}
	startTime = host.StartTime
	replace(t, &signal, func(int, syscall.Signal) error { return syscall.EPERM })
	if Reap(dir) != 0 || len(records(t, dir)) != 2 {
		t.Fatal("a record whose kill failed was removed or counted as a kill")
	}
	if syscall.Kill(alive.Process.Pid, 0) != nil {
		t.Fatal("the recorded leader was hit by a failed kill")
	}
	signal = syscall.Kill
	if Reap(dir) != 1 || len(records(t, dir)) != 1 {
		t.Fatal("the record was not settled once the kill worked; the unreadable one must stay")
	}
	// a record that cannot be opened (gone since the directory was read) is left for the next start, nothing is killed
	if reap(filepath.Join(dir, "call-7.group")) || len(records(t, dir)) != 1 {
		t.Fatal("a record that cannot be opened was counted, or the other one went")
	}
}

// A record that is a link - also to a valid record of a living group -, a FIFO or a file beyond maxRecord (also one
// whose fields name a living group) is no record of a call: it goes without a read through it and without a kill, the
// link's target stays, and the FIFO holds nothing up.
func TestARecordThatIsNoRegularFileWithinItsBoundGoesWithoutAKill(t *testing.T) {
	alive := startAlone(t, true)
	start, err := host.StartTime(alive.Process.Pid)
	if err != nil {
		t.Fatal(err)
	}
	line := strconv.Itoa(alive.Process.Pid) + " " + start
	elsewhere := t.TempDir()
	writeRecord(t, elsewhere, "call-9.group", line+"\n")
	dir := t.TempDir()
	if err := os.Symlink(filepath.Join(elsewhere, "call-9.group"), filepath.Join(dir, "call-1.group")); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(dir, "call-2.group"), 0o600); err != nil {
		t.Fatal(err)
	}
	writeRecord(t, dir, "call-3.group", line+strings.Repeat(" ", maxRecord)+"\n")
	began := time.Now()
	if killed := Reap(dir); killed != 0 || len(records(t, dir)) != 0 {
		t.Fatalf("%d groups killed, records left: %v", killed, records(t, dir))
	}
	if elapsed := time.Since(began); elapsed > time.Second {
		t.Fatalf("the reap took %v", elapsed)
	}
	if syscall.Kill(alive.Process.Pid, 0) != nil {
		t.Fatal("the group a link or an oversized record named was killed")
	}
	if len(records(t, elsewhere)) != 1 {
		t.Fatal("the target of a linked record was removed")
	}
}

// The leader of a left call ended, a child of its group lives: no process can have the group's ID while the group
// lives, so the group is the call's and is killed; once it is gone, its record goes without a kill.
func TestTheGroupOfALeaderThatEndedIsKilled(t *testing.T) {
	leader := exec.Command("/bin/sh", "-c", "sleep 300 > /dev/null 2>&1 & echo $!")
	leader.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	out, err := leader.Output()
	if err != nil {
		t.Fatal(err)
	}
	child, err := strconv.Atoi(strings.TrimSpace(string(out)))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = syscall.Kill(child, syscall.SIGKILL) })
	dir := t.TempDir()
	writeRecord(t, dir, "call-1.group", strconv.Itoa(leader.Process.Pid)+" 1.0\n")
	if killed := Reap(dir); killed != 1 {
		t.Fatalf("%d groups killed", killed)
	}
	if !gone(child) {
		t.Fatal("the child of the ended leader lives on")
	}
	writeRecord(t, dir, "call-1.group", strconv.Itoa(leader.Process.Pid)+" 1.0\n")
	if Reap(dir) != 0 || len(records(t, dir)) != 0 {
		t.Fatal("the record of a group that is gone stayed or counted a kill")
	}
}
