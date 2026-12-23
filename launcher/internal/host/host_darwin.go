package host

import (
	"encoding/binary"
	"errors"
	"syscall"
	"time"
)

// sysctlBytes reads a sysctl as raw bytes of the given size multiple: syscall.Sysctl drops one trailing NUL byte,
// which belongs to the value of a binary sysctl, so the value is padded back.
func sysctlBytes(name string, unit int) ([]byte, error) {
	var last error
	for attempt := 0; attempt < 3; attempt++ {
		value, err := syscall.Sysctl(name)
		if err != nil {
			// the table may grow between the size probe and the read (ENOMEM): read it again
			last = err
			continue
		}
		raw := []byte(value)
		for len(raw)%unit != 0 {
			raw = append(raw, 0)
		}
		return raw, nil
	}
	return nil, last
}

func sysctlUint64(name string) (uint64, error) {
	raw, err := sysctlBytes(name, 8)
	if err != nil {
		return 0, err
	}
	if len(raw) != 8 {
		return 0, errors.New("host: " + name + " is no 64-bit value")
	}
	return binary.LittleEndian.Uint64(raw), nil
}

// sysctlInt reads an integer sysctl of 4 or 8 bytes.
func sysctlInt(name string) (uint64, error) {
	raw, err := sysctlBytes(name, 4)
	if err != nil {
		return 0, err
	}
	switch len(raw) {
	case 4:
		return uint64(binary.LittleEndian.Uint32(raw)), nil
	case 8:
		return binary.LittleEndian.Uint64(raw), nil
	}
	return 0, errors.New("host: " + name + " is no integer")
}

// Cores is hw.ncpu.
func Cores() (int, error) {
	value, err := sysctlInt("hw.ncpu")
	return int(value), err
}

// MemoryBytes is hw.memsize.
func MemoryBytes() (uint64, error) { return sysctlUint64("hw.memsize") }

// LoadMilli is the load average of one minute in thousandths (vm.loadavg: three fixpt_t and the long fscale).
func LoadMilli() (int64, error) {
	raw, err := sysctlBytes("vm.loadavg", 8)
	if err != nil {
		return 0, err
	}
	if len(raw) != 24 {
		return 0, errors.New("host: vm.loadavg has an unknown size")
	}
	load := uint64(binary.LittleEndian.Uint32(raw[0:4]))
	scale := binary.LittleEndian.Uint64(raw[16:24])
	if scale == 0 {
		return 0, errors.New("host: vm.loadavg without a scale")
	}
	return int64(load * 1000 / scale), nil
}

// kinfo_proc of <sys/sysctl.h> on 64-bit macOS: 648 bytes, kp_proc (struct extern_proc) then kp_eproc.
const (
	kinfoSize    = 648
	offStartSec  = 0   // kp_proc.p_un.p_starttime.tv_sec
	offStartUsec = 8   // kp_proc.p_un.p_starttime.tv_usec
	offPID       = 40  // kp_proc.p_pid
	offComm      = 243 // kp_proc.p_comm[MAXCOMLEN+1]
	commSize     = 17
	offRUID      = 392 // kp_eproc.e_pcred.p_ruid
	offEUID      = 420 // kp_eproc.e_ucred.cr_uid
	offPPID      = 560 // kp_eproc.e_ppid
)

func parseProcs(raw []byte) []Proc {
	table := make([]Proc, 0, len(raw)/kinfoSize)
	for at := 0; at+kinfoSize <= len(raw); at += kinfoSize {
		entry := raw[at : at+kinfoSize]
		comm := entry[offComm : offComm+commSize]
		end := 0
		for end < len(comm) && comm[end] != 0 {
			end++
		}
		sec := int64(binary.LittleEndian.Uint64(entry[offStartSec:]))
		usec := int64(int32(binary.LittleEndian.Uint32(entry[offStartUsec:])))
		table = append(table, Proc{
			PID:     int(int32(binary.LittleEndian.Uint32(entry[offPID:]))),
			PPID:    int(int32(binary.LittleEndian.Uint32(entry[offPPID:]))),
			UID:     binary.LittleEndian.Uint32(entry[offRUID:]),
			EUID:    binary.LittleEndian.Uint32(entry[offEUID:]),
			Start:   time.Unix(sec, usec*1000).UTC(),
			Command: Printable(string(comm[:end])),
		})
	}
	return table
}

// ProcessesOf is the number of processes of one real user ID (sysctl KERN_PROC_RUID), the count of the report.
func ProcessesOf(uid uint32) (int, error) { return processesOfRUID(uid) }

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

// KernelCounts are kern.num_files, kern.maxfiles, kern.maxproc and kern.maxprocperuid.
func KernelCounts() (Kernel, error) {
	var values [4]uint64
	for index, name := range []string{"kern.num_files", "kern.maxfiles", "kern.maxproc", "kern.maxprocperuid"} {
		value, err := sysctlInt(name)
		if err != nil {
			return Kernel{}, err
		}
		values[index] = value
	}
	return Kernel{FilesOpen: values[0], FilesCeiling: values[1], ProcsCeiling: values[2], ProcsCeilingPerUID: values[3]}, nil
}

// CPU is host_statistics(HOST_CPU_LOAD_INFO): the tick counters user, system, idle and nice over all cores, 32 bits
// wide, so they wrap.
func CPU() (CPUTicks, error) {
	ticks, err := cpuLoadInfo()
	if err != nil {
		return CPUTicks{}, err
	}
	total := uint64(ticks[0]) + uint64(ticks[1]) + uint64(ticks[2]) + uint64(ticks[3])
	return CPUTicks{Idle: uint64(ticks[2]), Total: total, Wrap: 1 << 32}, nil
}

// MemoryUsedBytes is what macOS counts as used (ADR-953, `vm_stat`): anonymous less purgeable, wired and the pages
// the compressor occupies, from host_statistics64(HOST_VM_INFO64), times the page size.
func MemoryUsedBytes() (uint64, error) {
	stats, err := vmInfo64()
	if err != nil {
		return 0, err
	}
	page, err := sysctlInt("hw.pagesize")
	if err != nil {
		return 0, err
	}
	internal := uint64(stats.internalPageCount)
	purgeable := uint64(stats.purgeableCount)
	if purgeable > internal {
		purgeable = internal
	}
	pages := internal - purgeable + uint64(stats.wireCount) + uint64(stats.compressorPageCount)
	return pages * uint64(page), nil
}

// OwnResident is the launcher's resident memory (proc_pid_rusage, RUSAGE_INFO_V0 ri_resident_size).
func OwnResident() (uint64, error) { return residentSize() }
