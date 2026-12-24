// Package lima runs the pinned limactl, the one program the launcher starts (ADR-2020 L2, L4, D-2020-12).
//
// Every call takes a place of the spawn budget (at most 4 at once, 60 a minute), starts limactl by its absolute path
// with a fixed environment in a process group of its own and has a deadline: at the deadline the whole group is
// killed and the call fails that one order visibly (`deadline`), never the launcher; the next call runs as before.
// The deadline holds from the admission on, through the start and the record of the call; a leader that ends only
// after it is a deadline failure as well. Once a call's leader ended, what it left in its group is ended too, and the
// group's end is confirmed within a bound before its record goes and its place of the budget is given back (settle);
// a call whose group's end is not confirmed when Run returns is an Unsettled error, whose caller keeps what the call
// acts on unavailable until it is. That is safe for `limactl start` only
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
	"github.com/DFXswiss/agent/launcher/internal/whole"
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
	// ErrLingered is a call whose leader ended within its deadline while the end of its group could not be confirmed
	// (settle): a process of the call may still run, so the call did not succeed.
	ErrLingered = errors.New("lima: the call's group was not confirmed gone after its leader ended")

	// errEnded is a call whose deadline ended before it started: nothing was started or killed.
	errEnded = fmt.Errorf("%w: it ended before the call started", ErrDeadline)
	// errUnended is a call killed at its deadline whose leader did not end, or whose group was not confirmed gone,
	// within its bounds.
	errUnended = fmt.Errorf("%w: the call's group did not end after its kill", ErrDeadline)
	// errStalled is a call whose start or record outlasted its deadline: its group was killed as soon as it was known.
	errStalled = fmt.Errorf("%w: the call's start or record outlasted it", ErrDeadline)
)

// startTime and signal are host.StartTime and syscall.Kill, begin is the start of a call's command; endLimit bounds the
// wait for the leader of a killed call and, once a leader ended, the confirmation that its group is gone; probeEvery is
// the pause between two probes of a group. The tests replace them to reach a stalled or failed inspection, a failed
// kill, a group that lives on and a start that returns only after Run gave up on it.
var (
	startTime  = host.StartTime
	signal     = syscall.Kill
	begin      = (*exec.Cmd).Start
	endLimit   = 5 * time.Second
	probeEvery = 50 * time.Millisecond
)

// Failed is a call that ended with an exit code other than 0.
type Failed struct {
	Exit int
	Tail string
}

func (f *Failed) Error() string { return fmt.Sprintf("lima: limactl ended with %d", f.Exit) }

// Unsettled is a call whose group was not confirmed gone when Run returned: a process of it may still run. Settled is
// closed once launch confirmed the group gone (settle); while it is open, the call's record stays for the next launcher
// (Reap) and its place of the budget stays taken, and the caller keeps what the call acts on unavailable (the agent:
// the order's target). The error it wraps is the call's own (ErrDeadline, ErrRecord, ErrLingered or a *Failed).
type Unsettled struct {
	err     error
	Settled <-chan struct{}
}

func (u *Unsettled) Error() string { return u.err.Error() }

func (u *Unsettled) Unwrap() error { return u.err }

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

// String is the output kept, trimmed; "" when empty. It is no result's tail yet: Tail gives every tail its form.
func (t *tail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return strings.TrimSpace(string(t.data))
}

// Tail is the one form of a result's tail (contracts/launcher/objects.json, result tail: 1 to TailMax characters or
// null; the hub stores it as text, which holds no NUL): the composed text - output, error or both - as valid UTF-8,
// every run of invalid bytes and every NUL replaced by "?", trimmed, of its last TailMax characters; nil when nothing
// is left. The agent gives every result's tail this form at one place (agent.failed).
func Tail(text string) *string {
	text = strings.TrimSpace(strings.ReplaceAll(strings.ToValidUTF8(text, "?"), "\x00", "?"))
	for extra := utf8.RuneCountInString(text) - TailMax; extra > 0; extra-- {
		_, size := utf8.DecodeRuneInString(text)
		text = text[size:]
	}
	text = strings.TrimSpace(text)
	if text == "" {
		return nil
	}
	return &text
}

// begun is the start of a call: its group (the ID of its leader), or the error of a start that failed.
type begun struct {
	group int
	err   error
}

// finished is the end of a call's leader with the settle of its group: the error of the leader's wait and whether the
// group is confirmed gone.
type finished struct {
	err  error
	gone bool
}

// Run runs limactl with args within timeout. It returns the tail of the output, and ErrBudget, ErrDeadline or a
// *Failed for a call that did not succeed. The deadline begins before the admission: a call the spacing of a new
// process holds back waits for it within the deadline (spawn.Budget.Wait), a call beyond a bound of the budget is
// refused at once (ErrBudget), and a call whose ctx ended already fails ErrDeadline (errEnded); neither starts anything.
// The deadline then covers the call's whole way: its start and its record, which run beside Run (launch), the run, and
// the end of its group, each wait bounded by endLimit. A leader that ends only after the deadline is a deadline failure.
// Every error of a call whose group was not confirmed gone by the time Run returns is an *Unsettled (settledOr).
func (r *Runner) Run(ctx context.Context, timeout time.Duration, args ...string) (string, error) {
	if timeout <= 0 {
		return "", errEnded
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	release, err := r.Budget.Wait(ctx)
	switch {
	case errors.Is(err, spawn.ErrEnded):
		return "", errEnded
	case err != nil:
		return "", ErrBudget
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
	started, recorded, done := make(chan begun, 1), make(chan error, 1), make(chan finished, 1)
	settled := make(chan struct{})
	go r.launch(ctx, command, release, started, recorded, done, settled)
	start, known := awaitStart(ctx, started)
	switch {
	case !known:
		// the start outlasted the deadline and endLimit: launch ends the group once the start returns
		r.expired()
		return output.String(), settledOr(errStalled, settled)
	case start.err != nil:
		return "", &Failed{Exit: -1, Tail: start.err.Error()}
	}
	group := start.group
	select {
	case recordErr := <-recorded:
		if recordErr != nil {
			// launch ended the group: a call whose record cannot be kept would outlive a launcher that ends meanwhile
			awaitEnd(done)
			return output.String(), settledOr(fmt.Errorf("%w: %w", ErrRecord, recordErr), settled)
		}
	case <-ctx.Done():
		// the record outlasted the deadline: the group is killed now, launch settles it once the record returned
		_ = endGroup(group)
		r.expired()
		return output.String(), settledOr(errStalled, settled)
	}
	select {
	case end := <-done:
		return r.outcome(ctx, end, output, settled)
	case <-ctx.Done():
	}
	// the deadline: the whole group of the call, limactl and every child it started in its group
	_ = endGroup(group)
	r.expired()
	end, ended := awaitEnd(done)
	return output.String(), settledOr(deadlineError(end, ended), settled)
}

// outcome is the result of a call whose leader ended (end) and whose group launch settled. Within the deadline it is
// the leader's own, a failure (ErrLingered) when the group was not confirmed gone; a leader that Run takes only after
// the deadline ended (its select found both ready) ran into it and is a deadline failure.
func (r *Runner) outcome(ctx context.Context, end finished, output *tail, settled chan struct{}) (string, error) {
	if ctx.Err() == nil {
		// the leader ended within the deadline and launch settled its group: whatever it left there is no part of a
		// finished call (Lima's host agent leads a group of its own)
		text, err := r.ended(end.err, output)
		if err == nil && !end.gone {
			err = ErrLingered
		}
		return text, settledOr(err, settled)
	}
	// the leader ended, but only after the deadline: the call ran into it
	r.expired()
	return output.String(), settledOr(deadlineError(end, true), settled)
}

// settledOr is err for a call whose group launch confirmed gone (settled is closed), else err as an *Unsettled; a call
// without an error whose group is confirmed gone stays without one.
func settledOr(err error, settled chan struct{}) error {
	select {
	case <-settled:
		return err
	default:
		return &Unsettled{err: err, Settled: settled}
	}
}

// launch is the way of one admitted call beside Run: it starts limactl, writes the call's record and waits for the
// leader; then it settles the group, and only a group confirmed gone gives the place of the budget back and closes
// settled, also after Run returned; the place and the record of a group whose end is not established stay for the next
// launcher (Reap). It ends the group itself when ctx ended by the time it handed the start to Run - before the record,
// whose inspection or write may stall, so a start that returned only after Run gave up on it (awaitStart) runs on for
// no stall: no receiver is left to end it at its deadline - and again when the record cannot be kept or ctx ended by
// the time the record was written. It reads ctx only after it handed the start to Run, so a call Run gave up on is
// always ended. settled is closed before done is sent, so Run finds it closed for every group launch confirmed gone.
func (r *Runner) launch(ctx context.Context, command *exec.Cmd, release func(), started chan<- begun,
	recorded chan<- error, done chan<- finished, settled chan<- struct{}) {
	if err := begin(command); err != nil {
		// nothing was started: no group to settle
		release()
		close(settled)
		started <- begun{err: err}
		return
	}
	group := command.Process.Pid
	started <- begun{group: group}
	if ctx.Err() != nil {
		// the deadline passed by the hand-over: the group ends before anything that can block
		_ = endGroup(group)
	}
	// the record outlives the launcher, the call's timer does not: the next launcher ends the group (Reap); it is
	// written before the wait could reap the leader, whose start time it holds. A launcher that ends before it is
	// written leaves the call to its own end (an open point before any device is activated)
	record, recordErr := r.record(group)
	recorded <- recordErr
	if recordErr != nil || ctx.Err() != nil {
		_ = endGroup(group)
	}
	err := command.Wait()
	gone := settle(group, record)
	if gone {
		release()
		close(settled)
	}
	done <- finished{err: err, gone: gone}
}

// awaitStart is the start of the call that launch hands over: before the deadline, or once it passed within endLimit
// more; false when the start outlasted that. A start handed over later finds ctx ended (launch) and ends its group.
func awaitStart(ctx context.Context, started <-chan begun) (begun, bool) {
	select {
	case start := <-started:
		return start, true
	case <-ctx.Done():
	}
	timer := time.NewTimer(endLimit)
	defer timer.Stop()
	return lateStart(started, timer.C)
}

// lateStart is a start launch hands over after the deadline: before limit ends, or at the same moment (startNow).
func lateStart(started <-chan begun, limit <-chan time.Time) (begun, bool) {
	select {
	case start := <-started:
		return start, true
	case <-limit:
	}
	return startNow(started)
}

// startNow is a start that was handed over already; false when none waits.
func startNow(started <-chan begun) (begun, bool) {
	select {
	case start := <-started:
		return start, true
	default:
		return begun{}, false
	}
}

// awaitEnd waits for the end of the leader and the settle of its group (launch), at most endLimit for each; false
// when they did not come in that time (a kill that failed). The call's place of the budget stays taken until they came.
func awaitEnd(done <-chan finished) (finished, bool) {
	timer := time.NewTimer(2 * endLimit)
	defer timer.Stop()
	select {
	case end := <-done:
		return end, true
	case <-timer.C:
		return finished{}, false
	}
}

// deadlineError is the error of a call that ran into its deadline: errUnended when its leader did not end or its
// group was not confirmed gone within their bounds.
func deadlineError(end finished, ended bool) error {
	if !ended || !end.gone {
		return errUnended
	}
	return ErrDeadline
}

// expired counts a call that ran into its deadline and takes the evidence snapshot of D-2020-17 (OnDeadline).
func (r *Runner) expired() {
	r.deadlines.Add(1)
	if r.OnDeadline != nil {
		r.OnDeadline()
	}
}

// endGroup kills what is left of the group of a call: nil when the group is gone, also when it was gone before.
func endGroup(group int) error {
	if err := signal(-group, syscall.SIGKILL); err != nil && !errors.Is(err, syscall.ESRCH) {
		return err
	}
	return nil
}

// settle ends what is left of the group of a call whose leader ended and confirms within endLimit that the group is
// gone: the probe kill(-group, 0) answers ESRCH once no process has the group's ID as its group. Only then the call's
// record goes ("" for none); the record of a group whose end cannot be established stays for the next launcher (Reap).
// Whether the group is gone.
func settle(group int, record string) bool {
	limit := time.Now().Add(endLimit)
	for {
		_ = endGroup(group)
		if errors.Is(signal(-group, 0), syscall.ESRCH) {
			if record != "" {
				_ = os.Remove(record)
			}
			return true
		}
		if !time.Now().Before(limit) {
			return false
		}
		time.Sleep(probeEvery)
	}
}

// recordPrefix and recordSuffix name the record of a running call: call-<group>.group, holding the group's ID and
// the start time of its leader.
const (
	recordPrefix = "call-"
	recordSuffix = ".group"
	// maxRecord bounds the read of a record: a group's ID and a start time with their space and line end take far less.
	maxRecord = 128
)

// record writes the record of the running call whose group (and leader) is group, whole or not at all (whole.Write):
// its path, "" without a record directory (no record is kept), and an error when the leader's start time cannot be
// read or the record cannot be written.
func (r *Runner) record(group int) (string, error) {
	if r.Records == "" {
		return "", nil
	}
	start, err := startTime(group)
	if err != nil {
		return "", err
	}
	path := filepath.Join(r.Records, recordPrefix+strconv.Itoa(group)+recordSuffix)
	if err := whole.Write(path, []byte(strconv.Itoa(group)+" "+start+"\n")); err != nil {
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
// group is gone or the kernel accepted its SIGKILL - not seen gone -, or when it is no record of a call; a record whose
// inspection or kill failed stays for the next start. Not yet closed (an open point before any device is activated):
// Reap tells its caller only the count of its kills, and a record names no VM, so the new launcher holds neither a
// place of its budget nor a target for a group it left or signalled; and a call whose launcher ended between
// command.Start and the write of its record has no record at all, so no later launcher finds it.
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

// reap settles one record; whether it killed the group. A record is read within maxRecord (whole.Read): a link, a
// special file or a file beyond the bound is no record of a call and goes like one that names no group; a read that
// failed otherwise leaves it for the next start.
func reap(path string) bool {
	raw, err := whole.Read(path, maxRecord)
	if err != nil && !errors.Is(err, whole.ErrInvalid) {
		// unreadable now: the next start reads it again
		return false
	}
	fields := strings.Fields(string(raw))
	group := 0
	if err == nil && len(fields) == 2 {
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

// tailOf is the composed tail for a result: nil when empty; Tail gives it its form.
func tailOf(text string) *string {
	if text == "" {
		return nil
	}
	return &text
}

// TailOf is the composed tail of an error of Run and its output ("" and nil for none): the tail of a *Failed, the
// output with the error for a group that lived on (ErrLingered), else the output. It is not yet in the contract's form
// (Tail).
func TailOf(err error, text string) *string {
	var failed *Failed
	switch {
	case errors.As(err, &failed):
		return tailOf(failed.Tail)
	case errors.Is(err, ErrLingered):
		return tailOf(strings.TrimSpace(text + " " + ErrLingered.Error()))
	}
	return tailOf(text)
}
