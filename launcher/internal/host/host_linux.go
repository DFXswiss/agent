package host

// The Linux implementation reads /proc. The launcher runs on macOS only; this lets its tests run the same paths on
// the Linux runners of CI.

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func readProc(path string) ([]byte, error) { return os.ReadFile(path) }

func fields(path string) ([]string, error) {
	data, err := readProc(path)
	if err != nil {
		return nil, err
	}
	return strings.Fields(string(data)), nil
}

// Cores is the number of CPUs.
func Cores() (int, error) { return runtime.NumCPU(), nil }

func meminfo() (map[string]uint64, error) {
	data, err := readProc("/proc/meminfo")
	if err != nil {
		return nil, err
	}
	found := map[string]uint64{}
	for _, line := range strings.Split(string(data), "\n") {
		name, rest, ok := strings.Cut(line, ":")
		parts := strings.Fields(rest)
		if ok && len(parts) > 0 {
			if value, err := strconv.ParseUint(parts[0], 10, 64); err == nil {
				found[name] = value * 1024
			}
		}
	}
	return found, nil
}

// MemoryBytes is MemTotal.
func MemoryBytes() (uint64, error) {
	info, err := meminfo()
	if err != nil {
		return 0, err
	}
	return info["MemTotal"], nil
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
	parts, err := fields("/proc/loadavg")
	if err != nil || len(parts) == 0 {
		return 0, errors.New("host: /proc/loadavg unreadable")
	}
	value, err := strconv.ParseFloat(parts[0], 64)
	return int64(value * 1000), err
}

// CPU is the first line of /proc/stat; idle is idle and iowait.
func CPU() (CPUTicks, error) {
	data, err := readProc("/proc/stat")
	if err != nil {
		return CPUTicks{}, err
	}
	line, _, _ := strings.Cut(string(data), "\n")
	parts := strings.Fields(line)
	if len(parts) < 6 || parts[0] != "cpu" {
		return CPUTicks{}, errors.New("host: /proc/stat unreadable")
	}
	var values []uint64
	for _, part := range parts[1:min(len(parts), 9)] {
		value, err := strconv.ParseUint(part, 10, 64)
		if err != nil {
			return CPUTicks{}, err
		}
		values = append(values, value)
	}
	var total uint64
	for _, value := range values {
		total += value
	}
	return CPUTicks{Idle: values[3] + values[4], Total: total}, nil
}

var bootTime = func() time.Time {
	data, _ := readProc("/proc/stat")
	for _, line := range strings.Split(string(data), "\n") {
		if value, ok := strings.CutPrefix(line, "btime "); ok {
			seconds, _ := strconv.ParseInt(strings.TrimSpace(value), 10, 64)
			return time.Unix(seconds, 0).UTC()
		}
	}
	return time.Unix(0, 0).UTC()
}

const clockTicks = 100

func readProcEntry(dir string) (Proc, bool) {
	stat, err := readProc(filepath.Join(dir, "stat"))
	if err != nil {
		return Proc{}, false
	}
	open, close := bytes.IndexByte(stat, '('), bytes.LastIndexByte(stat, ')')
	if open < 0 || close < open {
		return Proc{}, false
	}
	pid, _ := strconv.Atoi(strings.TrimSpace(string(stat[:open])))
	rest := strings.Fields(string(stat[close+1:]))
	if len(rest) < 20 {
		return Proc{}, false
	}
	ppid, _ := strconv.Atoi(rest[1])
	started, _ := strconv.ParseInt(rest[19], 10, 64)
	proc := Proc{
		PID:     pid,
		PPID:    ppid,
		Start:   bootTime().Add(time.Duration(started) * time.Second / clockTicks),
		Command: Printable(string(stat[open+1 : close])),
	}
	status, err := readProc(filepath.Join(dir, "status"))
	if err != nil {
		return Proc{}, false
	}
	for _, line := range strings.Split(string(status), "\n") {
		if value, ok := strings.CutPrefix(line, "Uid:"); ok {
			ids := strings.Fields(value)
			if len(ids) >= 2 {
				real, _ := strconv.ParseUint(ids[0], 10, 32)
				effective, _ := strconv.ParseUint(ids[1], 10, 32)
				proc.UID, proc.EUID = uint32(real), uint32(effective)
			}
		}
	}
	return proc, true
}

// ProcessesOf is the number of processes of one real user ID.
func ProcessesOf(uid uint32) (int, error) {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return 0, err
	}
	found := 0
	for _, entry := range entries {
		if _, err := strconv.Atoi(entry.Name()); err != nil {
			continue
		}
		status, err := readProc(filepath.Join("/proc", entry.Name(), "status"))
		if err != nil {
			continue
		}
		for _, line := range strings.Split(string(status), "\n") {
			if value, ok := strings.CutPrefix(line, "Uid:"); ok {
				if ids := strings.Fields(value); len(ids) > 0 && ids[0] == strconv.FormatUint(uint64(uid), 10) {
					found++
				}
			}
		}
	}
	return found, nil
}

// Processes is the process table of /proc, read only for an evidence snapshot; TableReads counts the reads.
func Processes() ([]Proc, error) {
	TableReads.Add(1)
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return nil, err
	}
	var table []Proc
	for _, entry := range entries {
		if _, err := strconv.Atoi(entry.Name()); err != nil {
			continue
		}
		if proc, ok := readProcEntry(filepath.Join("/proc", entry.Name())); ok {
			table = append(table, proc)
		}
	}
	return table, nil
}

func number(path string) uint64 {
	parts, _ := fields(path)
	if len(parts) == 0 {
		return 0
	}
	value, _ := strconv.ParseUint(parts[0], 10, 64)
	return value
}

// KernelCounts are the open files and their ceiling, the ceiling of processes and the process limit of the account.
func KernelCounts() (Kernel, error) {
	var limit syscall.Rlimit
	_ = syscall.Getrlimit(6, &limit) // RLIMIT_NPROC
	return Kernel{
		FilesOpen:          number("/proc/sys/fs/file-nr"),
		FilesCeiling:       number("/proc/sys/fs/file-max"),
		ProcsCeiling:       number("/proc/sys/kernel/pid_max"),
		ProcsCeilingPerUID: limit.Cur,
	}, nil
}

// OwnResident is VmRSS of /proc/self/status.
func OwnResident() (uint64, error) {
	data, err := readProc("/proc/self/status")
	if err != nil {
		return 0, err
	}
	for _, line := range strings.Split(string(data), "\n") {
		if value, ok := strings.CutPrefix(line, "VmRSS:"); ok {
			parts := strings.Fields(value)
			if len(parts) > 0 {
				kib, err := strconv.ParseUint(parts[0], 10, 64)
				return kib * 1024, err
			}
		}
	}
	return 0, errors.New("host: no VmRSS")
}
