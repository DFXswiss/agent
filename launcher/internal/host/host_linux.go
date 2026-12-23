package host

// The Linux implementation reads /proc. The launcher runs on macOS only; this lets its tests run the same paths on
// the Linux runners of CI. procRoot is /proc; host_linux_test.go also reads a synthetic tree.

import (
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
)

var procRoot = "/proc"

func readProc(parts ...string) ([]byte, error) {
	return os.ReadFile(filepath.Join(append([]string{procRoot}, parts...)...))
}

// Cores is the number of CPUs.
func Cores() (int, error) { return runtime.NumCPU(), nil }

func meminfo() (map[string]uint64, error) {
	data, err := readProc("meminfo")
	if err != nil {
		return nil, err
	}
	found := map[string]uint64{}
	for _, line := range strings.Split(string(data), "\n") {
		name, rest, _ := strings.Cut(line, ":")
		parts := strings.Fields(rest)
		if len(parts) == 0 {
			continue
		}
		if value, err := strconv.ParseUint(parts[0], 10, 64); err == nil {
			found[name] = value * 1024
		}
	}
	return found, nil
}

// MemoryBytes is MemTotal.
func MemoryBytes() (uint64, error) {
	info, err := meminfo()
	return info["MemTotal"], err
}

// MemoryUsedBytes is MemTotal less MemAvailable.
func MemoryUsedBytes() (uint64, error) {
	info, err := meminfo()
	if err != nil {
		return 0, err
	}
	if info["MemAvailable"] > info["MemTotal"] {
		return 0, errors.New("host: MemAvailable above MemTotal")
	}
	return info["MemTotal"] - info["MemAvailable"], nil
}

// LoadMilli is the load average of one minute in thousandths.
func LoadMilli() (int64, error) {
	data, err := readProc("loadavg")
	if err != nil {
		return 0, err
	}
	parts := strings.Fields(string(data))
	if len(parts) == 0 {
		return 0, errors.New("host: an empty loadavg")
	}
	value, err := strconv.ParseFloat(parts[0], 64)
	return int64(value * 1000), err
}

// CPU is the first line of /proc/stat; idle is idle and iowait.
func CPU() (CPUTicks, error) {
	data, err := readProc("stat")
	if err != nil {
		return CPUTicks{}, err
	}
	line, _, _ := strings.Cut(string(data), "\n")
	parts := strings.Fields(line)
	if len(parts) < 6 || parts[0] != "cpu" {
		return CPUTicks{}, errors.New("host: no cpu line in stat")
	}
	var ticks CPUTicks
	for index, part := range parts[1:min(len(parts), 9)] {
		value, err := strconv.ParseUint(part, 10, 64)
		if err != nil {
			return CPUTicks{}, err
		}
		ticks.Total += value
		if index == 3 || index == 4 {
			ticks.Idle += value
		}
	}
	return ticks, nil
}

// bootTime is the btime line of /proc/stat (the epoch when it cannot be read).
func bootTime() time.Time {
	data, _ := readProc("stat")
	for _, line := range strings.Split(string(data), "\n") {
		if value, ok := strings.CutPrefix(line, "btime "); ok {
			seconds, _ := strconv.ParseInt(strings.TrimSpace(value), 10, 64)
			return time.Unix(seconds, 0).UTC()
		}
	}
	return time.Unix(0, 0).UTC()
}

const clockTicks = 100

// realUID is the real user ID of a /proc/<pid>/status, and its effective one.
func realUID(status []byte) (uint32, uint32, bool) {
	for _, line := range strings.Split(string(status), "\n") {
		value, ok := strings.CutPrefix(line, "Uid:")
		ids := strings.Fields(value)
		if !ok || len(ids) < 2 {
			continue
		}
		real, errReal := strconv.ParseUint(ids[0], 10, 32)
		effective, errEffective := strconv.ParseUint(ids[1], 10, 32)
		return uint32(real), uint32(effective), errReal == nil && errEffective == nil
	}
	return 0, 0, false
}

func readProcEntry(pid string) (Proc, bool) {
	stat, err := readProc(pid, "stat")
	status, errStatus := readProc(pid, "status")
	open, end := strings.IndexByte(string(stat), '('), strings.LastIndexByte(string(stat), ')')
	if err != nil || errStatus != nil || open < 0 || end < open {
		return Proc{}, false
	}
	started, err := statStart(stat)
	ticks, errTicks := strconv.ParseInt(started, 10, 64)
	rest := strings.Fields(string(stat[end+1:]))
	uid, euid, ok := realUID(status)
	if err != nil || errTicks != nil || !ok {
		return Proc{}, false
	}
	id, _ := strconv.Atoi(pid)
	ppid, _ := strconv.Atoi(rest[1])
	return Proc{
		PID:     id,
		PPID:    ppid,
		UID:     uid,
		EUID:    euid,
		Start:   bootTime().Add(time.Duration(ticks) * time.Second / clockTicks),
		Command: Printable(string(stat[open+1 : end])),
	}, true
}

// pids are the process directories of procRoot.
func pids() ([]string, error) {
	entries, err := os.ReadDir(procRoot)
	if err != nil {
		return nil, err
	}
	var found []string
	for _, entry := range entries {
		if _, err := strconv.Atoi(entry.Name()); err == nil {
			found = append(found, entry.Name())
		}
	}
	return found, nil
}

// StartTime is the start time of the process pid (/proc/<pid>/stat), as text; ErrNoProcess when there is none.
func StartTime(pid int) (string, error) {
	stat, err := readProc(strconv.Itoa(pid), "stat")
	if errors.Is(err, os.ErrNotExist) {
		return "", ErrNoProcess
	}
	if err != nil {
		return "", err
	}
	return statStart(stat)
}

// ProcessesOf is the number of processes of one real user ID.
func ProcessesOf(uid uint32) (int, error) {
	all, err := pids()
	found := 0
	for _, pid := range all {
		status, errStatus := readProc(pid, "status")
		if real, _, ok := realUID(status); errStatus == nil && ok && real == uid {
			found++
		}
	}
	return found, err
}

// Processes is the process table of /proc, read only for an evidence snapshot; TableReads counts the reads.
func Processes() ([]Proc, error) {
	TableReads.Add(1)
	all, err := pids()
	var table []Proc
	for _, pid := range all {
		if proc, ok := readProcEntry(pid); ok {
			table = append(table, proc)
		}
	}
	return table, err
}

// number is the first number of a file of procRoot, 0 when there is none.
func number(parts ...string) uint64 {
	data, _ := readProc(parts...)
	fields := strings.Fields(string(data))
	if len(fields) == 0 {
		return 0
	}
	value, _ := strconv.ParseUint(fields[0], 10, 64)
	return value
}

// KernelCounts are the open files and their ceiling, the ceiling of processes and the process limit of the account.
func KernelCounts() (Kernel, error) {
	var limit syscall.Rlimit
	err := syscall.Getrlimit(6, &limit) // RLIMIT_NPROC
	return Kernel{
		FilesOpen:          number("sys", "fs", "file-nr"),
		FilesCeiling:       number("sys", "fs", "file-max"),
		ProcsCeiling:       number("sys", "kernel", "pid_max"),
		ProcsCeilingPerUID: limit.Cur,
	}, err
}

// OwnResident is VmRSS of /proc/self/status.
func OwnResident() (uint64, error) {
	data, err := readProc("self", "status")
	if err != nil {
		return 0, err
	}
	for _, line := range strings.Split(string(data), "\n") {
		value, ok := strings.CutPrefix(line, "VmRSS:")
		parts := strings.Fields(value)
		if ok && len(parts) > 0 {
			kib, err := strconv.ParseUint(parts[0], 10, 64)
			return kib * 1024, err
		}
	}
	return 0, errors.New("host: no VmRSS")
}
