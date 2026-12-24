package host

// The reading of every answer of the darwin system calls, on synthetic buffers laid out as macOS lays them out.

import (
	"encoding/binary"
	"errors"
	"strconv"
	"syscall"
	"testing"
	"time"
)

func kinfo(pid, ppid int32, ruid, euid uint32, start time.Time, comm string) []byte {
	entry := make([]byte, kinfoSize)
	binary.LittleEndian.PutUint64(entry[offStartSec:], uint64(start.Unix()))
	binary.LittleEndian.PutUint32(entry[offStartUsec:], uint32(start.Nanosecond()/1000))
	binary.LittleEndian.PutUint32(entry[offPID:], uint32(pid))
	binary.LittleEndian.PutUint32(entry[offPPID:], uint32(ppid))
	binary.LittleEndian.PutUint32(entry[offRUID:], ruid)
	binary.LittleEndian.PutUint32(entry[offEUID:], euid)
	copy(entry[offComm:offComm+commSize], comm)
	return entry
}

func TestTheProcessTableIsReadAtTheOffsetsOfKinfoProc(t *testing.T) {
	start := time.Date(2026, 12, 21, 23, 22, 38, 951000000, time.UTC)
	raw := append(kinfo(3728, 1, 501, 0, start, "bash"), kinfo(77, 3728, 470, 470, start, "limactl\x01longername")...)
	// a trailing partial entry is no process
	raw = append(raw, make([]byte, 100)...)
	table := parseProcs(raw)
	if len(table) != 2 {
		t.Fatalf("%d processes", len(table))
	}
	want := Proc{PID: 3728, PPID: 1, UID: 501, EUID: 0, Start: start, Command: "bash"}
	if table[0] != want {
		t.Fatalf("%+v", table[0])
	}
	if table[1].PID != 77 || table[1].PPID != 3728 || table[1].UID != 470 || table[1].Command != "limactl?longerna" {
		t.Fatalf("%+v", table[1])
	}
	if got, err := startOfKinfo(kinfo(1, 0, 0, 0, start, "x")); err != nil || got != strconv.FormatInt(start.Unix(), 10)+".951000" {
		t.Fatalf("start %q %v", got, err)
	}
	if _, err := startOfKinfo(nil); !errors.Is(err, ErrNoProcess) {
		t.Fatalf("an empty answer gave %v", err)
	}
	if table := parseProcs(nil); len(table) != 0 {
		t.Fatalf("an empty table gave %+v", table)
	}
}

func TestReadPaddedPadsTheDroppedNulAndReadsAgainAfterAFailure(t *testing.T) {
	calls := 0
	read := func(string) (string, error) {
		calls++
		if calls == 1 {
			return "", syscall.ENOMEM
		}
		return "\x00\x40\x00", nil
	}
	raw, err := readPadded(read, "hw.pagesize", 4)
	if err != nil || len(raw) != 4 || calls != 2 {
		t.Fatalf("%v %v %d", raw, err, calls)
	}
	if value, err := intOf("hw.pagesize", raw); err != nil || value != 16384 {
		t.Fatalf("%d %v", value, err)
	}
	failing := func(string) (string, error) { return "", syscall.EINVAL }
	if _, err := readPadded(failing, "x", 4); !errors.Is(err, syscall.EINVAL) {
		t.Fatalf("three failures gave %v", err)
	}
	whole := func(string) (string, error) { return "\x01\x00\x00\x01", nil }
	if got, err := readPadded(whole, "x", 4); err != nil || string(got) != "\x01\x00\x00\x01" {
		t.Fatalf("a whole value gave %v %v", got, err)
	}
}

func TestIntegersOfFourAndEightBytes(t *testing.T) {
	eight := make([]byte, 8)
	binary.LittleEndian.PutUint64(eight, 17179869184)
	if value, err := intOf("hw.memsize", eight); err != nil || value != 17179869184 {
		t.Fatalf("%d %v", value, err)
	}
	if value, err := uint64Of("hw.memsize", eight); err != nil || value != 17179869184 {
		t.Fatalf("%d %v", value, err)
	}
	if _, err := intOf("x", make([]byte, 3)); err == nil {
		t.Fatal("three bytes are no integer")
	}
	if _, err := uint64Of("x", make([]byte, 4)); err == nil {
		t.Fatal("four bytes are no 64-bit value")
	}
}

func TestTheLoadAverageInThousandths(t *testing.T) {
	raw := make([]byte, loadavgSize)
	binary.LittleEndian.PutUint32(raw[0:], 3072) // 1.5 at the scale 2048
	binary.LittleEndian.PutUint64(raw[16:], 2048)
	if load, err := loadMilliOf(raw); err != nil || load != 1500 {
		t.Fatalf("%d %v", load, err)
	}
	if _, err := loadMilliOf(raw[:16]); err == nil {
		t.Fatal("a short loadavg was read")
	}
	binary.LittleEndian.PutUint64(raw[16:], 0)
	if _, err := loadMilliOf(raw); err == nil {
		t.Fatal("a loadavg without a scale was read")
	}
}

func TestTheKernelCountsAndAFailedOne(t *testing.T) {
	values := map[string]uint64{"kern.num_files": 1, "kern.maxfiles": 245760, "kern.maxproc": 8000, "kern.maxprocperuid": 5333}
	counts, err := kernelCounts(func(name string) (uint64, error) { return values[name], nil })
	if err != nil || counts != (Kernel{FilesOpen: 1, FilesCeiling: 245760, ProcsCeiling: 8000, ProcsCeilingPerUID: 5333}) {
		t.Fatalf("%+v %v", counts, err)
	}
	if _, err := kernelCounts(func(string) (uint64, error) { return 0, syscall.EPERM }); err == nil {
		t.Fatal("a failed read gave counts")
	}
}

func TestTheCPUTicksAndTheMemoryInUse(t *testing.T) {
	ticks := cpuOf([cpuStateMax]uint32{10, 20, 60, 10})
	if ticks != (CPUTicks{Idle: 60, Total: 100, Wrap: 1 << 32}) {
		t.Fatalf("%+v", ticks)
	}
	stats := vmStatistics64{internalPageCount: 100, purgeableCount: 10, wireCount: 5, compressorPageCount: 5}
	if used := usedBytes(stats, 16384); used != 100*16384 {
		t.Fatalf("%d", used)
	}
	// more purgeable than anonymous pages count as none anonymous
	stats.purgeableCount = 500
	if used := usedBytes(stats, 16384); used != 10*16384 {
		t.Fatalf("%d", used)
	}
}

func TestTheResidentSize(t *testing.T) {
	info := make([]byte, rusageInfoV0Size)
	binary.LittleEndian.PutUint64(info[residentOffset:], 25<<20)
	if size, err := residentOf(info); err != nil || size != 25<<20 {
		t.Fatalf("%d %v", size, err)
	}
	if _, err := residentOf(info[:64]); err == nil {
		t.Fatal("a short rusage_info was read")
	}
}

func TestCountKinfoReadsAgainWhenTheTableGrew(t *testing.T) {
	reads := 0
	probe := func() (int, error) { return 2 * kinfoSize, nil }
	read := func(buffer []byte) (int, error) {
		reads++
		if len(buffer) != 18*kinfoSize {
			t.Fatalf("a buffer of %d bytes", len(buffer))
		}
		if reads == 1 {
			return 0, syscall.ENOMEM
		}
		return 3 * kinfoSize, nil
	}
	if count, err := countKinfo(probe, read); err != nil || count != 3 || reads != 2 {
		t.Fatalf("%d %v %d", count, err, reads)
	}
	always := func([]byte) (int, error) { return 0, syscall.ENOMEM }
	if _, err := countKinfo(probe, always); !errors.Is(err, syscall.ENOMEM) {
		t.Fatalf("a table that always grew gave %v", err)
	}
	if _, err := countKinfo(func() (int, error) { return 0, syscall.EPERM }, read); !errors.Is(err, syscall.EPERM) {
		t.Fatal("a failed probe")
	}
	if _, err := countKinfo(probe, func([]byte) (int, error) { return 0, syscall.EINVAL }); !errors.Is(err, syscall.EINVAL) {
		t.Fatal("a failed read")
	}
}

func TestTheStartTimeOfAProcStat(t *testing.T) {
	stat := []byte("42 (a (strange) name) S 1 42 42 0 -1 4194560 1 0 0 0 0 0 0 0 20 0 1 0 98765 1 1")
	if start, err := statStart(stat); err != nil || start != "98765" {
		t.Fatalf("%q %v", start, err)
	}
	if _, err := statStart([]byte("42 no parenthesis")); err == nil {
		t.Fatal("a stat without the command")
	}
	if _, err := statStart([]byte("42 (x) S 1")); err == nil {
		t.Fatal("a short stat")
	}
}
