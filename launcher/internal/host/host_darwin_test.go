package host

// The raw calls of macOS against the machine the test runs on (a darwin build only; the CI of the pull request runs on
// Linux, so these run on a Mac by hand or on a macOS runner once a person allows one): sysctl by name and by number
// agree, the Mach calls host_statistics and host_statistics64 and proc_pid_rusage answer for this process, and
// KERN_PROC_RUID, KERN_PROC_PID and kern.proc.all find this process under its own user ID.

import (
	"encoding/binary"
	"os"
	"testing"
	"time"
)

const (
	ctlHW  = 6 // CTL_HW of <sys/sysctl.h>
	hwNCPU = 3 // HW_NCPU
)

func TestSysctlByNameAndByNumberAgree(t *testing.T) {
	cores, err := Cores()
	if err != nil || cores < 1 {
		t.Fatalf("hw.ncpu %d %v", cores, err)
	}
	buffer := make([]byte, 4)
	written, err := sysctlMIB([]int32{ctlHW, hwNCPU}, buffer)
	if err != nil || written != 4 {
		t.Fatalf("CTL_HW HW_NCPU wrote %d bytes: %v", written, err)
	}
	// macOS runs on little-endian machines only (arm64, amd64)
	if got := int(binary.LittleEndian.Uint32(buffer)); got != cores {
		t.Fatalf("hw.ncpu by name %d, by number %d", cores, got)
	}
	memory, err := MemoryBytes()
	if err != nil || memory < 1<<30 {
		t.Fatalf("hw.memsize %d %v", memory, err)
	}
	if load, err := LoadMilli(); err != nil || load < 0 {
		t.Fatalf("vm.loadavg %d %v", load, err)
	}
	page, err := sysctlInt("hw.pagesize")
	if err != nil || (page != 4096 && page != 16384) {
		t.Fatalf("hw.pagesize %d %v", page, err)
	}
	size, err := sysctlMIB([]int32{ctlKern, kernProc, kernProcPID, int32(os.Getpid())}, nil)
	if err != nil || size < kinfoSize {
		t.Fatalf("the size of KERN_PROC_PID of this process is %d: %v", size, err)
	}
}

func TestTheMachCallsAnswerForThisMachineAndProcess(t *testing.T) {
	before, err := CPU()
	if err != nil {
		t.Fatalf("host_statistics: %v", err)
	}
	busy := 0
	for end := time.Now().Add(300 * time.Millisecond); time.Now().Before(end); {
		busy++
	}
	after, err := CPU()
	if err != nil {
		t.Fatalf("host_statistics: %v", err)
	}
	if share, ok := BusyPct(before, after); !ok || share < 0 || share > 100 || busy == 0 {
		t.Fatalf("the busy share %d %v of %+v and %+v", share, ok, before, after)
	}
	used, err := MemoryUsedBytes()
	total, _ := MemoryBytes()
	if err != nil || used == 0 || used > total {
		t.Fatalf("host_statistics64: %d of %d bytes in use: %v", used, total, err)
	}
	resident, err := OwnResident()
	if err != nil || resident < 1<<20 || resident > total {
		t.Fatalf("proc_pid_rusage: the resident size of this process is %d: %v", resident, err)
	}
}

func TestTheProcessCallsFindThisProcessUnderItsOwnUserID(t *testing.T) {
	uid := uint32(os.Getuid())
	own, err := ProcessesOf(uid)
	if err != nil || own < 1 {
		t.Fatalf("KERN_PROC_RUID of %d counts %d: %v", uid, own, err)
	}
	table, err := Processes()
	if err != nil {
		t.Fatalf("kern.proc.all: %v", err)
	}
	found := false
	for _, proc := range table {
		if proc.PID == os.Getpid() {
			found = proc.UID == uid && proc.PPID == os.Getppid() && !proc.Start.IsZero() && proc.Command != ""
		}
	}
	if !found {
		t.Fatalf("kern.proc.all does not show this process (%d of %d processes)", os.Getpid(), len(table))
	}
	start, err := StartTime(os.Getpid())
	if err != nil || start == "" {
		t.Fatalf("KERN_PROC_PID: %q %v", start, err)
	}
	if again, err := StartTime(os.Getpid()); err != nil || again != start {
		t.Fatalf("the start time of this process changed: %q %q %v", start, again, err)
	}
	// above PID_MAX (99998): no process has it
	if _, err := StartTime(999999); err != ErrNoProcess {
		t.Fatalf("the start time of no process gave %v", err)
	}
	kernel, err := KernelCounts()
	if err != nil || kernel.FilesOpen == 0 || kernel.FilesCeiling == 0 || kernel.ProcsCeiling == 0 ||
		kernel.ProcsCeilingPerUID == 0 {
		t.Fatalf("the kernel counts %+v: %v", kernel, err)
	}
}
