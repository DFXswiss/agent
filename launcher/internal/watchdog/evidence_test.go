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

func TestTheAcknowledgementOfAnOlderReportKeepsANewerSnapshot(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	now := time.Date(2026, 12, 23, 9, 0, 0, 0, time.UTC)
	taker := taker(t, path, &now, storm(4))
	taker.Take("deadline")
	older := taker.Pending()
	// the report with the older snapshot is on its way while a newer snapshot is taken
	now = now.Add(Every)
	if !taker.Take("watchdog") {
		t.Fatal("no snapshot after the minute")
	}
	newer := taker.Pending()
	taker.Acknowledge(older)
	if taker.Pending() != newer {
		t.Fatal("the acknowledgement of an older report dropped the newer snapshot")
	}
	taker.Acknowledge(nil)
	if taker.Pending() != newer {
		t.Fatal("a report without a snapshot ended the pending one")
	}
	taker.Log.Close()
	again := restarted(t, path, &now)
	if again.Pending() == nil || again.Pending().TakenAt != newer.TakenAt {
		t.Fatalf("after a restart the newer snapshot is not pending: %+v", again.Pending())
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
