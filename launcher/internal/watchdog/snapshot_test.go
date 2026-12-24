package watchdog

// A snapshot whose process table or kernel counts cannot be read is still written (with what was read), one without a
// log goes to the report alone, and a log with records that are no snapshot gives no time.

import (
	"errors"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/logs"
)

func TestASnapshotOfUnreadableCountsAndWithoutALogIsStillTaken(t *testing.T) {
	now := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	taker := &Taker{
		Table:  func() ([]host.Proc, error) { return nil, errors.New("sysctl refused") },
		Kernel: func() (host.Kernel, error) { return host.Kernel{}, errors.New("sysctl refused") },
		Now:    func() time.Time { return now },
	}
	if !taker.Take("deadline") {
		t.Fatal("no snapshot")
	}
	evidence := taker.Pending()
	if evidence.ProcessCount != 0 || len(evidence.Processes) != 0 || evidence.FilesCeiling != 0 || evidence.Trigger != "deadline" {
		t.Fatalf("%+v", evidence)
	}
	// a taker without a log ends the snapshot an accepted report carried all the same, with nothing to note
	taker.Acknowledge(evidence)
	if taker.Pending() != nil || taker.Outstanding() != 0 {
		t.Fatal("the acknowledged snapshot of a taker without a log waits on")
	}
}

func TestTheNewestSnapshotOfALogWithOtherRecords(t *testing.T) {
	ring, err := logs.Open(filepath.Join(t.TempDir(), "launcher.log"), 1<<16)
	if err != nil {
		t.Fatal(err)
	}
	defer ring.Close()
	for _, line := range []string{
		`{"event":"start"}`,
		`{"event":"evidence"`,
		`{"event":"evidence","evidence":null}`,
		`{"event":"evidence","evidence":{"taken_at":"noon"}}`,
		`{"event":"evidence","evidence":{"taken_at":"2026-12-23T11:00:00.000Z"}}`,
		`{"event":"evidence","evidence":{"taken_at":"2026-12-23T10:00:00.000Z"}}`,
		// a second record of a snapshot already queued, and records cut after their event, are no further snapshot
		`{"event":"evidence","evidence":{"taken_at":"2026-12-23T11:00:00.000Z"}}`,
		`{"event":"evidence",`,
		`{"event":"evidence_sent",`,
	} {
		ring.Write([]byte(line))
	}
	if got := LastSnapshot(ring); !got.Equal(time.Date(2026, 12, 23, 11, 0, 0, 0, time.UTC)) {
		t.Fatalf("%v", got)
	}
	taker := NewTaker(ring)
	if taker.Table == nil || taker.Kernel == nil || taker.Now == nil || !taker.last.Equal(LastSnapshot(ring)) {
		t.Fatal("a taker over the real system calls reads the newest snapshot of its log")
	}
	// both snapshots no report carried wait in the order they were taken, the order of the log, as the running taker
	// queued them: the clock went back between them, so the 11:00 one, taken first, comes before the 10:00 one, while
	// the newest time above is the greatest of them
	if taker.Outstanding() != 2 || taker.Pending().TakenAt != "2026-12-23T11:00:00.000Z" {
		t.Fatalf("the snapshots no report carried are not pending: %d, %+v", taker.Outstanding(), taker.Pending())
	}
	taker.Acknowledge(taker.Pending())
	if taker.Pending() == nil || taker.Pending().TakenAt != "2026-12-23T10:00:00.000Z" {
		t.Fatalf("the snapshot taken later does not wait after the first one was carried: %+v", taker.Pending())
	}
	if newest, unsent := Restore(nil); !newest.IsZero() || unsent != nil {
		t.Fatal("a launcher without a log restores a snapshot")
	}
}

// A snapshot lists the processes of the largest parents first, among parents of the same size those of the largest
// users, and else by process ID: parents 8 and 5 have two processes each, parent 9 one; user 7 has four, user 6 one.
func TestTheSnapshotOrdersByParentThenUserThenProcess(t *testing.T) {
	table := []host.Proc{
		{PID: 1, PPID: 9, UID: 7},
		{PID: 2, PPID: 8, UID: 7},
		{PID: 3, PPID: 8, UID: 6},
		{PID: 4, PPID: 5, UID: 7},
		{PID: 5, PPID: 5, UID: 7},
	}
	evidence := Build(table, host.Kernel{}, "deadline", time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC))
	var order []int
	for _, proc := range evidence.Processes {
		order = append(order, proc.PID)
	}
	if !slices.Equal(order, []int{2, 4, 5, 3, 1}) {
		t.Fatalf("the snapshot lists the processes as %v", order)
	}
}
