package watchdog

// D-2020-17 (ADR-2020 section 8): a stalled loop writes one snapshot of bounded size, a second stall within the minute
// writes none, also in a new process started after the first one ended, and the snapshot code starts no process and
// calls no directory function.

import (
	"encoding/json"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/logs"
)

func storm(n int) []host.Proc {
	table := make([]host.Proc, 0, n)
	for i := 0; i < n; i++ {
		table = append(table, host.Proc{
			PID: 1000 + i, PPID: 1 + i%7, UID: uint32(500 + i%40), EUID: uint32(500 + i%40),
			Start: time.Unix(1_800_000_000, 0), Command: "worker" + strconv.Itoa(i%3) + "\x01",
		})
	}
	return table
}

func taker(t *testing.T, path string, now *time.Time, table []host.Proc) *Taker {
	t.Helper()
	ring, err := logs.Open(path, 1<<20)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ring.Close() })
	taker := &Taker{
		Log:   ring,
		Table: func() ([]host.Proc, error) { return table, nil },
		Kernel: func() (host.Kernel, error) {
			return host.Kernel{FilesOpen: 10, FilesCeiling: 245760, ProcsCeiling: 8000, ProcsCeilingPerUID: 5333}, nil
		},
		Now: func() time.Time { return *now },
	}
	taker.last = LastSnapshot(ring)
	return taker
}

func TestAStallWritesOneBoundedSnapshotAndASecondWithinTheMinuteNone(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	now := time.Date(2026, 12, 22, 23, 22, 38, 0, time.UTC)
	first := taker(t, path, &now, storm(5000))
	if !first.Take("watchdog") {
		t.Fatal("no snapshot was written")
	}
	evidence := first.Pending()
	if evidence == nil || first.Pending() != evidence {
		t.Fatal("the snapshot must stay pending until a report carried it")
	}
	first.Acknowledge(evidence)
	if first.Pending() != nil {
		t.Fatal("an accepted report did not end the snapshot")
	}
	if evidence.ProcessCount != 5000 || len(evidence.Processes) != MaxProcesses || evidence.Omitted != 5000-MaxProcesses {
		t.Fatalf("counts %d %d %d", evidence.ProcessCount, len(evidence.Processes), evidence.Omitted)
	}
	if len(evidence.PerUser) != MaxGroups || len(evidence.PerParent) != 7 || evidence.PerUser[0].Count < evidence.PerUser[MaxGroups-1].Count {
		t.Fatalf("groups %d %d", len(evidence.PerUser), len(evidence.PerParent))
	}
	for _, proc := range evidence.Processes {
		if proc.Command == "" || len(proc.Command) > 16 || strings.ContainsAny(proc.Command, "\x00\x01") {
			t.Fatalf("command %q", proc.Command)
		}
	}
	line, _ := json.Marshal(evidence)
	if len(line) > logs.MaxRecord {
		t.Fatalf("a snapshot of %d bytes", len(line))
	}
	now = now.Add(59 * time.Second)
	if first.Take("deadline") {
		t.Fatal("a second snapshot within the minute was written")
	}
	// a new process after the first one ended reads the minute from the log
	second := taker(t, path, &now, storm(10))
	if second.Take("watchdog") {
		t.Fatal("a new process wrote a snapshot within the minute of the last one")
	}
	now = now.Add(2 * time.Second)
	if !second.Take("deadline") || second.Pending().Trigger != "deadline" {
		t.Fatal("no snapshot after the minute")
	}
	if second.Taken() != 1 || first.Taken() != 1 {
		t.Fatal("the counters of snapshots are wrong")
	}
}

// restarted is the taker of a new process over the same log, as NewTaker builds it.
func restarted(t *testing.T, path string, now *time.Time) *Taker {
	t.Helper()
	taker := taker(t, path, now, storm(3))
	taker.last, taker.pending = Restore(taker.Log)
	return taker
}

func TestASnapshotNoReportCarriedIsSentAfterARestart(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	now := time.Date(2026, 12, 23, 9, 0, 0, 0, time.UTC)
	first := taker(t, path, &now, storm(4))
	// the watchdog takes its snapshot right before it ends the process: no report carried it
	if !first.Take("watchdog") {
		t.Fatal("no snapshot was written")
	}
	taken := first.Pending().TakenAt
	first.Log.Close()
	now = now.Add(10 * time.Second)
	second := restarted(t, path, &now)
	if second.Pending() == nil || second.Pending().TakenAt != taken || second.Pending().Trigger != "watchdog" {
		t.Fatalf("the unsent snapshot is lost after the restart: %+v", second.Pending())
	}
	if second.Take("deadline") {
		t.Fatal("the restart lifted the minute between two snapshots")
	}
	// a report that failed acknowledges nothing; the accepted one ends it, also for the next restart
	second.Acknowledge(second.Pending())
	second.Log.Close()
	third := restarted(t, path, &now)
	if third.Pending() != nil {
		t.Fatalf("a snapshot a report carried is sent again: %+v", third.Pending())
	}
}

// Two snapshots while the hub accepts no report: the later one never replaces the earlier one, both wait, the older
// goes first and each is acknowledged on its own - in the same process and across restarts.
func TestOutstandingSnapshotsWaitOneByOneAlsoAcrossARestart(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	now := time.Date(2026, 12, 23, 9, 0, 0, 0, time.UTC)
	current := taker(t, path, &now, storm(4))
	current.Take("deadline")
	older := current.Pending()
	now = now.Add(Every)
	if !current.Take("watchdog") {
		t.Fatal("no snapshot after the minute")
	}
	if current.Outstanding() != 2 || current.Pending() != older {
		t.Fatal("a later snapshot replaced an earlier one no accepted report carried")
	}
	current.Acknowledge(nil)
	if current.Outstanding() != 2 {
		t.Fatal("a report without a snapshot ended a pending one")
	}
	// the launcher ends before any report reached the hub
	current.Log.Close()
	again := restarted(t, path, &now)
	if again.Outstanding() != 2 || again.Pending().TakenAt != older.TakenAt || again.Pending().Trigger != "deadline" {
		t.Fatalf("after a restart %d wait, the first %+v", again.Outstanding(), again.Pending())
	}
	first := again.Pending()
	again.Acknowledge(first)
	if again.Outstanding() != 1 || again.Pending().Trigger != "watchdog" {
		t.Fatalf("the acknowledgement of the older snapshot left %d, %+v", again.Outstanding(), again.Pending())
	}
	again.Acknowledge(first)
	if again.Outstanding() != 1 {
		t.Fatal("a second acknowledgement of the older snapshot ended the newer one")
	}
	again.Log.Close()
	third := restarted(t, path, &now)
	if third.Outstanding() != 1 || third.Pending().Trigger != "watchdog" {
		t.Fatalf("after a second restart %d wait, %+v", third.Outstanding(), third.Pending())
	}
	third.Acknowledge(third.Pending())
	third.Log.Close()
	if left := restarted(t, path, &now).Outstanding(); left != 0 {
		t.Fatalf("%d snapshots an accepted report carried wait again", left)
	}
}

// More snapshots than MaxPending while the hub accepts no report: the newest MaxPending wait, oldest first, the older
// ones stay only in the log; a restart restores the same ones.
func TestTheOutstandingSnapshotsAreBounded(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	now := time.Date(2026, 12, 23, 9, 0, 0, 0, time.UTC)
	current := taker(t, path, &now, storm(2))
	var times []string
	for i := 0; i < MaxPending+2; i++ {
		now = now.Add(Every)
		if !current.Take("deadline") {
			t.Fatalf("snapshot %d was not taken", i+1)
		}
		times = append(times, now.UTC().Format(timeLayout))
	}
	if current.Outstanding() != MaxPending || current.Pending().TakenAt != times[2] {
		t.Fatalf("%d wait, the first taken at %s", current.Outstanding(), current.Pending().TakenAt)
	}
	current.Log.Close()
	again := restarted(t, path, &now)
	if again.Outstanding() != MaxPending || again.Pending().TakenAt != times[2] {
		t.Fatalf("after a restart %d wait, the first taken at %s", again.Outstanding(), again.Pending().TakenAt)
	}
}

// Nine snapshots drop the first from the queue; the acknowledgement of the second then makes room, and a restart must
// not bring the dropped first one back: the log is replayed with the queue's eviction before its acknowledgements.
func TestASnapshotTheQueueDroppedNeverReturnsAfterARestart(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	now := time.Date(2026, 12, 23, 9, 0, 0, 0, time.UTC)
	current := taker(t, path, &now, storm(2))
	var times []string
	for i := 0; i < MaxPending+1; i++ {
		now = now.Add(Every)
		if !current.Take("deadline") {
			t.Fatalf("snapshot %d was not taken", i+1)
		}
		times = append(times, now.UTC().Format(timeLayout))
	}
	if current.Pending().TakenAt != times[1] {
		t.Fatalf("the oldest waiting snapshot is %s, not the second", current.Pending().TakenAt)
	}
	current.Acknowledge(current.Pending())
	if current.Outstanding() != MaxPending-1 || current.Pending().TakenAt != times[2] {
		t.Fatalf("%d wait, the first taken at %s", current.Outstanding(), current.Pending().TakenAt)
	}
	current.Log.Close()
	again := restarted(t, path, &now)
	if again.Outstanding() != MaxPending-1 || again.Pending().TakenAt != times[2] {
		t.Fatalf("after a restart %d wait, the first taken at %s", again.Outstanding(), again.Pending().TakenAt)
	}
	for _, waiting := range again.pending {
		if waiting.TakenAt == times[0] || waiting.TakenAt == times[1] {
			t.Fatalf("the snapshot taken at %s returned after the restart", waiting.TakenAt)
		}
	}
}

func TestTheSnapshotMatchesTheContract(t *testing.T) {
	now := time.Date(2026, 12, 22, 23, 22, 38, 123e6, time.UTC)
	evidence := Build(storm(3), host.Kernel{FilesOpen: 1, FilesCeiling: 2, ProcsCeiling: 3, ProcsCeilingPerUID: 4}, "watchdog", now)
	raw, _ := json.Marshal(evidence)
	var fields map[string]any
	_ = json.Unmarshal(raw, &fields)
	want := []string{"taken_at", "trigger", "process_count", "omitted", "processes", "per_user", "per_parent",
		"files_open", "files_ceiling", "procs_ceiling", "procs_ceiling_per_uid"}
	if len(fields) != len(want) {
		t.Fatalf("fields %v", fields)
	}
	for _, name := range want {
		if _, ok := fields[name]; !ok {
			t.Fatalf("missing %s", name)
		}
	}
	if evidence.TakenAt != "2026-12-22T23:22:38.123Z" {
		t.Fatalf("taken_at %s", evidence.TakenAt)
	}
}

// forbidden are the imports and calls the snapshot code may not use: no process start, no directory function.
var forbidden = []string{"os/exec", "os/user", "syscall.ForkExec", "syscall.Exec", "os.StartProcess", "exec.Command",
	"getpwuid", "getpwnam", "getgrgid", "getgrnam", "initgroups", "getlogin", "mbr_"}

func TestTheSnapshotCodeStartsNoProcessAndCallsNoDirectoryFunction(t *testing.T) {
	files := []string{"evidence.go", "../host/host.go", "../host/host_darwin.go", "../host/mach_darwin.go",
		"../host/mach_darwin_arm64.s", "../host/mach_darwin_amd64.s"}
	for _, path := range files {
		raw, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		for _, word := range forbidden {
			if strings.Contains(string(raw), word) {
				t.Errorf("%s names %s", path, word)
			}
		}
		if !strings.HasSuffix(path, ".go") {
			continue
		}
		file, err := parser.ParseFile(token.NewFileSet(), path, raw, parser.ImportsOnly)
		if err != nil {
			t.Fatal(err)
		}
		for _, spec := range file.Imports {
			for _, word := range []string{`"os/exec"`, `"os/user"`, `"net"`} {
				if spec.Path.Value == word {
					t.Errorf("%s imports %s", path, word)
				}
			}
		}
	}
}
