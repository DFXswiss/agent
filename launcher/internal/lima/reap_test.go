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
		Budget: spawn.New(nil), Records: dir}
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
	if (&Runner{}).record(alive.Process.Pid) != "" {
		t.Fatal("a runner without a record directory wrote one")
	}
	if (&Runner{Records: filepath.Join(t.TempDir(), "missing")}).record(alive.Process.Pid) != "" {
		t.Fatal("a record in a missing directory")
	}
	ended := exec.Command("/bin/true")
	_ = ended.Run()
	if (&Runner{Records: t.TempDir()}).record(ended.Process.Pid) != "" {
		t.Fatal("a record of a process that ended")
	}
	dir := t.TempDir()
	path := (&Runner{Records: dir}).record(alive.Process.Pid)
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
