"""`agent-runner workvm unquota`: the work VM homes from a volume with an APFS quota to one without (#1855).

Owner order of 2026-12-19: no aggregate disk quota of the work VMs; the hub allocates by the measured free space. A
volume made before (`diskutil apfs addVolume ... -quota`) keeps its quota: diskutil has no supported command that
removes or changes the quota of an existing volume. So its content moves, and the original data is never deleted:

1. `plan` (the default, read-only): the source must be exactly one volume named `accounts.VOLUME_NAME` with a quota,
   mounted at `accounts.HOME_ROOT` by its own UUID (`diskutil info -plist UUID`: a source that is missing, named twice
   or mounted elsewhere - after a reboot `HOME_ROOT` may be the empty directory beneath it - refuses, so an empty
   directory is never copied and taken for the data). It names what the homes hold (allocated bytes, `du -sk -x`: per
   file, so a block a clone shares with another file counts for each, as a copy writes it; never the apparent size,
   which counts the holes of a sparse VM disk), the container's free space, what still uses the homes - `busy`: the
   slot accounts that run a process other than macOS's per-user services (`running`, `pgrep -l -u`), and `open`: the
   processes of any account that hold a file open below the homes (`holders`, `lsof` of the volume's mount point) -,
   a volume or journal left by an earlier run,
   what the copy cannot carry (`scan`: a socket, FIFO or device is `special`, a volume mounted inside the homes is
   `mount`, a name of `SYSTEM_ENTRIES` at the volume root that is no directory of root is `system_entry`; an entry it
   cannot read refuses as `scan`, never skipped), and says
   `none` (no quota: nothing to do), `blocked` with every reason, or `ready`. It names the entries of `SYSTEM_ENTRIES`
   the volume root holds (`skipped`): the operating system keeps them per volume, so they are neither copied nor
   compared, and nothing else is left out.
   The busy test counts what really uses the slots' files, not the account: the per-user services of macOS
   (`PER_USER_SERVICES`: distnoted, cfprefsd, lsd, secd, mdworker_shared) stay in an idle slot's user domain for days
   after its VM stopped (dfx256, 2026-12-21: on all 56 slots, so the plan could never be `ready`). A slot that runs
   anything else - a VM, Lima, an unknown program - is `busy`. Any process that holds a file open below the homes is
   `open`, the per-user services included: it could write into the copy, and it would refuse the swap's unmount after
   the whole copy (only the volume daemons at the root and in their own entries are not, `VOLUME_DAEMONS`). An idle
   service that holds nothing there does not block; one that does is ended by a person (runbook work-vms.md:
   `launchctl bootout user/<uid>` of that idle slot). Ending the user domains here was not chosen: the plan must stay
   read-only, and macOS starts such services again on demand (Spotlight's importer), so a check for an empty domain
   after a bootout could fail at random. An error of either probe is never read as idle: both run through `/bin/sh`,
   which appends their exit code (`_probe`), because the runner answers a program that could not start or ran out of
   time with exit 1 and no output - the same answer as pgrep's and lsof's "none".
2. `run` (root, only when `ready`): it adds the volume `NEW_NAME` without a quota at `STAGE`, checks that exactly that
   new volume hangs there without a quota and holds nothing but directories of root named in `SYSTEM_ENTRIES` (any other
   entry, and any finding of its scan, is `stage`), and copies the homes entry
   by entry (`copy`), never writing a hole as zeros, so the copy needs the allocated bytes of the plan and never the
   apparent size of a disk:
   - a regular file with a hole (`SEEK_HOLE` before its end) by `copyfile(3)` with `COPYFILE_DATA_SPARSE` and without
     `COPYFILE_DATA`, so the copy writes only the source's data ranges and fails rather than fall back to a dense copy;
     a file without a hole with `COPYFILE_DATA`; both with `COPYFILE_METADATA` (ACL, owner, mode, flags, times, extended
     attributes), `COPYFILE_EXCL` (an existing entry is never overwritten) and `COPYFILE_NOFOLLOW`;
   - a further hard link of a file as `link` to its first copy; a symbolic link as `symlink`, a directory as `mkdir`
     (its metadata by `copyfile` with `COPYFILE_METADATA` once everything beneath it is copied);
   - before each file the container must keep its size (allocated bytes; for a file without a hole the larger of those
     and its length) plus `MARGIN_BYTES` free (`statvfs`), else `space`; after it the copy may hold at most
     `SLACK_BYTES` more blocks than its source (`sparse_lost`) and must carry its kind, owner, group, mode, flags,
     modification time and size (`metadata`). Each stops at once, before the next file.
   Then it checks the whole copy against the allocated bytes of the source file by file (`sparse_lost`), compares a
   manifest of both trees entry by entry - each path with its kind, size, mode, owner, group, flags, modification time,
   link target, extended attributes, ACL, hard-link group and, for a regular file, its SHA-256 (`manifest`) -, and
   checks again that the source still serves at `HOME_ROOT` and that nothing uses the homes (`running`, `holders`;
   else `busy`). Any failure stops before the swap (an `OSError` of the copy as
   `copy`): the source still serves, untouched, and the copy stays at `STAGE`.
   Then it writes the journal `JOURNAL` (both UUIDs) and swaps by UUID (`_place`, which renames a volume only while it
   is mounted, as diskutil requires): the source is renamed `OLD_NAME` where it serves and then moved to `KEPT`, the
   copy is renamed `accounts.VOLUME_NAME` at `STAGE` and then moved to `HOME_ROOT`, and the `fstab` entry names it
   (`volume.repair`). Any failure from the journal on - a command, a check of a step or the `fstab` repair - restores
   the source (`restore`) and reports `restored` or, when that fails too, `restore_failed` with the journal kept.
3. `rollback` (root): `restore` from the journal - each step only where the state differs (by UUID, so also from any
   step in between, a volume that hangs nowhere included): the copy renamed `NEW_NAME` where it hangs (mounted at
   `STAGE` first when it hangs nowhere) and moved to `STAGE`; then the source renamed `accounts.VOLUME_NAME` where it
   hangs (mounted at `HOME_ROOT` first when it hangs nowhere) and moved to `HOME_ROOT`; the `fstab` entry names it
   again. Every mount names its mount point (`-mountPoint`), so nothing is ever mounted where macOS would choose. It
   refuses (`busy`, before any rename) while a slot account runs a process other than its per-user services
   (`running`) or while any process holds a file open on either volume where it hangs (`holders`): that file would
   refuse an unmount half-way. Data a work VM wrote after the swap stays on the copy.

Nothing here deletes, erases or reformats a volume. The source stays as `OLD_NAME` until a person removes it with
`diskutil apfs deleteVolume` after checking the copy (runbook work-vms.md). After `run` and `rollback`, `workvm install`
writes the sudoers rule again, which names the serving volume's UUID (`volume.daemon_commands`).

macOS facts (verified = read in the man pages of macOS 27; assumed = not run on a device):
- verified (diskutil(8)): `apfs list -plist`, `info -plist DEVICE`, `apfs addVolume CONTAINER APFS NAME -mountpoint
  PATH`, `rename DEVICE NAME`, `unmount DEVICE`, `mount -mountPoint PATH DEVICE`; a device may be a volume's UUID. No
  verb removes a quota.
- run on macOS 27.3 between two APFS volumes of one disposable disk image (2026-12-21): `ditto` writes the holes of a
  sparse file as zeros (a 32 MiB file of 32 KiB allocated held 32 MiB after it), so it is not used;
  `copyfile(3)` with `COPYFILE_METADATA | COPYFILE_DATA_SPARSE | COPYFILE_EXCL | COPYFILE_NOFOLLOW` kept the same file
  at 32 KiB with its bytes, mode and extended attribute. copyfile.h defines `COPYFILE_DATA_SPARSE` as `1 << 27`, and
  copyfile(3) says that only together with `COPYFILE_DATA` it may fall back to a full copy.
- verified (du(1)): without `-A` du reports the allocated blocks, `-x` stays on one volume; verified (pgrep(1)): exit
  0 when a process matched, 1 when none, 2 and 3 for an error. Assumed from the BSD pgrep(1) and lsof(8) macOS ships
  (documented there, not read on macOS 27 and not run on a device): `pgrep -l` prints `<pid> <name>` per process, the
  name being the kernel's name of the process (not its argument list, which `-f` would print); a path given to lsof
  that is a mount point lists every open file of that file system, as diskutil names it (`MountPoint`, the name of the
  mount table both read); `-F pcn` prints the fields `p`, `c` and `n` one per line, `+c 0` the whole process name, `-w`
  drops warnings, and the exit code is 1 both for an error and for no open file. Another output format refuses
  (`pgrep`, `lsof`) or counts the process as busy; an lsof that took the mount point for a plain directory would find
  only the root itself, so `open` would find nothing - as before it existed - while `busy` and the manifest still
  hold. Measured on dfx256 (2026-12-21, read-only): the per-user services of `PER_USER_SERVICES` on every slot
  account, after the drain, the daemon stop and the stop of the VMs. Verified (lseek(2)): `SEEK_HOLE` finds the first
  hole of a file (its end when it has none); run on macOS 27.3: at offset 0 of an empty file it fails with `ENXIO`, so
  an empty file is never asked.
- run in isolated checks on macOS 27.3 on disposable APFS volumes of disk images only (2026-12-21, never on a device,
  never with a real `fstab` or slot): the copy of a whole tree by `copy`, `scan` and `manifest`
  (`scripts/probes/probe_unquota_copy.py`, all checks held); and `plan`, `migrate` and `rollback` with the real
  diskutil against a temporary home root with an in-memory journal and a simulated `fstab` repair. The first such run
  showed that `diskutil rename` refuses an unmounted volume ("Volume must be mounted"; the automatic restore then
  served the source again), so `_place` renames only mounted volumes; with that, the swap, the rollback by UUID and
  the automatic restore after a failed `fstab` repair held. A volume of an external disk image ignores owners until
  `mount -u -o owners`; the copy then stops safely at `metadata` (a device's volumes are on its internal disk, which
  keeps owners). Not run on a device yet: the migration itself.
- verified read-only on macOS 27.3 (2026-12-19, 12 of 12 volumes): the keys `ContainerReference`, `CapacityFree`,
  `Volumes`, `Name`, `APFSVolumeUUID`, `CapacityQuota` and `CapacityInUse` of `diskutil apfs list -plist`, and
  `VolumeName` and `MountPoint` of `diskutil info -plist` by a volume's UUID (a missing key still refuses:
  `workvm_unquota unreadable`).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import hashlib
import json
import os
import plistlib
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from xml.parsers.expat import ExpatError

from agent_runner.errors import RunnerError
from agent_runner.workvm import accounts, volume

Run = Callable[[Sequence[str], float], object]
Manifest = Mapping[str, tuple[object, ...]]
Entries = Sequence[tuple[str, os.stat_result]]

NEW_NAME = accounts.VOLUME_NAME + "Open"
"""The copy before the swap (and after a rollback)."""
OLD_NAME = accounts.VOLUME_NAME + "Quota"
"""The source after the swap: kept, never deleted here."""
STAGE = accounts.HOME_ROOT + ".open"
KEPT = accounts.HOME_ROOT + ".quota"
JOURNAL = "/var/db/agent-workvm-unquota.json"
"""Both UUIDs, written before the first rename; `rollback` reads it."""
MARGIN_BYTES = 2**30
"""Free space the container keeps beside the copy."""
COPY_TIMEOUT = 12 * 3600.0
"""The longest `du` over the homes may take (hundreds of GiB of VM disks)."""
DU = "/usr/bin/du"
PGREP = "/usr/bin/pgrep"
LSOF = "/usr/sbin/lsof"
SH = "/bin/sh"
EXIT_MARK = "unquota-exit="
PROBE_SCRIPT = "\"$@\"; printf '\\n%s%s\\n' " + EXIT_MARK + ' "$?"'
"""Runs its arguments and appends their exit code as the last line (`_probe`)."""
PER_USER_SERVICES = frozenset({"cfprefsd", "distnoted", "lsd", "mdworker_shared", "secd"})
"""The macOS per-user services that stay in an idle slot account's user domain for days, after the drain, the daemon
stop and the stop of every VM (measured on dfx256, 2026-12-21: on all 56 slots, with 11 VMs running): the preferences,
notification, Launch Services and keychain daemons and Spotlight's importer. Their programs lie on the sealed system
volume, and they act only for a client of the same account, which an idle slot no longer runs (`running` makes sure
none runs). Only `running` leaves them out: one that holds a file open below the homes (secd its keychain) is `open`
(`holders`), since it could write into the copy and would refuse the swap's unmount."""
VOLUME_DAEMONS = frozenset({"fseventsd", "mds", "mds_stores"})
"""The system daemons that keep the volume root and their own entries at it (`SYSTEM_ENTRIES`: `.fseventsd`,
`.Spotlight-V100`) open and let go of them when the volume is unmounted (assumed: they follow DiskArbitration's
unmount; not run on a device). The copy skips those entries."""
CHUNK = 1 << 20
SLACK_BYTES = CHUNK
"""How many more allocated bytes a copied file may hold than its source (block size, metadata): far below a hole of a
VM disk written as zeros."""
SYSTEM_ENTRIES = frozenset(
    {
        ".DocumentRevisions-V100",
        ".fseventsd",
        ".PKInstallSandboxManager",
        ".PKInstallSandboxManager-SystemSoftware",
        ".Spotlight-V100",
        ".TemporaryItems",
        ".Trashes",
    }
)
"""The directories macOS keeps itself at the root of each volume (file system events, Spotlight, trash, versions,
temporary items, installer sandboxes): a fresh volume has its own, so the copy leaves those of both volumes alone."""

# copyfile.h of macOS 27 (copyfile(3)).
COPYFILE_ACL = 1 << 0
COPYFILE_STAT = 1 << 1
COPYFILE_XATTR = 1 << 2
COPYFILE_DATA = 1 << 3
COPYFILE_METADATA = COPYFILE_ACL | COPYFILE_STAT | COPYFILE_XATTR
COPYFILE_EXCL = 1 << 17
COPYFILE_NOFOLLOW = (1 << 18) | (1 << 19)
COPYFILE_DATA_SPARSE = 1 << 27
XATTR_NOFOLLOW = 0x0001
"""sys/xattr.h."""
ACL_TYPE_EXTENDED = 0x00000100
"""sys/acl.h: the one ACL type of macOS."""
UF_COMPRESSED = 0x00000020
"""sys/stat.h: transparent compression, which a copy may or may not keep; the content is compared instead."""


@dataclass(frozen=True)
class Volume:
    name: str
    uuid: str
    quota: int
    """`CapacityQuota` in bytes; 0: none."""
    in_use: int


@dataclass(frozen=True)
class Apfs:
    container: str
    free: int
    volumes: tuple[Volume, ...] = ()

    def named(self, name: str) -> list[Volume]:
        return [found for found in self.volumes if found.name == name]


@dataclass(frozen=True)
class Plan:
    action: str
    """`none`, `blocked` or `ready`."""
    reasons: tuple[str, ...] = ()
    volume: Volume | None = None
    allocated: int = 0
    """The allocated bytes the homes hold (`allocated_bytes`): what the copy needs."""
    free: int = 0
    skipped: tuple[str, ...] = ()
    """The entries of `SYSTEM_ENTRIES` at the root of the homes: neither copied nor compared."""


@dataclass(frozen=True)
class Scan:
    """What `copy` would copy below a root (`scan`)."""

    entries: tuple[tuple[str, os.stat_result], ...] = ()
    """Every entry to copy, by its path relative to the root, parents before their children, with its `lstat`."""
    skipped: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    """`special`, `mount`, `system_entry`: what the copy cannot carry; empty when it can carry everything."""


class Native(Protocol):
    """The calls of the operating system the copy and the manifest need beyond `os` (`Darwin` on a device)."""

    def copyfile(self, source: str, target: str, flags: int) -> None: ...

    def xattrs(self, path: str) -> tuple[tuple[str, str], ...]: ...

    def acl(self, path: str) -> str | None: ...


def _library() -> Any:
    """The C library with `errno` kept for each call (`copyfile`, `listxattr`, `getxattr` and the ACL calls)."""
    return ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)


class Darwin:
    """`Native` of macOS: libSystem's `copyfile`, `listxattr`, `getxattr`, `acl_get_link_np` and `acl_to_text`; each
    never follows a symbolic link, and each failure is an `OSError` with the call's `errno`."""

    def __init__(self, library: Callable[[], Any] = _library) -> None:
        self._library = library
        self._loaded: Any = None

    def _lib(self) -> Any:
        if self._loaded is None:
            lib = self._library()
            # int copyfile(const char *from, const char *to, copyfile_state_t state, copyfile_flags_t flags)
            lib.copyfile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]
            lib.copyfile.restype = ctypes.c_int
            # ssize_t listxattr(const char *path, char *namebuff, size_t size, int options)
            lib.listxattr.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
            lib.listxattr.restype = ctypes.c_ssize_t
            # ssize_t getxattr(const char *path, const char *name, void *value, size_t size, u_int32_t position,
            # int options)
            lib.getxattr.argtypes = [
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_uint32,
                ctypes.c_int,
            ]
            lib.getxattr.restype = ctypes.c_ssize_t
            # acl_t acl_get_link_np(const char *path_p, acl_type_t type)
            lib.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
            lib.acl_get_link_np.restype = ctypes.c_void_p
            # char *acl_to_text(acl_t acl, ssize_t *len_p)
            lib.acl_to_text.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lib.acl_to_text.restype = ctypes.c_void_p
            # int acl_free(void *obj_p)
            lib.acl_free.argtypes = [ctypes.c_void_p]
            lib.acl_free.restype = ctypes.c_int
            self._loaded = lib
        return self._loaded

    @staticmethod
    def _failed(call: str, path: str) -> OSError:
        code = ctypes.get_errno()
        return OSError(code, f"{call}: {os.strerror(code)}", path)

    def copyfile(self, source: str, target: str, flags: int) -> None:
        if self._lib().copyfile(os.fsencode(source), os.fsencode(target), None, flags) != 0:
            raise self._failed("copyfile", source)

    def xattrs(self, path: str) -> tuple[tuple[str, str], ...]:
        """Every extended attribute of `path` with the SHA-256 of its value, sorted by name."""
        lib, encoded = self._lib(), os.fsencode(path)
        size = lib.listxattr(encoded, None, 0, XATTR_NOFOLLOW)
        if size < 0:
            raise self._failed("listxattr", path)
        names = ctypes.create_string_buffer(size)
        size = lib.listxattr(encoded, names, size, XATTR_NOFOLLOW)
        if size < 0:
            raise self._failed("listxattr", path)
        found: list[tuple[str, str]] = []
        for name in names.raw[:size].split(b"\0"):
            if not name:
                continue
            length = lib.getxattr(encoded, name, None, 0, 0, XATTR_NOFOLLOW)
            if length < 0:
                raise self._failed("getxattr", path)
            value = ctypes.create_string_buffer(length)
            length = lib.getxattr(encoded, name, value, length, 0, XATTR_NOFOLLOW)
            if length < 0:
                raise self._failed("getxattr", path)
            found.append((os.fsdecode(name), hashlib.sha256(value.raw[:length]).hexdigest()))
        return tuple(sorted(found))

    def acl(self, path: str) -> str | None:
        """The extended ACL of `path` as text; None when it has none."""
        lib = self._lib()
        ctypes.set_errno(0)
        handle = lib.acl_get_link_np(os.fsencode(path), ACL_TYPE_EXTENDED)
        if not handle:
            if ctypes.get_errno() in (0, errno.ENOENT):  # no ACL
                return None
            raise self._failed("acl_get_link_np", path)
        try:
            text = lib.acl_to_text(handle, None)
            if not text:
                raise self._failed("acl_to_text", path)
            try:
                return ctypes.string_at(text).decode()
            finally:
                lib.acl_free(text)
        finally:
            lib.acl_free(handle)


DARWIN = Darwin()


def free_bytes(path: str) -> int:
    """The bytes the container of `path` has free (`statvfs`: an APFS volume without a quota shares its container)."""
    found = os.statvfs(path)
    return found.f_bavail * found.f_frsize


@dataclass
class Host:
    """What the migration touches (`agent_runner.workvm.cli.Machine` on a device, a fake in the tests)."""

    run: Run
    read_file: Callable[[str], str | None]
    write_file: Callable[[str, str, int], None]
    manifest: Callable[[str], Manifest] = field(default=lambda path: manifest(path, DARWIN))
    repair: Callable[[], object] = field(default=lambda: None)
    allocated: Callable[[str], Mapping[str, int]] = field(default=lambda path: allocated(path))  # noqa: PLW0108
    scan: Callable[[str], Scan] = field(default=lambda path: scan(path))  # noqa: PLW0108 - defined below
    copy: Callable[[str, str, Entries], object] = field(
        default=lambda source, target, entries: copy(source, target, entries, DARWIN, free_bytes)
    )


def _out(result: object) -> tuple[int, str]:
    return int(getattr(result, "returncode", 1)), str(getattr(result, "stdout", ""))


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RunnerError("workvm_unquota", "unreadable")
    return value


def _plist(host: Host, argv: Sequence[str]) -> dict[str, object]:
    code, text = _out(host.run(argv, accounts.COMMAND_TIMEOUT))
    if code != 0:
        raise RunnerError("workvm_unquota", "diskutil")
    try:
        data = plistlib.loads(text.encode())
    except (ValueError, ExpatError):
        raise RunnerError("workvm_unquota", "unreadable") from None
    if not isinstance(data, dict):
        raise RunnerError("workvm_unquota", "unreadable")
    return data


def apfs(host: Host) -> Apfs:
    """The container that holds the volumes of the migration and those volumes (`diskutil apfs list -plist`)."""
    data = _plist(host, [accounts.DISKUTIL, "apfs", "list", "-plist"])
    containers = data.get("Containers")
    if not isinstance(containers, list):
        raise RunnerError("workvm_unquota", "unreadable")
    found: Apfs | None = None
    for container in containers:
        if not isinstance(container, dict) or not isinstance(container.get("Volumes"), list):
            raise RunnerError("workvm_unquota", "unreadable")
        volumes: list[Volume] = []
        for entry in container["Volumes"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("Name"), str):
                raise RunnerError("workvm_unquota", "unreadable")
            if entry["Name"] not in (accounts.VOLUME_NAME, NEW_NAME, OLD_NAME):
                continue
            uuid = entry.get("APFSVolumeUUID")
            if not isinstance(uuid, str) or not uuid:
                raise RunnerError("workvm_unquota", "unreadable")
            volumes.append(
                Volume(entry["Name"], uuid, _int(entry.get("CapacityQuota", 0)), _int(entry.get("CapacityInUse")))
            )
        if volumes:
            if found is not None:
                raise RunnerError("workvm_unquota", "ambiguous")  # the volumes in two containers
            reference = container.get("ContainerReference")
            if not isinstance(reference, str) or not reference:
                raise RunnerError("workvm_unquota", "unreadable")
            found = Apfs(reference, _int(container.get("CapacityFree")), tuple(volumes))
    if found is None:
        raise RunnerError("workvm_volume", "missing")
    return found


def info(host: Host, uuid: str) -> tuple[str, str | None]:
    """The name and the mount point (None: not mounted) of the volume `uuid` (`diskutil info -plist`)."""
    data = _plist(host, [accounts.DISKUTIL, "info", "-plist", uuid])
    name, mount = data.get("VolumeName"), data.get("MountPoint")
    if not isinstance(name, str) or not (mount is None or isinstance(mount, str)):
        raise RunnerError("workvm_unquota", "unreadable")
    return name, (mount or None)


def at(host: Host, uuid: str, path: str) -> bool:
    """The volume `uuid` is mounted at `path` (`/var` and `/private/var` count alike, `volume.same_place`)."""
    mount = info(host, uuid)[1]
    return mount is not None and volume.same_place(mount, path)


def source(host: Host, state: Apfs) -> tuple[Volume, str]:
    """The one volume `accounts.VOLUME_NAME`, mounted at `HOME_ROOT` by its UUID, with that mount point as diskutil
    names it (the name lsof's mount table has, `holders`); else refused."""
    named = state.named(accounts.VOLUME_NAME)
    if not named:
        raise RunnerError("workvm_volume", "missing")
    if len(named) > 1:
        raise RunnerError("workvm_unquota", "ambiguous")
    mount = info(host, named[0].uuid)[1]
    if mount is None or not volume.same_place(mount, accounts.HOME_ROOT):
        raise RunnerError("workvm_unquota", "not_mounted")
    return named[0], mount


def allocated_bytes(host: Host, path: str) -> int:
    """The allocated blocks of everything under `path` (`du -sk -x`, one volume; module docstring, 1)."""
    code, text = _out(host.run([DU, "-sk", "-x", path], COPY_TIMEOUT))
    first = text.split()[0] if text.split() else ""
    if code != 0 or not first.isdigit():
        raise RunnerError("workvm_unquota", "du")
    return int(first) * 1024


def _probe(host: Host, argv: Sequence[str]) -> tuple[int, str, str]:
    """Exit code, stdout and stderr of `argv`, run through `/bin/sh`, which writes the exit code as the last line
    (`PROBE_SCRIPT`). pgrep and lsof answer "none" with exit 1 and no output, and so does the runner's `run_command` for
    a program that could not start or ran out of time: without the last line the answer is an error, never "none"."""
    result = host.run([SH, "-c", PROBE_SCRIPT, "sh", *argv], accounts.COMMAND_TIMEOUT)
    code, text = _out(result)
    lines = text.rstrip("\n").split("\n")
    last = lines[-1]
    if code != 0 or not last.startswith(EXIT_MARK) or not last[len(EXIT_MARK) :].isdigit():
        raise RunnerError("workvm_unquota", argv[0].rsplit("/", 1)[-1])
    return int(last[len(EXIT_MARK) :]), "\n".join(lines[:-1]), str(getattr(result, "stderr", "") or "")


def _label(command: str) -> str:
    """A process name as one word of a reason (a name may hold spaces)."""
    return "".join(char if char.isalnum() or char in "._-" else "_" for char in command) or "_"


def running(host: Host, slot_accounts: Sequence[str]) -> list[str]:
    """The slot accounts that run a process other than macOS's per-user services (`PER_USER_SERVICES`), by the kernel's
    process name (`pgrep -l -u`: 0 with a line `<pid> <name>` per process, 1 with none; any other answer, a line that is
    no such pair and a probe without its exit code are errors, never idle). A slot that runs a VM, Lima or anything
    else unknown is running; a slot whose only processes are those services is not (module docstring, 1)."""
    found: list[str] = []
    for name in slot_accounts:
        code, text, _ = _probe(host, [PGREP, "-l", "-u", name])
        if code == 1 and not text.strip():
            continue
        if code != 0:
            raise RunnerError("workvm_unquota", "pgrep")
        commands: set[str] = set()
        for line in text.splitlines():
            if not line.strip():
                continue
            pid, _, command = line.strip().partition(" ")
            if not pid.isdigit() or not command.strip():
                raise RunnerError("workvm_unquota", "pgrep")
            commands.add(command.strip())
        if not commands:
            raise RunnerError("workvm_unquota", "pgrep")  # exit 0 names at least one process
        if not commands <= PER_USER_SERVICES:
            found.append(name)
    return found


def _own(command: str, name: str, mount: str) -> bool:
    """A volume daemon (`VOLUME_DAEMONS`) holds the volume root itself or an entry below one of macOS's own entries at
    it (`SYSTEM_ENTRIES`); anything else, also any other process at the root (a shell's working directory), is no
    such hold."""
    if command not in VOLUME_DAEMONS:
        return False
    for root in {mount, accounts.HOME_ROOT, "/private" + accounts.HOME_ROOT}:
        if name == root:
            return True
        if name.startswith(root + "/"):
            return name[len(root) + 1 :].split("/", 1)[0] in SYSTEM_ENTRIES
    return False


def holders(host: Host, mount: str) -> list[str]:
    """The names of the processes, of any account, that hold a file open below the homes (module docstring, 1):
    `lsof` of the volume's mount point lists every open file of that file system - a file, a working directory, a
    mapped program. Each of them may write into what is copied, and each would refuse the swap's unmount after the
    whole copy; so the per-user services count here too (an idle one that holds nothing does not). Not counted: a volume
    daemon at the volume root or in its own entries of `SYSTEM_ENTRIES` (`_own`), which the copy skips. lsof answers 1
    both for no open file and for an error, and an error writes to stderr: 1 counts as none only without output on
    either stream."""
    code, text, error = _probe(host, [LSOF, "-nP", "-w", "+c", "0", "-F", "pcn", "--", mount])
    if code == 1 and not text.strip() and not error.strip():
        return []
    if code != 0:
        raise RunnerError("workvm_unquota", "lsof")
    found: set[str] = set()
    command = ""
    for line in text.splitlines():
        tag, value = line[:1], line[1:]
        if tag == "p":
            command = ""
        elif tag == "c":
            command = value
        elif tag == "n" and not _own(command, value, mount):
            found.add(_label(command))
    return sorted(found)


def _flags(info: os.stat_result) -> int:
    """The BSD flags of an entry (macOS; 0 elsewhere) without `UF_COMPRESSED`."""
    return int(getattr(info, "st_flags", 0)) & ~UF_COMPRESSED


def scan(root: str) -> Scan:
    """Every entry below `root` that `copy` copies, parents first (module docstring, 1): directories on the volume of
    `root`, regular files and symbolic links. The root's own entries of `SYSTEM_ENTRIES` are left out and named when
    they are directories of root, else `system_entry`; a socket, FIFO or device is `special`, a directory of another
    volume `mount` - neither is ever left out silently. A directory or entry it cannot read is no omission either: it
    refuses (`scan`)."""
    try:
        return _scan(root)
    except OSError as error:  # `os.walk` would skip an unreadable directory silently: `_raise` makes it an error
        raise RunnerError("workvm_unquota", "scan") from error


def _raise(error: OSError) -> None:
    raise error


def _scan(root: str) -> Scan:
    entries: list[tuple[str, os.stat_result]] = []
    skipped: list[str] = []
    reasons: set[str] = set()
    device = os.lstat(root).st_dev
    for top, dirs, files in os.walk(root, onerror=_raise):
        descend: list[str] = []
        for name in sorted([*dirs, *files]):
            path = os.path.join(top, name)
            info_ = os.lstat(path)
            if top == root and name in SYSTEM_ENTRIES:
                if stat.S_ISDIR(info_.st_mode) and info_.st_uid == 0:
                    skipped.append(name)
                else:
                    reasons.add("system_entry")
            elif stat.S_ISDIR(info_.st_mode):
                if info_.st_dev != device:
                    reasons.add("mount")
                else:
                    entries.append((os.path.relpath(path, root), info_))
                    descend.append(name)
            elif stat.S_ISREG(info_.st_mode) or stat.S_ISLNK(info_.st_mode):
                entries.append((os.path.relpath(path, root), info_))
            else:
                reasons.add("special")
        dirs[:] = descend
    return Scan(tuple(entries), tuple(skipped), tuple(sorted(reasons)))


def manifest(root: str, native: Native) -> dict[str, tuple[object, ...]]:
    """Every entry `scan` finds below `root`: kind, owner, group, mode, flags, modification time, extended attributes
    and ACL, for a symbolic link its target, for a regular file its size, its SHA-256 and its hard-link group (the
    first path of the tree with its inode) - what a copy must reproduce exactly."""
    entries = scan(root).entries
    group: dict[int, str] = {}
    for relative, info_ in entries:
        if stat.S_ISREG(info_.st_mode) and info_.st_nlink > 1:
            group[info_.st_ino] = min(group.get(info_.st_ino, relative), relative)
    found: dict[str, tuple[object, ...]] = {}
    for relative, info_ in entries:
        path = os.path.join(root, relative)
        common = (
            info_.st_uid,
            info_.st_gid,
            stat.S_IMODE(info_.st_mode),
            _flags(info_),
            info_.st_mtime_ns,
            native.xattrs(path),
            native.acl(path),
        )
        if stat.S_ISLNK(info_.st_mode):
            found[relative] = ("link", os.readlink(path), *common)
        elif stat.S_ISDIR(info_.st_mode):
            found[relative] = ("dir", *common)
        else:
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                while chunk := handle.read(CHUNK):
                    digest.update(chunk)
            found[relative] = ("file", info_.st_size, digest.hexdigest(), group.get(info_.st_ino), *common)
    return found


def allocated(root: str) -> dict[str, int]:
    """The allocated bytes of every regular file `scan` finds below `root` (`st_blocks`), by its relative path."""
    return {relative: info_.st_blocks * 512 for relative, info_ in scan(root).entries if stat.S_ISREG(info_.st_mode)}


def inflated(source: Mapping[str, int], copy: Mapping[str, int]) -> list[str]:
    """The copied files that hold more blocks than their source plus `SLACK_BYTES`: a hole written as zeros."""
    return sorted(path for path, size in copy.items() if size > source.get(path, 0) + SLACK_BYTES)


def holed(path: str, size: int) -> bool:
    """`path` has a hole before its end (`SEEK_HOLE`; a file without one answers its end). An empty file has none:
    `SEEK_HOLE` at its end fails with `ENXIO` (macOS 27.3 and Linux), so it is never asked."""
    if size == 0:
        return False
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        return os.lseek(handle, 0, os.SEEK_HOLE) < size
    finally:
        os.close(handle)


def _carried(source: os.stat_result, target: os.stat_result) -> None:
    """The copy has its source's kind, owner, group, mode, flags, modification time and, for a file, size."""

    def facts(info_: os.stat_result) -> tuple[int, ...]:
        size = info_.st_size if stat.S_ISREG(info_.st_mode) else 0
        return (info_.st_mode, info_.st_uid, info_.st_gid, _flags(info_), info_.st_mtime_ns, size)

    if facts(source) != facts(target):
        raise RunnerError("workvm_unquota", "metadata")  # the source still serves, untouched


def copy(source_root: str, target_root: str, entries: Entries, native: Native, free: Callable[[str], int]) -> None:
    """Copy `entries` (`scan` of `source_root`) to `target_root` (module docstring, 2): never a hole as zeros, never
    over an existing entry, each file only while the container keeps its size and `MARGIN_BYTES` free, and each entry
    checked at once. The source is only read."""
    first: dict[int, str] = {}
    dirs: list[tuple[str, str, os.stat_result]] = []
    for relative, info_ in entries:
        source_path, target = os.path.join(source_root, relative), os.path.join(target_root, relative)
        if stat.S_ISDIR(info_.st_mode):
            os.mkdir(target, 0o700)
            dirs.append((source_path, target, info_))
        elif stat.S_ISLNK(info_.st_mode):
            os.symlink(os.readlink(source_path), target)
            native.copyfile(source_path, target, COPYFILE_METADATA | COPYFILE_NOFOLLOW)
            _carried(info_, os.lstat(target))
        elif info_.st_nlink > 1 and info_.st_ino in first:
            os.link(first[info_.st_ino], target, follow_symlinks=False)
        else:
            sparse_ = holed(source_path, info_.st_size)
            size = info_.st_blocks * 512 if sparse_ else max(info_.st_blocks * 512, info_.st_size)
            if free(target_root) < size + MARGIN_BYTES:
                raise RunnerError("workvm_unquota", "space")  # before the file: the container keeps its margin
            data = COPYFILE_DATA_SPARSE if sparse_ else COPYFILE_DATA  # never both: no dense fallback
            native.copyfile(source_path, target, COPYFILE_METADATA | COPYFILE_EXCL | COPYFILE_NOFOLLOW | data)
            copied = os.lstat(target)
            if sparse_ and copied.st_blocks * 512 > info_.st_blocks * 512 + SLACK_BYTES:
                raise RunnerError("workvm_unquota", "sparse_lost")
            _carried(info_, copied)
            first[info_.st_ino] = target
    for source_path, target, info_ in reversed(dirs):  # children first: their copies no longer change the directory
        native.copyfile(source_path, target, COPYFILE_METADATA | COPYFILE_NOFOLLOW)
        _carried(info_, os.lstat(target))


def sparse(host: Host) -> None:
    """No copied file at `STAGE` holds more blocks than its source (module docstring, 2); else `sparse_lost`."""
    if inflated(host.allocated(accounts.HOME_ROOT), host.allocated(STAGE)):
        raise RunnerError("workvm_unquota", "sparse_lost")  # the source still serves, untouched


def plan(host: Host, slot_accounts: Sequence[str]) -> Plan:
    """What `migrate` would do (module docstring, 1), read-only."""
    state = apfs(host)
    serving, mount = source(host, state)
    if serving.quota == 0:
        return Plan("none", volume=serving, free=state.free)
    reasons: list[str] = []
    if state.named(NEW_NAME) or state.named(OLD_NAME) or host.read_file(JOURNAL) is not None:
        reasons.append("leftover")
    slots = running(host, slot_accounts)
    if slots:
        reasons.append("busy:" + ",".join(slots))
    held = holders(host, mount)
    if held:
        reasons.append("open:" + ",".join(held))
    needed = allocated_bytes(host, accounts.HOME_ROOT)
    if state.free < needed + MARGIN_BYTES:
        reasons.append("space")
    found = host.scan(accounts.HOME_ROOT)
    reasons.extend(found.reasons)
    return Plan("blocked" if reasons else "ready", tuple(reasons), serving, needed, state.free, found.skipped)


def _must(host: Host, argv: Sequence[str], timeout: float = accounts.COMMAND_TIMEOUT) -> None:
    if _out(host.run(argv, timeout))[0] != 0:
        raise RunnerError("workvm_unquota", argv[1] if argv[0] == accounts.DISKUTIL else argv[0].rsplit("/", 1)[-1])


def _mount(host: Host, uuid: str, path: str) -> None:
    """The volume `uuid` mounted at `path`, always with `-mountPoint` (never where macOS would choose, `/Volumes`)."""
    _must(host, ["/bin/mkdir", "-p", path])
    _must(host, [accounts.DISKUTIL, "mount", "-mountPoint", path, uuid])


def _place(host: Host, uuid: str, name: str, path: str) -> None:
    """The volume `uuid` named `name` and mounted at `path`, each step only where the state differs (idempotent).

    `diskutil rename` renames only a mounted volume (macOS 27.3: "Volume must be mounted"), so the rename comes first,
    where the volume hangs; one that hangs nowhere (a step of an interrupted swap) is first mounted at `path`, the place
    it is meant for. Then it is moved to `path` when it hangs elsewhere, and every step is read back by UUID."""
    current, mount = info(host, uuid)
    if current != name:
        if mount is None:
            _mount(host, uuid, path)
        _must(host, [accounts.DISKUTIL, "rename", uuid, name])
        current, mount = info(host, uuid)  # a rename may move the mount: read it again
        if current != name:
            raise RunnerError("workvm_unquota", "place")
    if mount is not None and not volume.same_place(mount, path):
        _must(host, [accounts.DISKUTIL, "unmount", uuid])
        mount = None
    if mount is None:
        _mount(host, uuid, path)
    now, where = info(host, uuid)  # each step is checked, never assumed
    if now != name or where is None or not volume.same_place(where, path):
        raise RunnerError("workvm_unquota", "place")


def _swap(host: Host, old_uuid: str, new_uuid: str) -> None:
    """The source renamed while it still serves, then moved to `KEPT`; only then the copy renamed at `STAGE` and moved
    to `HOME_ROOT`: no two volumes ever carry `accounts.VOLUME_NAME`."""
    _place(host, old_uuid, OLD_NAME, KEPT)
    _place(host, new_uuid, accounts.VOLUME_NAME, accounts.HOME_ROOT)
    host.repair()


def restore(host: Host, old_uuid: str, new_uuid: str) -> None:
    """The source serves again (module docstring, 3), from whatever step the swap reached: the copy first gives up
    `accounts.VOLUME_NAME` and `HOME_ROOT` (renamed where it hangs, mounted at `STAGE` when it hangs nowhere), then
    the source takes both back."""
    _place(host, new_uuid, NEW_NAME, STAGE)
    _place(host, old_uuid, accounts.VOLUME_NAME, accounts.HOME_ROOT)
    host.repair()


def migrate(host: Host, slot_accounts: Sequence[str]) -> tuple[Plan, str]:
    """`run` (module docstring, 2): the plan must be `ready`; returns it and the serving volume's new UUID."""
    found = plan(host, slot_accounts)
    if found.action == "none":
        raise RunnerError("workvm_unquota", "none")
    if found.action != "ready":
        raise RunnerError("workvm_unquota", found.reasons[0].split(":", 1)[0])
    assert found.volume is not None
    old_uuid = found.volume.uuid
    state = apfs(host)
    for argv in (
        ["/bin/mkdir", "-p", STAGE],
        [accounts.DISKUTIL, "apfs", "addVolume", state.container, "APFS", NEW_NAME, "-mountpoint", STAGE],
        ["/usr/sbin/chown", "root:wheel", STAGE],
        ["/bin/chmod", "0755", STAGE],
    ):
        _must(host, argv)
    created = apfs(host).named(NEW_NAME)
    if len(created) != 1 or created[0].quota != 0 or not at(host, created[0].uuid, STAGE):
        raise RunnerError("workvm_unquota", "stage")
    new_uuid = created[0].uuid
    stage = host.scan(STAGE)
    if stage.entries or stage.reasons:  # only macOS's own root directories, owned by root: nothing is overwritten
        raise RunnerError("workvm_unquota", "stage")
    homes = host.scan(accounts.HOME_ROOT)
    if homes.reasons:  # changed since the plan
        raise RunnerError("workvm_unquota", homes.reasons[0])
    try:
        host.copy(accounts.HOME_ROOT, STAGE, homes.entries)
    except OSError as error:  # the source still serves, untouched; the copy stays at `STAGE`
        raise RunnerError("workvm_unquota", "copy") from error
    sparse(host)
    if host.manifest(STAGE) != host.manifest(accounts.HOME_ROOT):
        raise RunnerError("workvm_unquota", "verify")  # the source still serves, untouched
    mount = info(host, old_uuid)[1]
    if (
        mount is None
        or not volume.same_place(mount, accounts.HOME_ROOT)
        or running(host, slot_accounts)
        or holders(host, mount)
    ):
        raise RunnerError("workvm_unquota", "busy")  # something changed during the copy: no swap
    host.write_file(JOURNAL, json.dumps({"old": old_uuid, "new": new_uuid}) + "\n", 0o600)
    try:
        _swap(host, old_uuid, new_uuid)
    except Exception as error:
        try:
            restore(host, old_uuid, new_uuid)
        except Exception:
            raise RunnerError("workvm_unquota", "restore_failed") from error
        raise RunnerError("workvm_unquota", "restored") from error
    return found, new_uuid


def journal(host: Host) -> tuple[str, str]:
    """The UUIDs of the last swap (`JOURNAL`)."""
    text = host.read_file(JOURNAL)
    if text is None:
        raise RunnerError("workvm_unquota", "nothing_to_roll_back")
    try:
        data = json.loads(text)
    except ValueError:
        raise RunnerError("workvm_unquota", "unreadable") from None
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in ("old", "new")):
        raise RunnerError("workvm_unquota", "unreadable")
    return str(data["old"]), str(data["new"])


def rollback(host: Host, slot_accounts: Sequence[str]) -> str:
    """`rollback` (module docstring, 3); returns the serving volume's UUID."""
    old_uuid, new_uuid = journal(host)
    if running(host, slot_accounts):
        raise RunnerError("workvm_unquota", "busy")
    for uuid in (old_uuid, new_uuid):  # an open file refuses the unmount of `restore` after its first rename
        mount = info(host, uuid)[1]
        if mount is not None and holders(host, mount):
            raise RunnerError("workvm_unquota", "busy")
    restore(host, old_uuid, new_uuid)
    return old_uuid
