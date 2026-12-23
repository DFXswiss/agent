// Package lima runs the pinned limactl, the one program the launcher starts (ADR-2020 L2, L4, D-2020-12).
//
// Every call takes a place of the spawn budget (at most 4 at once, 60 a minute), starts limactl by its absolute path
// with a fixed environment in a process group of its own and has a deadline: at the deadline the whole group is
// killed and the call fails that one order visibly (`deadline`), never the launcher; the next call runs as before.
// Once a call's leader ended, what it left in its group is ended too (settle). That is safe for `limactl start` only
// because Lima's host agent, with its driver, leads a process group of its own before start returns: an assumption read
// from Lima's source (executil.BackgroundSysProcAttr), not yet observed on a device. The stall rehearsal checks it
// (images/launcher/stall-rehearsal.sh), and no device is activated before it passed (runbooks/launcher.md section 5).
// The same group of its own keeps the kill of a stalled short call and a restart of the launcher from ending a running
// VM (AbandonProcessGroup, L7).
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
	// ErrRecord is a call whose record could not be kept: it was ended at once, since a launcher that ended meanwhile
	// would leave it running without a deadline (the fault disk).
	ErrRecord = errors.New("lima: record")

	// errEnded is a call whose deadline ended before it started: nothing was started or killed.
	errEnded = fmt.Errorf("%w: it ended before the call started", ErrDeadline)
	// errUnended is a call killed at its deadline whose leader did not end within endLimit.
	errUnended = fmt.Errorf("%w: the call's group did not end after its kill", ErrDeadline)
)

// startTime and signal are host.StartTime and syscall.Kill, endLimit bounds the wait for the leader of a killed call;
// the tests replace them to reach a failed inspection and a failed kill.
var (
	startTime = host.StartTime
	signal    = syscall.Kill
	endLimit  = 5 * time.Second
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
// *Failed for a call that did not succeed. A call the spacing of a new process holds back waits for it within ctx
// (spawn.Budget.Wait); a call beyond a bound of the budget is refused at once (ErrBudget), and a call whose ctx ended
// already fails ErrDeadline (errEnded); neither starts anything. The deadline covers the call's whole way once it was
// admitted: the start, the record, the run and the end of its group, each bounded (stop).
func (r *Runner) Run(ctx context.Context, timeout time.Duration, args ...string) (string, error) {
	if timeout <= 0 {
		return "", errEnded
	}
	release, err := r.Budget.Wait(ctx)
	switch {
	case errors.Is(err, spawn.ErrEnded):
		return "", errEnded
	case err != nil:
		return "", ErrBudget
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	if ctx.Err() != nil {
		release()
		return "", errEnded
	}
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
		release()
		return "", &Failed{Exit: -1, Tail: err.Error()}
	}
	group := command.Process.Pid
	// the record outlives the launcher, the call's timer does not: the next launcher ends the group (Reap); it is
	// written before the wait could reap the leader, whose start time it holds
	record, recordErr := r.record(group)
	done := make(chan error, 1)
	go func() {
		err := command.Wait()
		// the place of the budget is the process's: it is given back once the leader ended, also after Run returned
		release()
		done <- err
	}()
	if recordErr != nil {
		// a call whose record cannot be kept would outlive a launcher that ends meanwhile: it is ended now
		stop(group, "", done)
		return output.String(), fmt.Errorf("%w: %w", ErrRecord, recordErr)
	}
	select {
	case err := <-done:
		// the leader ended: whatever it left in its group is no part of a finished call (Lima's host agent leads a
		// group of its own)
		settle(group, record)
		return r.ended(err, output)
	case <-ctx.Done():
	}
	// the deadline: the whole group of the call, limactl and every child it started in its group
	ended := stop(group, record, done)
	r.deadlines.Add(1)
	if r.OnDeadline != nil {
		r.OnDeadline()
	}
	if !ended {
		return output.String(), errUnended
	}
	return output.String(), ErrDeadline
}

// endGroup kills what is left of the group of a call: nil when the group is gone, also when it was gone before.
func endGroup(group int) error {
	if err := signal(-group, syscall.SIGKILL); err != nil && !errors.Is(err, syscall.ESRCH) {
		return err
	}
	return nil
}

// settle ends what is left of the group of a call whose leader ended and removes the call's record ("" for none) once
// the group is gone; the record of a group that could not be ended stays for the next launcher (Reap).
func settle(group int, record string) {
	if endGroup(group) == nil && record != "" {
		_ = os.Remove(record)
	}
}

// stop ends the group of a call whose leader runs and waits for the leader at most endLimit: false when the leader did
// not end in that time (a kill that failed). Then the record stays for the next launcher (Reap) and the call's place of
// the budget stays taken until the leader ends.
func stop(group int, record string, done <-chan error) bool {
	_ = endGroup(group)
	timer := time.NewTimer(endLimit)
	defer timer.Stop()
	select {
	case <-done:
		settle(group, record)
		return true
	case <-timer.C:
		return false
	}
}

// recordPrefix and recordSuffix name the record of a running call: call-<group>.group, holding the group's ID and
// the start time of its leader.
const (
	recordPrefix = "call-"
	recordSuffix = ".group"
)

// record writes the record of the running call whose group (and leader) is group: its path, "" without a record
// directory (no record is kept), and an error when the leader's start time cannot be read or the record cannot be
// written.
func (r *Runner) record(group int) (string, error) {
	if r.Records == "" {
		return "", nil
	}
	start, err := startTime(group)
	if err != nil {
		return "", err
	}
	path := filepath.Join(r.Records, recordPrefix+strconv.Itoa(group)+recordSuffix)
	if err := os.WriteFile(path, []byte(strconv.Itoa(group)+" "+start+"\n"), 0o600); err != nil {
		_ = os.Remove(path)
		return "", err
	}
	return path, nil
}

// Reap ends the limactl calls a launcher that ended left behind (L4: their deadline died with that launcher's timer)
// and returns the groups it killed. A record names the call's group (the ID of its leader) and the leader's start time.
// The kernel gives no process an ID that is still the ID of a living group, so while any process of the recorded group
// lives, the group is the call's: when the process of the ID still has the recorded start time, or no process has the
// ID any more, the whole group is killed with SIGKILL (a group without a process is gone already); when another
// process has the ID now (a different start time, also a Lima host agent of the same account, which leads a group of
// its own), the call's group ended before the ID came free, and nothing is killed. A record is removed only when its
// group is gone or was killed, or when it is no record of a call; a record whose inspection or kill failed stays for the
// next start.
func Reap(dir string) int {
	entries, _ := os.ReadDir(dir)
	killed := 0
	for _, entry := range entries {
		name := entry.Name()
		if strings.HasPrefix(name, recordPrefix) && strings.HasSuffix(name, recordSuffix) && reap(filepath.Join(dir, name)) {
			killed++
		}
	}
	return killed
}

// reap settles one record; whether it killed the group.
func reap(path string) bool {
	raw, err := os.ReadFile(path)
	if err != nil {
		// unreadable now: the next start reads it again
		return false
	}
	fields := strings.Fields(string(raw))
	group := 0
	if len(fields) == 2 {
		group, err = strconv.Atoi(fields[0])
	}
	if len(fields) != 2 || err != nil || group <= 1 {
		_ = os.Remove(path)
		return false
	}
	start, err := startTime(group)
	switch {
	case err == nil && start != fields[1]:
		_ = os.Remove(path)
		return false
	case err != nil && !errors.Is(err, host.ErrNoProcess):
		return false
	}
	switch err := signal(-group, syscall.SIGKILL); {
	case err == nil:
		_ = os.Remove(path)
		return true
	case errors.Is(err, syscall.ESRCH):
		_ = os.Remove(path)
	}
	return false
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
