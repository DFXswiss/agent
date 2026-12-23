package host

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestTheBusyShareOfCountersThatGrowWrapOrGoBack(t *testing.T) {
	cases := []struct {
		name        string
		before, now CPUTicks
		busy        int
		measurement bool
	}{
		{"grows", CPUTicks{Idle: 100, Total: 200}, CPUTicks{Idle: 150, Total: 300}, 50, true},
		{"wraps", CPUTicks{Idle: 1<<32 - 10, Total: 1<<32 - 20, Wrap: 1 << 32}, CPUTicks{Idle: 30, Total: 80, Wrap: 1 << 32}, 60, true},
		{"goes back", CPUTicks{Idle: 100, Total: 200}, CPUTicks{Idle: 90, Total: 300}, 0, false},
		{"total goes back", CPUTicks{Idle: 100, Total: 200}, CPUTicks{Idle: 100, Total: 100}, 0, false},
		{"did not move", CPUTicks{Idle: 100, Total: 200}, CPUTicks{Idle: 100, Total: 200}, 0, false},
		{"idle above total", CPUTicks{Idle: 0, Total: 0, Wrap: 1 << 32}, CPUTicks{Idle: 50, Total: 10, Wrap: 1 << 32}, 0, false},
	}
	for _, c := range cases {
		busy, ok := BusyPct(c.before, c.now)
		if busy != c.busy || ok != c.measurement {
			t.Errorf("%s: %d %v", c.name, busy, ok)
		}
	}
}

func TestPercentRoundsHalfUpAndClamps(t *testing.T) {
	for _, c := range [][3]uint64{{1, 3, 33}, {1, 2, 50}, {2, 3, 67}, {5, 4, 100}, {1, 0, 0}} {
		if got := Percent(c[0], c[1]); got != int(c[2]) {
			t.Errorf("Percent(%d, %d) = %d", c[0], c[1], got)
		}
	}
}

func TestPrintableBoundsTheCommandName(t *testing.T) {
	cases := [][2]string{
		{"", "?"},
		{"bash", "bash"},
		{"a\x00b\xffc", "a?b?c"},
		{strings.Repeat("x", 20), strings.Repeat("x", 16)},
	}
	for _, c := range cases {
		if got := Printable(c[0]); got != c[1] {
			t.Errorf("%q: %q", c[0], got)
		}
	}
}

func TestTheVolumeTheAllocatedBlocksAndTheOpenFiles(t *testing.T) {
	dir := t.TempDir()
	size, free, err := Volume(dir)
	if err != nil || size == 0 || free > size {
		t.Fatalf("%d %d %v", size, free, err)
	}
	if _, _, err := Volume(filepath.Join(dir, "missing")); err == nil {
		t.Fatal("the volume of a missing path")
	}
	path := filepath.Join(dir, "disk")
	if err := os.WriteFile(path, make([]byte, 1<<20), 0o600); err != nil {
		t.Fatal(err)
	}
	if allocated, err := Allocated(path); err != nil || allocated == 0 {
		t.Fatalf("%d %v", allocated, err)
	}
	if _, err := Allocated(filepath.Join(dir, "missing")); err == nil {
		t.Fatal("the blocks of a missing file")
	}
	if files, err := OpenFiles(); err != nil || files < 3 {
		t.Fatalf("%d %v", files, err)
	}
	if files, err := openFilesIn(t.TempDir()); err != nil || files != 0 {
		t.Fatalf("an empty listing gave %d %v", files, err)
	}
	if _, err := openFilesIn(filepath.Join(dir, "missing")); err == nil {
		t.Fatal("a missing listing")
	}
}
