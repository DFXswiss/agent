package host

// The Linux readers, on a synthetic /proc (every branch) and on the real one.

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// tree points procRoot at a new directory with the files of pairs (name, content, name, content, ...).
func tree(t *testing.T, pairs ...string) {
	t.Helper()
	root := t.TempDir()
	for index := 0; index+1 < len(pairs); index += 2 {
		name, text := pairs[index], pairs[index+1]
		path := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	old := procRoot
	procRoot = root
	t.Cleanup(func() { procRoot = old })
}

const stat20 = " S 1 9 9 0 -1 4194560 1 0 0 0 0 0 0 0 20 0 1 0 500 1 1"

func TestTheReadersOfASyntheticProc(t *testing.T) {
	tree(t,
		"meminfo", "MemTotal: 1000 kB\nMemAvailable: 400 kB\nHugePages_Total:\nNoNumber: x kB\n",
		"loadavg", "0.50 0.40 0.30 1/100 42\n",
		"stat", "cpu  10 0 10 70 10 0 0 0 0 0\nbtime 1800000000\n",
		"1/stat", "1 (init (x))"+stat20,
		"1/status", "Name: init\nUid:\t470\t470\t470\t470\n",
		"2/stat", "2 no parenthesis",
		"2/status", "Uid:\t470\t470\n",
		"3/stat", "3 (x)"+stat20,
		"4/stat", "4 (x) S 1 9 9 0 -1 4194560 1 0 0 0 0 0 0 0 20 0 1 0 notanumber 1 1",
		"4/status", "Uid:\t470\t470\n",
		"5/stat", "5 (x)"+stat20,
		"5/status", "Uid:\tx\t470\n",
		"7/stat", "7 (x)"+stat20,
		"7/status", "Uid:\t470\n",
		"8/stat", "8 )x("+stat20,
		"8/status", "Uid:\t471\t471\n",
		"9/status", "Uid:\t471\t471\n",
		"self/status", "VmRSS:\t2048 kB\n",
		"sys/fs/file-nr", "123 0 9000\n",
		"sys/fs/file-max", "9000\n",
		"sys/kernel/pid_max", "",
	)
	if total, err := MemoryBytes(); err != nil || total != 1000*1024 {
		t.Fatalf("%d %v", total, err)
	}
	if used, err := MemoryUsedBytes(); err != nil || used != 600*1024 {
		t.Fatalf("%d %v", used, err)
	}
	if load, err := LoadMilli(); err != nil || load != 500 {
		t.Fatalf("%d %v", load, err)
	}
	if ticks, err := CPU(); err != nil || ticks != (CPUTicks{Idle: 80, Total: 100}) {
		t.Fatalf("%+v %v", ticks, err)
	}
	if boot := bootTime(); !boot.Equal(time.Unix(1800000000, 0)) {
		t.Fatalf("boot %v", boot)
	}
	table, err := Processes()
	if err != nil || len(table) != 1 {
		t.Fatalf("%+v %v", table, err)
	}
	if proc := table[0]; proc.PID != 1 || proc.PPID != 1 || proc.UID != 470 || proc.Command != "init (x)" ||
		!proc.Start.Equal(time.Unix(1800000005, 0)) {
		t.Fatalf("%+v", proc)
	}
	if count, err := ProcessesOf(470); err != nil || count != 3 {
		t.Fatalf("%d %v", count, err)
	}
	if count, err := ProcessesOf(471); err != nil || count != 2 {
		t.Fatalf("%d %v", count, err)
	}
	if start, err := StartTime(1); err != nil || start != "500" {
		t.Fatalf("%q %v", start, err)
	}
	if _, err := StartTime(99); !errors.Is(err, ErrNoProcess) {
		t.Fatalf("a missing process gave %v", err)
	}
	counts, err := KernelCounts()
	if err != nil || counts.FilesOpen != 123 || counts.FilesCeiling != 9000 || counts.ProcsCeiling != 0 {
		t.Fatalf("%+v %v", counts, err)
	}
	if resident, err := OwnResident(); err != nil || resident != 2048*1024 {
		t.Fatalf("%d %v", resident, err)
	}
}

func TestTheReadersRefuseWhatTheyCannotRead(t *testing.T) {
	tree(t,
		"meminfo", "MemTotal: 100 kB\nMemAvailable: 400 kB\n",
		"loadavg", "\n",
		"stat", "intr 1\n",
		"self/status", "Name: x\n",
		"6/stat/x", "",
	)
	if _, err := MemoryUsedBytes(); err == nil {
		t.Fatal("more available than total")
	}
	if _, err := LoadMilli(); err == nil {
		t.Fatal("an empty loadavg")
	}
	if _, err := CPU(); err == nil {
		t.Fatal("a stat without the cpu line")
	}
	if boot := bootTime(); !boot.Equal(time.Unix(0, 0)) {
		t.Fatalf("no btime gave %v", boot)
	}
	if _, err := OwnResident(); err == nil {
		t.Fatal("a status without VmRSS")
	}
	if _, err := StartTime(6); err == nil || errors.Is(err, ErrNoProcess) {
		t.Fatalf("an unreadable stat gave %v", err)
	}
	tree(t, "stat", "cpu 1 2 x 4 5 6\n", "self/status", "VmRSS: x kB\n")
	if _, err := CPU(); err == nil {
		t.Fatal("a counter that is no number")
	}
	if _, err := OwnResident(); err == nil {
		t.Fatal("a VmRSS that is no number")
	}
	tree(t, "stat", "intr 1 2 3 4 5 6\n", "loadavg", "x 0.40 0.30 1/100 42\n", "self/status", "VmRSS:\n")
	if _, err := CPU(); err == nil {
		t.Fatal("a long first line that is no cpu line")
	}
	if _, err := LoadMilli(); err == nil {
		t.Fatal("a load that is no number")
	}
	if _, err := OwnResident(); err == nil {
		t.Fatal("a VmRSS without a value")
	}
	// nothing of the tree is there
	tree(t)
	procRoot = filepath.Join(procRoot, "missing")
	errs := []error{
		second(MemoryBytes()),
		second(MemoryUsedBytes()),
		second(LoadMilli()),
		second(CPU()),
		second(OwnResident()),
		second(Processes()),
		second(ProcessesOf(0)),
	}
	for index, err := range errs {
		if err == nil {
			t.Errorf("reader %d: no error without /proc", index)
		}
	}
}

func second[T any](_ T, err error) error { return err }

func TestTheReadersOfTheRealProc(t *testing.T) {
	if cores, err := Cores(); err != nil || cores < 1 {
		t.Fatalf("%d %v", cores, err)
	}
	if _, err := MemoryUsedBytes(); err != nil {
		t.Fatal(err)
	}
	table, err := Processes()
	if err != nil || len(table) == 0 {
		t.Fatalf("%d %v", len(table), err)
	}
	start, err := StartTime(os.Getpid())
	if err != nil || start == "" {
		t.Fatalf("%q %v", start, err)
	}
	if count, err := ProcessesOf(uint32(os.Getuid())); err != nil || count < 1 {
		t.Fatalf("%d %v", count, err)
	}
}
