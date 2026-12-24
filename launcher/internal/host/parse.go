package host

// The parsing and arithmetic of the system calls, apart from the calls themselves: the darwin files keep only the raw
// calls (syscall.Sysctl, sysctl(2) by number, host_statistics, host_statistics64, proc_pid_rusage), and everything they
// return is read here, where the Linux CI tests it on synthetic buffers (parse_test.go).

import (
	"bytes"
	"encoding/binary"
	"errors"
	"strconv"
	"strings"
	"syscall"
	"time"
)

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

const (
	cpuStateMax      = 4  // CPU_STATE_MAX: user, system, idle, nice
	cpuStateIdle     = 2  // CPU_STATE_IDLE
	rusageInfoV0Size = 96 // sizeof(struct rusage_info_v0)
	residentOffset   = 64 // rusage_info_v0.ri_resident_size
	loadavgSize      = 24 // struct loadavg: fixpt_t ldavg[3], long fscale
	sysctlAttempts   = 3  // reads of a sysctl that may grow between its size probe and its read
)

// vmStatistics64 is struct vm_statistics64 of <mach/vm_statistics.h> (152 bytes, 8-byte aligned).
type vmStatistics64 struct {
	freeCount                          uint32
	activeCount                        uint32
	inactiveCount                      uint32
	wireCount                          uint32
	zeroFillCount                      uint64
	reactivations                      uint64
	pageins                            uint64
	pageouts                           uint64
	faults                             uint64
	cowFaults                          uint64
	lookups                            uint64
	hits                               uint64
	purges                             uint64
	purgeableCount                     uint32
	speculativeCount                   uint32
	decompressions                     uint64
	compressions                       uint64
	swapins                            uint64
	swapouts                           uint64
	compressorPageCount                uint32
	throttledCount                     uint32
	externalPageCount                  uint32
	internalPageCount                  uint32
	totalUncompressedPagesInCompressor uint64
}

// readPadded reads a sysctl by name as raw bytes of a size multiple of unit: syscall.Sysctl drops one trailing NUL
// byte, which belongs to the value of a binary sysctl, so the value is padded back; a failed read (the table may grow
// between the size probe and the read, ENOMEM) is tried again, at most sysctlAttempts times.
func readPadded(read func(string) (string, error), name string, unit int) ([]byte, error) {
	var last error
	for attempt := 0; attempt < sysctlAttempts; attempt++ {
		value, err := read(name)
		if err != nil {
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

// intOf is an integer sysctl of 4 or 8 bytes.
func intOf(name string, raw []byte) (uint64, error) {
	switch len(raw) {
	case 4:
		return uint64(binary.LittleEndian.Uint32(raw)), nil
	case 8:
		return binary.LittleEndian.Uint64(raw), nil
	}
	return 0, errors.New("host: " + name + " is no integer")
}

// uint64Of is a 64-bit sysctl.
func uint64Of(name string, raw []byte) (uint64, error) {
	if len(raw) != 8 {
		return 0, errors.New("host: " + name + " is no 64-bit value")
	}
	return binary.LittleEndian.Uint64(raw), nil
}

// loadMilliOf is the load average of one minute in thousandths of vm.loadavg.
func loadMilliOf(raw []byte) (int64, error) {
	if len(raw) != loadavgSize {
		return 0, errors.New("host: vm.loadavg has an unknown size")
	}
	load := uint64(binary.LittleEndian.Uint32(raw[0:4]))
	scale := binary.LittleEndian.Uint64(raw[16:24])
	if scale == 0 {
		return 0, errors.New("host: vm.loadavg without a scale")
	}
	return int64(load * 1000 / scale), nil
}

// kernelCounts are kern.num_files, kern.maxfiles, kern.maxproc and kern.maxprocperuid, each read by read.
func kernelCounts(read func(string) (uint64, error)) (Kernel, error) {
	var values [4]uint64
	for index, name := range []string{"kern.num_files", "kern.maxfiles", "kern.maxproc", "kern.maxprocperuid"} {
		value, err := read(name)
		if err != nil {
			return Kernel{}, err
		}
		values[index] = value
	}
	return Kernel{FilesOpen: values[0], FilesCeiling: values[1], ProcsCeiling: values[2], ProcsCeilingPerUID: values[3]}, nil
}

// parseProcs reads an array of kinfo_proc.
func parseProcs(raw []byte) []Proc {
	table := make([]Proc, 0, len(raw)/kinfoSize)
	for at := 0; at+kinfoSize <= len(raw); at += kinfoSize {
		entry := raw[at : at+kinfoSize]
		comm := entry[offComm : offComm+commSize]
		end := 0
		for end < len(comm) && comm[end] != 0 {
			end++
		}
		table = append(table, Proc{
			PID:     int(int32(binary.LittleEndian.Uint32(entry[offPID:]))),
			PPID:    int(int32(binary.LittleEndian.Uint32(entry[offPPID:]))),
			UID:     binary.LittleEndian.Uint32(entry[offRUID:]),
			EUID:    binary.LittleEndian.Uint32(entry[offEUID:]),
			Start:   kinfoStart(entry),
			Command: Printable(string(comm[:end])),
		})
	}
	return table
}

func kinfoStart(entry []byte) time.Time {
	sec := int64(binary.LittleEndian.Uint64(entry[offStartSec:]))
	usec := int64(int32(binary.LittleEndian.Uint32(entry[offStartUsec:])))
	return time.Unix(sec, usec*1000).UTC()
}

// startOfKinfo is the start time of the one process of a KERN_PROC_PID answer, as text; ErrNoProcess for an empty
// answer (the kernel knows no process of that ID).
func startOfKinfo(raw []byte) (string, error) {
	if len(raw) < kinfoSize {
		return "", ErrNoProcess
	}
	start := kinfoStart(raw[:kinfoSize])
	return strconv.FormatInt(start.Unix(), 10) + "." + strconv.Itoa(start.Nanosecond()/1000), nil
}

// statStart is the start time of a process from its /proc/<pid>/stat (field 22, in clock ticks since the boot), as
// text.
func statStart(stat []byte) (string, error) {
	end := bytes.LastIndexByte(stat, ')')
	if end < 0 {
		return "", errors.New("host: no process stat")
	}
	rest := strings.Fields(string(stat[end+1:]))
	if len(rest) < 20 {
		return "", errors.New("host: a short process stat")
	}
	return rest[19], nil
}

// cpuOf are the tick counters of HOST_CPU_LOAD_INFO, 32 bits wide, so they wrap.
func cpuOf(ticks [cpuStateMax]uint32) CPUTicks {
	var total uint64
	for _, tick := range ticks {
		total += uint64(tick)
	}
	return CPUTicks{Idle: uint64(ticks[cpuStateIdle]), Total: total, Wrap: 1 << 32}
}

// usedBytes is what macOS counts as used (ADR-953, `vm_stat`): anonymous less purgeable, wired and the pages the
// compressor occupies, times the page size.
func usedBytes(stats vmStatistics64, page uint64) uint64 {
	internal := uint64(stats.internalPageCount)
	purgeable := uint64(stats.purgeableCount)
	if purgeable > internal {
		purgeable = internal
	}
	return (internal - purgeable + uint64(stats.wireCount) + uint64(stats.compressorPageCount)) * page
}

// residentOf is ri_resident_size of a rusage_info_v0.
func residentOf(info []byte) (uint64, error) {
	if len(info) < rusageInfoV0Size {
		return 0, errors.New("host: a short rusage_info_v0")
	}
	return binary.LittleEndian.Uint64(info[residentOffset:]), nil
}

// countKinfo counts the processes of a sysctl that answers an array of kinfo_proc: probe gives the size, read fills a
// buffer of that size and room for sixteen more and gives what it wrote; a table that grew beyond it (ENOMEM) is read
// again, at most sysctlAttempts times.
func countKinfo(probe func() (int, error), read func([]byte) (int, error)) (int, error) {
	for attempt := 0; attempt < sysctlAttempts; attempt++ {
		size, err := probe()
		if err != nil {
			return 0, err
		}
		written, err := read(make([]byte, size+16*kinfoSize))
		if errors.Is(err, syscall.ENOMEM) {
			continue
		}
		if err != nil {
			return 0, err
		}
		return written / kinfoSize, nil
	}
	return 0, syscall.ENOMEM
}
