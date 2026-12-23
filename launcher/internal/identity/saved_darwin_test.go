package identity

import "syscall"

// savedUID: macOS has no getresuid. setuid(2) by root sets the real, effective and saved IDs together, and the test
// proves the saved ID is no longer root by the failing setuid(0) (`RootRegained`), so the real ID stands for it.
func savedUID() int {
	return syscall.Getuid()
}
