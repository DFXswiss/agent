// Package identity holds the launcher's one change of identity (ADR-2020 L1, L6, D-2020-16).
//
// launchd starts the launcher as root: its job names no UserName, GroupName or InitGroups, because with a UserName
// launchd's xpcproxy resolves the name and calls initgroups before the program runs, a directory lookup. The first
// act of main is Drop: setgroups with an empty list, then setgid and setuid to the fixed numeric IDs compiled into
// the configuration. After it the real, effective and saved IDs are the launcher account's, the supplementary groups
// are empty and the launcher never regains root. No name is resolved anywhere: numeric IDs only, no getpwnam,
// getpwuid, getgrnam, getgrgid, getlogin, initgroups or mbr_* function and no os/user.
//
// No other file of the launcher changes its identity (launcher/internal/identity/drop_test.go checks the source).
package identity

import (
	"errors"
	"fmt"
	"syscall"
)

// ErrRegained is returned when setuid(0) succeeded after the drop: the saved ID was still root.
var ErrRegained = errors.New("identity: setuid(0) succeeded after the drop")

// setgroups, setgid, setuid and getgroups are the system calls of Drop and Verify: syscall.Setgroups, syscall.Setgid,
// syscall.Setuid and syscall.Getgroups, and setuid is also Verify's probe whether root can be regained. Only the tests
// of this package replace them, to reach a failed setgid or setuid after a successful setgroups, a failed getgroups
// and a regained root. drop_test.go checks that this declaration names these defaults and that no Go source of the
// package but its tests assigns, increments, decrements or takes the address of one; unexported, nothing outside the
// package can set them.
var (
	setgroups = syscall.Setgroups
	setgid    = syscall.Setgid
	setuid    = syscall.Setuid
	getgroups = syscall.Getgroups
)

// Drop gives up root for good: setgroups with an empty list, setgid(gid), setuid(uid), then Verify.
func Drop(uid, gid int) error {
	if uid <= 0 || gid <= 0 {
		return fmt.Errorf("identity: the launcher account needs a positive uid and gid, not %d:%d", uid, gid)
	}
	if err := setgroups([]int{}); err != nil {
		return fmt.Errorf("identity: setgroups: %w", err)
	}
	if err := setgid(gid); err != nil {
		return fmt.Errorf("identity: setgid %d: %w", gid, err)
	}
	if err := setuid(uid); err != nil {
		return fmt.Errorf("identity: setuid %d: %w", uid, err)
	}
	return Verify(uid, gid)
}

// Verify checks the state Drop leaves: real and effective IDs are uid and gid, no supplementary group beside gid, and
// setuid(0) fails (so the saved ID is no longer root; macOS has no getresuid).
func Verify(uid, gid int) error {
	if got := [4]int{syscall.Getuid(), syscall.Geteuid(), syscall.Getgid(), syscall.Getegid()}; got != [4]int{uid, uid, gid, gid} {
		return fmt.Errorf("identity: real/effective uid and gid are %v, not %d:%d", got, uid, gid)
	}
	groups, err := getgroups()
	if err != nil {
		return fmt.Errorf("identity: getgroups: %w", err)
	}
	for _, group := range groups {
		// macOS may list the effective group as the first entry of an emptied list
		if group != gid {
			return fmt.Errorf("identity: supplementary group %d left after setgroups", group)
		}
	}
	if err := setuid(0); err == nil {
		return ErrRegained
	}
	return nil
}
