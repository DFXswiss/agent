package watchdog

// D-2020-17: when the beat of L7 stops for its limit, before the process ends, and when a limactl call runs into its
// deadline (L4), one snapshot of the machine goes into the log (L9): the process table read with sysctl KERN_PROC_ALL
// (process ID, parent, numeric real and effective user ID, start time and command name, and the counts per user and
// per parent) and the kernel's counts and limits of files and processes. System calls only: no program is started and
// no account is resolved; numeric IDs stay numbers. At most one snapshot a minute and a fixed size each (the largest
// entries first, the rest counted). The minute survives a restart: the newest snapshot's time is read back from the log.
// A snapshot stays pending until a report that carried it was accepted (Acknowledge, which notes `evidence_sent` in the
// log): the outstanding snapshots wait oldest first, a report carries the oldest, and each is acknowledged on its own,
// so a later snapshot never replaces an earlier one that no accepted report carried. At most MaxPending wait; beyond
// them the oldest outstanding one leaves the queue and stays only in the log. After a restart the queue is replayed
// from the log in its order with the same eviction and acknowledgement (Restore), so the same snapshots are pending
// again, oldest first - also the one the watchdog wrote right before it ended the process - and a dropped one never.
// Oldest means taken first: the queue's order is the order of Take, which is the order of the log, never the order of
// the taken_at times; when the wall clock went back between two snapshots, the later-taken one with the earlier time
// waits behind the other, before and after a restart alike. The time of the newest snapshot (the minute of Every) is
// the greatest taken_at of the log, whatever its place.

import (
	"bytes"
	"encoding/json"
	"sort"
	"sync"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/logs"
)

const (
	// Every is the least time between two snapshots.
	Every = time.Minute
	// MaxProcesses and MaxGroups bound one snapshot (contracts/launcher/objects.json evidence).
	MaxProcesses = 200
	MaxGroups    = 32
	// MaxPending bounds the snapshots waiting for an accepted report: at one a minute (Every), eight minutes of a hub
	// that accepts no report.
	MaxPending = 8
	// MaxCount is `$defs/count` of the contract, the bound of every count of a snapshot and of the report's health
	// (the agent's meter keeps to this one constant as well): a larger reading, also a kernel limit such as a
	// kern.maxfiles of 1,048,576, is given at its bound, so no snapshot is outside the contract and none blocks the
	// reports that carry the outstanding ones.
	MaxCount = 1_000_000
	// Event marks a snapshot record in the log.
	Event = "evidence"
	// SentEvent marks the record of a snapshot a report brought to the hub.
	SentEvent  = "evidence_sent"
	timeLayout = "2006-01-02T15:04:05.000Z"
)

// Process is one process of a snapshot.
type Process struct {
	PID     int    `json:"pid"`
	PPID    int    `json:"ppid"`
	UID     uint32 `json:"uid"`
	EUID    uint32 `json:"euid"`
	Started string `json:"started_at"`
	Command string `json:"command"`
}

// Group is the count of the processes of one user or one parent.
type Group struct {
	ID    uint64 `json:"id"`
	Count int    `json:"count"`
}

// Evidence is one snapshot (contracts/launcher/objects.json#/$defs/evidence).
type Evidence struct {
	TakenAt            string    `json:"taken_at"`
	Trigger            string    `json:"trigger"`
	ProcessCount       int       `json:"process_count"`
	Omitted            int       `json:"omitted"`
	Processes          []Process `json:"processes"`
	PerUser            []Group   `json:"per_user"`
	PerParent          []Group   `json:"per_parent"`
	FilesOpen          uint64    `json:"files_open"`
	FilesCeiling       uint64    `json:"files_ceiling"`
	ProcsCeiling       uint64    `json:"procs_ceiling"`
	ProcsCeilingPerUID uint64    `json:"procs_ceiling_per_uid"`
}

// record is the log line of a snapshot.
type record struct {
	Event    string    `json:"event"`
	Evidence *Evidence `json:"evidence"`
}

// Taker takes snapshots.
type Taker struct {
	Log     *logs.Ring
	Table   func() ([]host.Proc, error)
	Kernel  func() (host.Kernel, error)
	Now     func() time.Time
	mu      sync.Mutex
	last    time.Time
	pending []*Evidence // oldest first, at most MaxPending
	taken   uint64
}

// sent is the log line of a snapshot a report brought to the hub.
type sent struct {
	Event   string `json:"event"`
	TakenAt string `json:"taken_at"`
}

// NewTaker is a taker over the real system calls that reads the time of the newest snapshot from the log, and the
// snapshots no report brought to the hub yet as pending.
func NewTaker(log *logs.Ring) *Taker {
	taker := &Taker{Log: log, Table: host.Processes, Kernel: host.KernelCounts, Now: time.Now}
	taker.last, taker.pending = Restore(log)
	return taker
}

// LastSnapshot is the time of the newest snapshot in the log (zero without one).
func LastSnapshot(log *logs.Ring) time.Time {
	newest, _ := Restore(log)
	return newest
}

// Restore reads the snapshots of the log: the time of the newest (zero without one) and the pending queue as the
// running process left it (nil for none); without a log, neither. It replays the log in its order with the queue's
// own rules: a snapshot record enters the queue behind the others and, beyond MaxPending, the oldest leaves it for good
// (Take); an `evidence_sent` record ends the snapshot it names if it is still queued (Acknowledge). So a snapshot the
// queue dropped never returns, also when a later acknowledgement made room.
func Restore(log *logs.Ring) (time.Time, []*Evidence) {
	var newest time.Time
	if log == nil {
		return newest, nil
	}
	var queue []*Evidence
	seen := map[string]bool{}
	records, _ := log.Records()
	for _, line := range records {
		if bytes.HasPrefix(line, []byte(`{"event":"`+SentEvent+`",`)) {
			var found sent
			if json.Unmarshal(line, &found) == nil {
				queue = without(queue, found.TakenAt)
			}
			continue
		}
		if !bytes.HasPrefix(line, []byte(`{"event":"`+Event+`",`)) {
			continue
		}
		var found record
		if json.Unmarshal(line, &found) != nil || found.Evidence == nil {
			continue
		}
		at, err := time.Parse(timeLayout, found.Evidence.TakenAt)
		if err != nil {
			continue
		}
		if at.After(newest) {
			newest = at
		}
		if seen[found.Evidence.TakenAt] {
			continue
		}
		seen[found.Evidence.TakenAt] = true
		queue = append(queue, found.Evidence)
		if len(queue) > MaxPending {
			queue = queue[len(queue)-MaxPending:]
		}
	}
	if len(queue) == 0 {
		return newest, nil
	}
	return newest, queue
}

// without is queue without the snapshot taken at takenAt, in the same order.
func without(queue []*Evidence, takenAt string) []*Evidence {
	kept := make([]*Evidence, 0, len(queue))
	for _, waiting := range queue {
		if waiting.TakenAt != takenAt {
			kept = append(kept, waiting)
		}
	}
	return kept
}

func groups(counts map[uint64]int) []Group {
	list := make([]Group, 0, len(counts))
	for id, count := range counts {
		list = append(list, Group{ID: id, Count: min(count, MaxCount)})
	}
	sort.Slice(list, func(i, j int) bool {
		if list[i].Count != list[j].Count {
			return list[i].Count > list[j].Count
		}
		return list[i].ID < list[j].ID
	})
	if len(list) > MaxGroups {
		list = list[:MaxGroups]
	}
	return list
}

// Build is the bounded snapshot of a process table: the processes of the largest users and parents first.
func Build(table []host.Proc, kernel host.Kernel, trigger string, now time.Time) *Evidence {
	perUser, perParent := map[uint64]int{}, map[uint64]int{}
	for _, proc := range table {
		perUser[uint64(proc.UID)]++
		perParent[uint64(proc.PPID)]++
	}
	sorted := append([]host.Proc{}, table...)
	sort.Slice(sorted, func(i, j int) bool {
		a, b := sorted[i], sorted[j]
		if perParent[uint64(a.PPID)] != perParent[uint64(b.PPID)] {
			return perParent[uint64(a.PPID)] > perParent[uint64(b.PPID)]
		}
		if perUser[uint64(a.UID)] != perUser[uint64(b.UID)] {
			return perUser[uint64(a.UID)] > perUser[uint64(b.UID)]
		}
		return a.PID < b.PID
	})
	kept := sorted
	if len(kept) > MaxProcesses {
		kept = kept[:MaxProcesses]
	}
	processes := make([]Process, 0, len(kept))
	for _, proc := range kept {
		processes = append(processes, Process{
			PID: proc.PID, PPID: proc.PPID, UID: proc.UID, EUID: proc.EUID,
			Started: proc.Start.UTC().Format(timeLayout), Command: host.Printable(proc.Command),
		})
	}
	return &Evidence{
		TakenAt:            now.UTC().Format(timeLayout),
		Trigger:            trigger,
		ProcessCount:       min(len(table), MaxCount),
		Omitted:            min(len(table)-len(kept), MaxCount),
		Processes:          processes,
		PerUser:            groups(perUser),
		PerParent:          groups(perParent),
		FilesOpen:          min(kernel.FilesOpen, MaxCount),
		FilesCeiling:       min(kernel.FilesCeiling, MaxCount),
		ProcsCeiling:       min(kernel.ProcsCeiling, MaxCount),
		ProcsCeilingPerUID: min(kernel.ProcsCeilingPerUID, MaxCount),
	}
}

// Take writes one snapshot with its trigger (`watchdog` or `deadline`) into the log, unless one was taken less than
// Every ago; it reports whether it wrote one.
func (t *Taker) Take(trigger string) bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	now := t.Now()
	if !t.last.IsZero() && now.Sub(t.last) < Every {
		return false
	}
	table, err := t.Table()
	if err != nil {
		table = nil
	}
	kernel, _ := t.Kernel()
	evidence := Build(table, kernel, trigger, now)
	// numbers and printable text only: the marshal cannot fail
	line, _ := json.Marshal(record{Event: Event, Evidence: evidence})
	t.last = now
	if t.Log != nil {
		_ = t.Log.Write(line)
		_ = t.Log.Sync()
	}
	t.pending = append(t.pending, evidence)
	if len(t.pending) > MaxPending {
		t.pending = t.pending[len(t.pending)-MaxPending:]
	}
	t.taken++
	return true
}

// Pending is the oldest snapshot no accepted report carried yet (nil for none), the one the next report carries; it
// stays pending until Acknowledge.
func (t *Taker) Pending() *Evidence {
	t.mu.Lock()
	defer t.mu.Unlock()
	if len(t.pending) == 0 {
		return nil
	}
	return t.pending[0]
}

// Outstanding is the number of snapshots no accepted report carried yet.
func (t *Taker) Outstanding() int {
	t.mu.Lock()
	defer t.mu.Unlock()
	return len(t.pending)
}

// Acknowledge ends the one snapshot a report the hub accepted carried, and notes it in the log; every other snapshot,
// older or newer, stays pending for the next reports.
func (t *Taker) Acknowledge(evidence *Evidence) {
	if evidence == nil {
		return
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	kept := t.pending[:0]
	for _, waiting := range t.pending {
		if waiting != evidence {
			kept = append(kept, waiting)
		}
	}
	t.pending = kept
	if t.Log != nil {
		line, _ := json.Marshal(sent{Event: SentEvent, TakenAt: evidence.TakenAt})
		_ = t.Log.Write(line)
		_ = t.Log.Sync()
	}
}

// Taken is the number of snapshots since the start.
func (t *Taker) Taken() uint64 {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.taken
}
