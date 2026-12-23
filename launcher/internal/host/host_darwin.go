package host

// The raw system calls of macOS; what they return is read in parse.go.

import "syscall"

func sysctlBytes(name string, unit int) ([]byte, error) {
	return readPadded(syscall.Sysctl, name, unit)
}

func sysctlInt(name string) (uint64, error) {
	raw, err := sysctlBytes(name, 4)
	if err != nil {
		return 0, err
	}
	return intOf(name, raw)
}

// Cores is hw.ncpu.
func Cores() (int, error) {
	value, err := sysctlInt("hw.ncpu")
	return int(value), err
}

// MemoryBytes is hw.memsize.
func MemoryBytes() (uint64, error) {
	raw, err := sysctlBytes("hw.memsize", 8)
	if err != nil {
		return 0, err
	}
	return uint64Of("hw.memsize", raw)
}

// LoadMilli is the load average of one minute in thousandths (vm.loadavg).
func LoadMilli() (int64, error) {
	raw, err := sysctlBytes("vm.loadavg", 8)
	if err != nil {
		return 0, err
	}
	return loadMilliOf(raw)
}

// ProcessesOf is the number of processes of one real user ID (sysctl KERN_PROC_RUID), the count of the report.
func ProcessesOf(uid uint32) (int, error) {
	mib := []int32{ctlKern, kernProc, kernProcRUID, int32(uid)}
	return countKinfo(func() (int, error) { return sysctlMIB(mib, nil) }, func(buffer []byte) (int, error) {
		return sysctlMIB(mib, buffer)
	})
}

// Processes is the process table (sysctl kern.proc.all, KERN_PROC_ALL), read only for an evidence snapshot
// (D-2020-17); TableReads counts the reads.
func Processes() ([]Proc, error) {
	TableReads.Add(1)
	raw, err := sysctlBytes("kern.proc.all", kinfoSize)
	if err != nil {
		return nil, err
	}
	return parseProcs(raw), nil
}

// StartTime is the start time of the process pid (sysctl KERN_PROC_PID), as text; ErrNoProcess when there is none.
func StartTime(pid int) (string, error) {
	buffer := make([]byte, kinfoSize)
	written, err := sysctlMIB([]int32{ctlKern, kernProc, kernProcPID, int32(pid)}, buffer)
	if err == syscall.ESRCH {
		return "", ErrNoProcess
	}
	if err != nil {
		return "", err
	}
	return startOfKinfo(buffer[:written])
}

// KernelCounts are kern.num_files, kern.maxfiles, kern.maxproc and kern.maxprocperuid.
func KernelCounts() (Kernel, error) { return kernelCounts(sysctlInt) }

// CPU is host_statistics(HOST_CPU_LOAD_INFO).
func CPU() (CPUTicks, error) {
	ticks, err := cpuLoadInfo()
	if err != nil {
		return CPUTicks{}, err
	}
	return cpuOf(ticks), nil
}

// MemoryUsedBytes is host_statistics64(HOST_VM_INFO64) read by usedBytes.
func MemoryUsedBytes() (uint64, error) {
	stats, err := vmInfo64()
	if err != nil {
		return 0, err
	}
	page, err := sysctlInt("hw.pagesize")
	if err != nil {
		return 0, err
	}
	return usedBytes(stats, page), nil
}

// OwnResident is the launcher's resident memory (proc_pid_rusage, RUSAGE_INFO_V0 ri_resident_size).
func OwnResident() (uint64, error) {
	info, err := rusageInfo()
	if err != nil {
		return 0, err
	}
	return residentOf(info[:])
}
