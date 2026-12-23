package host

// The Mach and libproc calls of the system library, called without cgo the way golang.org/x/sys/unix calls libSystem:
// a dynamic import of the function, an assembly trampoline that jumps to it (mach_darwin_*.s) and the runtime's
// libSystem call path (syscall.syscall6). The launcher imports no directory function this way (L1:
// tests/platform/launcher/test_no_directory_lookup.py reads the imports of the built binary).

import (
	"errors"
	"sync"
	"syscall"
	"unsafe"
)

//go:linkname syscall_syscall6 syscall.syscall6
func syscall_syscall6(fn, a1, a2, a3, a4, a5, a6 uintptr) (r1, r2 uintptr, err syscall.Errno)

var libc_mach_host_self_trampoline_addr uintptr

//go:cgo_import_dynamic libc_mach_host_self mach_host_self "/usr/lib/libSystem.B.dylib"

var libc_host_statistics_trampoline_addr uintptr

//go:cgo_import_dynamic libc_host_statistics host_statistics "/usr/lib/libSystem.B.dylib"

var libc_host_statistics64_trampoline_addr uintptr

//go:cgo_import_dynamic libc_host_statistics64 host_statistics64 "/usr/lib/libSystem.B.dylib"

var libc_proc_pid_rusage_trampoline_addr uintptr

//go:cgo_import_dynamic libc_proc_pid_rusage proc_pid_rusage "/usr/lib/libSystem.B.dylib"

var libc_sysctl_trampoline_addr uintptr

//go:cgo_import_dynamic libc_sysctl sysctl "/usr/lib/libSystem.B.dylib"

const (
	ctlKern      = 1  // CTL_KERN of <sys/sysctl.h>
	kernProc     = 14 // KERN_PROC
	kernProcRUID = 6  // KERN_PROC_RUID: the processes of one real user ID
)

// sysctlMIB is sysctl(2) by a numeric name: the size with a nil buffer, else the bytes it wrote into buffer.
func sysctlMIB(mib []int32, buffer []byte) (int, error) {
	size := uintptr(len(buffer))
	var data uintptr
	if len(buffer) > 0 {
		data = uintptr(unsafe.Pointer(&buffer[0]))
	}
	r, _, errno := syscall_syscall6(libc_sysctl_trampoline_addr, uintptr(unsafe.Pointer(&mib[0])), uintptr(len(mib)),
		data, uintptr(unsafe.Pointer(&size)), 0, 0)
	if int32(r) != 0 {
		return 0, errno
	}
	return int(size), nil
}

// processesOfRUID is the number of processes whose real user ID is uid (sysctl KERN_PROC_RUID): the report's count of
// the launcher account's processes, without reading the whole process table.
func processesOfRUID(uid uint32) (int, error) {
	mib := []int32{ctlKern, kernProc, kernProcRUID, int32(uid)}
	for attempt := 0; attempt < 3; attempt++ {
		size, err := sysctlMIB(mib, nil)
		if err != nil {
			return 0, err
		}
		buffer := make([]byte, size+16*kinfoSize)
		written, err := sysctlMIB(mib, buffer)
		if err == syscall.ENOMEM {
			continue
		}
		if err != nil {
			return 0, err
		}
		return written / kinfoSize, nil
	}
	return 0, syscall.ENOMEM
}

const (
	hostCPULoadInfo  = 3  // HOST_CPU_LOAD_INFO of <mach/host_info.h>
	cpuStateMax      = 4  // CPU_STATE_MAX: user, system, idle, nice
	hostVMInfo64     = 4  // HOST_VM_INFO64
	vmInfo64Count    = 38 // HOST_VM_INFO64_COUNT: sizeof(vm_statistics64_data_t) / sizeof(integer_t)
	rusageInfoV0     = 0  // RUSAGE_INFO_V0 of <sys/resource.h>
	rusageInfoV0Size = 96
	residentOffset   = 64 // rusage_info_v0.ri_resident_size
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

var (
	hostOnce sync.Once
	hostPort uintptr
)

// host is mach_host_self(), taken once: every call adds a reference to the port.
func host() uintptr {
	hostOnce.Do(func() {
		port, _, _ := syscall_syscall6(libc_mach_host_self_trampoline_addr, 0, 0, 0, 0, 0, 0)
		hostPort = port & 0xffffffff
	})
	return hostPort
}

func cpuLoadInfo() ([cpuStateMax]uint32, error) {
	var ticks [cpuStateMax]uint32
	count := uint32(cpuStateMax)
	kr, _, _ := syscall_syscall6(libc_host_statistics_trampoline_addr, host(), hostCPULoadInfo,
		uintptr(unsafe.Pointer(&ticks[0])), uintptr(unsafe.Pointer(&count)), 0, 0)
	if int32(kr) != 0 || count != cpuStateMax {
		return ticks, errors.New("host: host_statistics(HOST_CPU_LOAD_INFO) refused")
	}
	return ticks, nil
}

func vmInfo64() (vmStatistics64, error) {
	var stats vmStatistics64
	count := uint32(vmInfo64Count)
	kr, _, _ := syscall_syscall6(libc_host_statistics64_trampoline_addr, host(), hostVMInfo64,
		uintptr(unsafe.Pointer(&stats)), uintptr(unsafe.Pointer(&count)), 0, 0)
	if int32(kr) != 0 {
		return stats, errors.New("host: host_statistics64(HOST_VM_INFO64) refused")
	}
	return stats, nil
}

func residentSize() (uint64, error) {
	var info [rusageInfoV0Size]byte
	r, _, _ := syscall_syscall6(libc_proc_pid_rusage_trampoline_addr, uintptr(syscall.Getpid()), rusageInfoV0,
		uintptr(unsafe.Pointer(&info[0])), 0, 0, 0)
	if int32(r) != 0 {
		return 0, errors.New("host: proc_pid_rusage refused")
	}
	return *(*uint64)(unsafe.Pointer(&info[residentOffset])), nil
}
