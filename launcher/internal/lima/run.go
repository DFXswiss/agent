// Package lima runs the pinned limactl, the one program the launcher starts (ADR-2020 L2, L4, D-2020-12).
//
// Every call takes a place of the spawn budget (at most 4 at once, 60 a minute), starts limactl by its absolute path
// with a fixed environment in a process group of its own and has a deadline: at the deadline the whole group is
// killed and the call fails that one order visibly (`deadline`), never the launcher; the next call runs as before.
// Lima's host agent starts in a process group of its own (Lima's executil.BackgroundSysProcAttr), so the kill of a
// stalled short call never ends a running VM, and a restart of the launcher neither (AbandonProcessGroup, L7).
package lima

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/spawn"
)

const (
	// TailMax is the bounded tail of limactl's output in a result (contracts/launcher/objects.json result tail).
	TailMax = 2048
	// WaitDelay bounds the wait for the output pipes of a call that ended or was killed: a child that escaped the
	// group and holds them open cannot hold the call.
	WaitDelay = 2 * time.Second
)

var (
	// ErrDeadline is a call that ran into its deadline and was killed with its group.
	ErrDeadline = errors.New("lima: deadline")
	// ErrBudget is a call the spawn budget refused.
	ErrBudget = spawn.ErrBudget
)

// Failed is a call that ended with an exit code other than 0.
type Failed struct {
	Exit int
	Tail string
}

func (f *Failed) Error() string { return fmt.Sprintf("lima: limactl ended with %d", f.Exit) }

// Runner starts limactl.
type Runner struct {
	// Limactl is the absolute path of the pinned limactl.
	Limactl string
	// Env is the whole environment of a call.
	Env []string
	// Dir is the working directory of a call.
	Dir string
	// Budget bounds the starts.
	Budget *spawn.Budget
	// Records is the directory of the records of the running calls (Reap); "" keeps none.
	Records string
	// OnDeadline is called after a call was killed at its deadline (the evidence snapshot of D-2020-17).
	OnDeadline func()
	deadlines  atomic.Uint64
}

// Environment is the fixed environment of a call: the Lima home, the launcher's home and a fixed PATH; no variable of
// the launcher's own environment passes.
func Environment(limaHome, home string) []string {
	return []string{
		"LIMA_HOME=" + limaHome,
		"HOME=" + home,
		"PATH=/usr/bin:/bin:/usr/sbin:/sbin",
		"LANG=C",
		"TMPDIR=" + home + "/run",
	}
}

// Deadlines is the number of calls killed at their deadline since the start.
func (r *Runner) Deadlines() uint64 { return r.deadlines.Load() }

// tail keeps the last TailMax bytes written to it.
type tail struct {
	mu   sync.Mutex
	data []byte
}

func (t *tail) Write(p []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.data = append(t.data, p...)
	if len(t.data) > 4*TailMax {
		t.data = append([]byte{}, t.data[len(t.data)-TailMax:]...)
	}
	return len(p), nil
}

// String is the tail as valid UTF-8 of at most TailMax characters, trimmed; "" when empty.
func (t *tail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	text := strings.TrimSpace(strings.ToValidUTF8(string(t.data), "?"))
	for utf8.RuneCountInString(text) > TailMax {
		_, size := utf8.DecodeRuneInString(text)
		text = text[size:]
	}
	return text
}

// Run runs limactl with args within timeout. It returns the tail of the output, and ErrBudget, ErrDeadline or a
// *Failed for a call that did not succeed.
func (r *Runner) Run(ctx context.Context, timeout time.Duration, args ...string) (string, error) {
	release, err := r.Budget.Acquire()
	if err != nil {
		return "", ErrBudget
	}
	defer release()
	output := &tail{}
	command := exec.Command(r.Limactl, args...)
	command.Env = r.Env
	command.Dir = r.Dir
	command.Stdin = nil
	command.Stdout = output
	command.Stderr = output
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	command.WaitDelay = WaitDelay
	if err := command.Start(); err != nil {
		return "", &Failed{Exit: -1, Tail: err.Error()}
	}
	group := command.Process.Pid
	// the record outlives the launcher, the call's timer does not: the next launcher ends the group (Reap)
	if record := r.record(group); record != "" {
		defer os.Remove(record)
	}
	done := make(chan error, 1)
	go func() { done <- command.Wait() }()
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case err := <-done:
		return r.ended(err, output)
	case <-timer.C:
	case <-ctx.Done():
	}
	// the deadline: the whole group of the call, limactl and every child it started in its group
	_ = syscall.Kill(-group, syscall.SIGKILL)
	<-done
	r.deadlines.Add(1)
	if r.OnDeadline != nil {
		r.OnDeadline()
	}
	return output.String(), ErrDeadline
}

// recordPrefix and recordSuffix name the record of a running call: call-<group>.group, holding the group's ID and
// the start time of its leader.
const (
	recordPrefix = "call-"
	recordSuffix = ".group"
)

// record writes the record of the running call whose group (and leader) is group; "" when it keeps none (no record
// directory, a leader that ended already, a directory it cannot write).
func (r *Runner) record(group int) string {
	if r.Records == "" {
		return ""
	}
	start, err := host.StartTime(group)
	if err != nil {
		return ""
	}
	path := filepath.Join(r.Records, recordPrefix+strconv.Itoa(group)+recordSuffix)
	if os.WriteFile(path, []byte(strconv.Itoa(group)+" "+start+"\n"), 0o600) != nil {
		return ""
	}
	return path
}

// Reap ends the limactl calls a launcher that ended left behind (L4: their deadline died with that launcher's timer):
// it reads every record of dir and kills the call's whole group with SIGKILL only when the process of the recorded ID
// still has the recorded start time and still leads a group of that ID - a process ID can be reused, also by a Lima
// host agent of the same account, which leads a group of its own and is never hit. Every record is removed; a call
// whose leader ended already is not killed (its group cannot be told from a new one). It returns the groups killed.
func Reap(dir string) int {
	entries, _ := os.ReadDir(dir)
	killed := 0
	for _, entry := range entries {
		name := entry.Name()
		if !strings.HasPrefix(name, recordPrefix) || !strings.HasSuffix(name, recordSuffix) {
			continue
		}
		path := filepath.Join(dir, name)
		raw, _ := os.ReadFile(path)
		_ = os.Remove(path)
		fields := strings.Fields(string(raw))
		if len(fields) != 2 {
			continue
		}
		group, err := strconv.Atoi(fields[0])
		if err != nil || group <= 1 {
			continue
		}
		start, err := host.StartTime(group)
		leader, errGroup := syscall.Getpgid(group)
		if err == nil && errGroup == nil && start == fields[1] && leader == group {
			_ = syscall.Kill(-group, syscall.SIGKILL)
			killed++
		}
	}
	return killed
}

func (r *Runner) ended(err error, output *tail) (string, error) {
	text := output.String()
	if err == nil {
		return text, nil
	}
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		return text, &Failed{Exit: exit.ExitCode(), Tail: text}
	}
	if errors.Is(err, exec.ErrWaitDelay) {
		// limactl ended with 0, a child it left behind still held the output open
		return text, nil
	}
	return text, &Failed{Exit: -1, Tail: strings.TrimSpace(text + " " + err.Error())}
}

// tailOf is the tail for a result: nil when empty (the contract's tail is 1 to 2048 characters or null).
func tailOf(text string) *string {
	if text == "" {
		return nil
	}
	return &text
}

// TailOf is the result's tail of an error of Run ("" and nil for none).
func TailOf(err error, text string) *string {
	var failed *Failed
	if errors.As(err, &failed) {
		return tailOf(failed.Tail)
	}
	return tailOf(text)
}
