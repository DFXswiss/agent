package identity

import (
	"syscall"
	"unsafe"
)

// savedUID reads the saved user ID with getresuid(2).
func savedUID() int {
	var real, effective, saved uint32
	_, _, errno := syscall.RawSyscall(syscall.SYS_GETRESUID, uintptr(unsafe.Pointer(&real)),
		uintptr(unsafe.Pointer(&effective)), uintptr(unsafe.Pointer(&saved)))
	if errno != 0 {
		return -1
	}
	return int(saved)
}
