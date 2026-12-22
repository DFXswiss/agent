"""Slot accounts of the work VMs (docs/platform/spec/13-work-vm.md section 6.1, ADR-059).

Pure builders of what `agent-runner workvm install` (root) runs: the number of slot accounts (`slot_count`: the RAM
decides), the slot account names and SSH ports, the `dscl`
commands of the group and the accounts, their homes on the APFS volume `AgentWorkVM`, the `limactl` wrapper and the
sudoers rule that lets the runner account run only that wrapper as a slot account. Commands that read the machine
take an injected `run(argv, timeout) -> CompletedProcess` (legacy injection style, 07-testing.md section 1).

The runner never passes an environment through sudo: the root-owned wrapper `WRAPPER_PATH` refuses every effective
user but the slot accounts, clears the environment itself (`env -i`) and sets `HOME`, `LIMA_HOME` and `PATH` from its
own fixed values, so the sudoers rule needs no wildcard in environment arguments (`HOME=*` would let the runner
choose any home, including another slot's Lima home). This replaces the `sudo ... /usr/bin/env -i HOME=...` command
line of spec section 6.1 by `sudo -n -u <account> WRAPPER limactl-args...` (open point for the spec).

macOS facts (verified = read in the man pages of macOS 27 on the build device; assumed = not run):
- verified (diskutil(8)): `diskutil apfs addVolume CONTAINER APFS NAME -mountpoint PATH`; a custom mount point must
  already exist and needs root. Without `-quota` the volume shares the whole container (owner order of 2026-12-19,
  #1855: no aggregate disk quota; the hub allocates by the measured free space). diskutil has no command that removes
  the quota of an existing volume: `agent_runner.workvm.unquota` moves such a volume's content to a new one.
- verified (`diskutil info -plist /`): the key `APFSContainerReference` names the boot volume's container.
- verified (visudo(8)): `visudo -c -f -` checks a sudoers text read from standard input.
- assumed: the `dscl . -create` attribute names (`UserShell`, `RealName`, `UniqueID`, `PrimaryGroupID`,
  `NFSHomeDirectory`, `IsHidden`, `Password`) of the local directory node; short names with hyphens are valid.
- verified (Lima 2.3.0, test device): Lima keeps its user key in `$LIMA_HOME/_config/user` (ed25519), and the first
  `limactl start` writes `$LIMA_HOME/_config/networks.yaml` (0644) - with a read-only `_config` it fails with `open
  .../_config/networks.yaml: permission denied`. Besides `_config` it writes only the instance directory. `_config`
  therefore belongs to the slot account like in any Lima home (decision HOT-18); the key is generated at installation.
- observed (a power cut on a runner device, HOT-25): the custom mount point of `addVolume` does not persist across a
  restart (the volume came back under `/Volumes/<name>`); `workvm install` writes an `/etc/fstab` entry by volume
  UUID and mounts it back (`agent_runner.workvm.volume`).
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from xml.parsers.expat import ExpatError

from agent_runner.errors import RunnerError
from agent_runner.vm.capacity import MEMORY_OVERCOMMIT, host_reserve_mib, vm_footprint_mib
from agent_runner.workvm import firewall

Run = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]
RunInput = Callable[[Sequence[str], str, float], "subprocess.CompletedProcess[str]"]

MAX_SLOTS = firewall.MAX_SLOTS
"""The range of the slot accounts (pinned SSH ports, the anchor, the store's `slot` checks)."""
HOME_ROOT = "/var/agent-workvm"
VOLUME_NAME = "AgentWorkVM"
WRAPPER_PATH = "/usr/local/libexec/agent-runner-workvm-limactl"
SUDOERS_PATH = "/etc/sudoers.d/agent-runner-workvm"
DSCL = "/usr/bin/dscl"
DISKUTIL = "/usr/sbin/diskutil"
VISUDO = "/usr/sbin/visudo"
COMMAND_TIMEOUT = 30.0
FIRST_UID = 600
_MAX_ID = 2**31

_PREFIX_RE = re.compile(r"^(?:[a-z][a-z0-9-]{0,31})?$")
_ACCOUNT_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]{1,255}$")
_CONTAINER_RE = re.compile(r"^disk[0-9]+$")
_VOLUME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,63}$")
_MIN_PORT = 1024
_MAX_PORT = 65535
_MIN_UID = 501


def _invalid(field: str) -> RunnerError:
    return RunnerError("workvm_accounts_invalid", field)


def _account(name: str) -> str:
    if not _ACCOUNT_RE.fullmatch(name):
        raise _invalid("account")
    return name


def _path(path: str, field: str) -> str:
    if not _PATH_RE.fullmatch(path) or "/../" in f"{path}/" or "//" in path:
        raise _invalid(field)
    return path


def _id(value: int, field: str) -> int:
    if not _MIN_UID <= value <= _MAX_ID:
        raise _invalid(field)
    return value


def _prefix(prefix: str) -> str:
    if not _PREFIX_RE.fullmatch(prefix):
        raise _invalid("prefix")
    return prefix


SMALLEST_VM_MIB = 8192
"""The RAM per slot account: that of a work VM of 4 cores, the work VM pool's (`manager.POOL_CPUS`). It is the unit the
slot accounts are counted in, unchanged by the sizes in cores (capacity and slots stay as they were)."""


def slot_count(physical_mib: int, reserve_mib: int | None) -> int:
    """The number of slot accounts (ADR-059 addendum 4): as many work VMs of 4 cores with their host share as the RAM
    above the host reserve (`reserve_mib`, None: the host's base need, `vm.capacity.host_reserve_mib`) times the
    overcommit (`vm.capacity.MEMORY_OVERCOMMIT`, ADR-364) holds - at least 1, at most `MAX_SLOTS` (the range of the
    pinned ports and the store). There is no setting for it. A measured host admits by its real room (ADR-364 addendum
    of 2026-12-15); the accounts - isolation units - allow twice as many work VMs of 4 cores as the RAM holds at their
    full size, and smaller work VMs can meet this count before the RAM is used up. Before
    2026-12-03 the overcommit was left out: 61 accounts on a 512 GiB device whose admission held 123 VMs, the fixed
    bound behind the queue of up to six minutes after the restart of release 48."""
    room = (physical_mib - host_reserve_mib(reserve_mib)) * MEMORY_OVERCOMMIT
    return max(1, min(MAX_SLOTS, room // vm_footprint_mib(SMALLEST_VM_MIB)))


def slot_accounts(prefix: str, count: int, ssh_port_base: int) -> list[tuple[int, str, int]]:
    """`(index, account, ssh_port)` of every slot: `<prefix>wvm00` ... with port `ssh_port_base + index`."""
    _prefix(prefix)
    if not 0 <= count <= MAX_SLOTS:
        raise _invalid("count")
    if ssh_port_base < _MIN_PORT or ssh_port_base + max(count - 1, 0) > _MAX_PORT:
        raise _invalid("ssh_port_base")
    return [(i, _account(f"{prefix}wvm{i:02d}"), ssh_port_base + i) for i in range(count)]


def group_name(prefix: str) -> str:
    """The dedicated primary group of the slot accounts."""
    return _account(f"{_prefix(prefix)}workvm")


def free_uid(existing: set[int], start: int = FIRST_UID) -> int:
    """The smallest id `>= start` not in `existing` (UIDs and GIDs alike)."""
    candidate = _id(start, "start")
    while candidate in existing:
        candidate += 1
    return _id(candidate, "start")


def group_commands(prefix: str, gid: int) -> list[list[str]]:
    """`dscl` commands creating the slot accounts' group."""
    record = f"/Groups/{group_name(prefix)}"
    _id(gid, "gid")
    return [
        [DSCL, ".", "-create", record],
        [DSCL, ".", "-create", record, "PrimaryGroupID", str(gid)],
        [DSCL, ".", "-create", record, "RealName", "Agent work VM slots"],
        [DSCL, ".", "-create", record, "Password", "*"],
    ]


def create_commands(account: str, uid: int, gid: int, group: str, home: str) -> list[list[str]]:
    """Commands creating one hidden slot account without login and its home with the Lima home.

    The home, `lima/` and `lima/_config` (0700 each) belong to the account, as in any Lima home: Lima writes
    `_config/networks.yaml` at the first start. `_config` holds the Lima user key generated here (0600).
    """
    record = f"/Users/{_account(account)}"
    _account(group)
    _id(uid, "uid")
    _id(gid, "gid")
    _path(home, "home")
    lima = f"{home}/lima"
    config = f"{lima}/_config"
    owner = f"{account}:{group}"
    return [
        [DSCL, ".", "-create", record],
        [DSCL, ".", "-create", record, "UserShell", "/usr/bin/false"],
        [DSCL, ".", "-create", record, "RealName", f"Agent work VM slot {account}"],
        [DSCL, ".", "-create", record, "UniqueID", str(uid)],
        [DSCL, ".", "-create", record, "PrimaryGroupID", str(gid)],
        [DSCL, ".", "-create", record, "NFSHomeDirectory", home],
        [DSCL, ".", "-create", record, "IsHidden", "1"],
        [DSCL, ".", "-create", record, "Password", "*"],
        ["/usr/bin/install", "-d", "-o", account, "-g", group, "-m", "0700", home],
        ["/usr/bin/install", "-d", "-o", account, "-g", group, "-m", "0700", lima],
        ["/usr/bin/install", "-d", "-o", account, "-g", group, "-m", "0700", config],
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "lima", "-f", f"{config}/user"],
        ["/usr/sbin/chown", owner, f"{config}/user", f"{config}/user.pub"],
        ["/bin/chmod", "0600", f"{config}/user"],
    ]


LIMA_CONFIG_MODE = 0o700


def give_lima_config(home: str, uid: int, gid: int) -> str:
    """Gives `<home>/lima/_config` of a present slot account to the account (`uid`, `gid`, 0700) and creates it when
    it is missing: installations before HOT-18 made it root-owned, and Lima cannot start there. Returns "present" or
    "created".

    Root runs this inside a home the slot account controls, so `lima` and `_config` are opened with `O_NOFOLLOW` and
    changed through their descriptors: a symbolic link planted there (for example to another slot's `lima`) is
    refused (`workvm_install_failed`, `lima_config`) instead of being followed."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fds: list[int] = []
    try:
        fds.append(os.open(_path(home, "home"), flags))
        fds.append(os.open("lima", flags, dir_fd=fds[-1]))
        state = "present"
        try:
            fds.append(os.open("_config", flags, dir_fd=fds[-1]))
        except FileNotFoundError:
            os.mkdir("_config", LIMA_CONFIG_MODE, dir_fd=fds[-1])
            fds.append(os.open("_config", flags, dir_fd=fds[-1]))
            state = "created"
        os.fchown(fds[-1], _id(uid, "uid"), _id(gid, "gid"))
        os.fchmod(fds[-1], LIMA_CONFIG_MODE)
    except OSError:
        raise RunnerError("workvm_install_failed", "lima_config") from None
    finally:
        for fd in fds:
            os.close(fd)
    return state


def delete_command(account: str) -> list[str]:
    """The `dscl` command deleting a slot account (its home goes with the volume)."""
    return [DSCL, ".", "-delete", f"/Users/{_account(account)}"]


def delete_group_command(group: str) -> list[str]:
    return [DSCL, ".", "-delete", f"/Groups/{_account(group)}"]


def delete_volume_command(mountpoint: str = HOME_ROOT) -> list[str]:
    """Deletes the APFS volume mounted at `mountpoint` with every slot home and work VM disk (assumed: `diskutil apfs
    deleteVolume` takes a mount point like other diskutil verbs)."""
    return [DISKUTIL, "apfs", "deleteVolume", _path(mountpoint, "mountpoint")]


PARTIAL_VERB = "--agent-remove-partial"
"""First argument of the wrapper that removes the leftover of an interrupted clone in the slot's own Lima home
(`wrapper_script`): `limactl delete -f` refuses an instance directory without `lima.yaml` and Lima has no command for
it (Lima 2.3.0, `cmd/limactl/delete.go`: "remove it manually"). It answers `removed` or `absent` on stdout (exit 0);
a directory that holds a `lima.yaml`, a symbolic link or a name outside Lima's rule is refused (exit 1). A wrapper of
an older installation passes the word to `limactl`, which refuses it: the deletion fails and is tried again after the
next `workvm install`."""
PARTIAL_REMOVED = "removed"
PARTIAL_ABSENT = "absent"
ALLOCATED_VERB = "--agent-allocated"
"""First argument of the wrapper that reports the allocated KiB of instance directories in the slot's own Lima home
(`wrapper_script`, #1855): `du -skx` of each named directory, run as the slot account, so the runner learns what a work
VM and its clone base hold without reading the 0700 home itself and without reading any file's content. It prints one
line `<name> <KiB>` per named directory that exists (a name outside Lima's rule, a missing directory, a symbolic link
or a failed `du` prints nothing) and exits 0. A wrapper of an older installation passes the word to `limactl`, which
refuses it: the runner then knows nothing of that slot and counts its disks in full (`shell.SlotCommand.allocated`)."""
DISK_VERB = "--agent-disk-blocks"
"""First argument of the wrapper that reads the allocated blocks and the size of one work VM's disk file in the slot's
own Lima home, as the slot account (#1865): the runner account may not traverse a slot home (0700), and a read from the
host never weakens that. A fixed metadata read only: the instance name checked by Lima's rule, the fixed path
`<home>/lima/<name>/disk`, no symbolic link and nothing but a regular file, then one `stat -f '%b %z'` (allocated
512-byte blocks and size); no file content, no other path, no other command. It answers `<blocks> <bytes>` or
`DISK_ABSENT` on stdout (exit 0); anything else is refused (exit 1). A wrapper of an older installation passes the word
to `limactl`, which refuses it: the read fails and works after the next `workvm install`."""
DISK_ABSENT = "absent"


def wrapper_script(
    accounts: Mapping[str, int], home_root: str = HOME_ROOT, limactl: str = "/opt/homebrew/bin/limactl"
) -> str:
    """The root-owned (0755) POSIX sh wrapper at `WRAPPER_PATH` that runs `limactl` for a slot account, removes
    the leftover of an interrupted clone in the account's own Lima home (`PARTIAL_VERB`, as the slot account: it can
    remove nothing the account could not remove itself), reports the allocated KiB of instance directories there
    (`ALLOCATED_VERB`, read-only, the directories' block counts alone) and reads the allocated blocks of one work VM's
    disk file there (`DISK_VERB`, a fixed metadata read).

    `accounts` maps each slot account to its UID, written into the wrapper at installation: the wrapper knows its
    account by the numeric effective UID (`id -u`, the process's own credentials) and never asks the directory service
    for a name. Every `limactl` call of the runner runs this wrapper, and on 2026-12-22 a production runner device's
    `opendirectoryd` answered no lookup for 13 hours: the former `id -un` hung five minutes in each call. A wrapper of
    an older installation keeps its `id -un` and works as before until `workvm install` writes this one."""
    if not accounts:
        raise _invalid("accounts")
    cases = "\n".join(f"  {_id(uid, 'uid')}) user={_account(name)} ;;" for name, uid in accounts.items())
    _path(home_root, "home_root")
    _path(limactl, "limactl")
    bindir = limactl.rsplit("/", 1)[0] or "/"
    return f"""#!/bin/sh
# agent-runner work VM limactl wrapper, generated by agent-runner workvm install (spec 11 section 6.1).
set -eu
umask 077
LC_ALL=C
export LC_ALL
uid=$(/usr/bin/id -u)
case "$uid" in
{cases}
  *) echo "agent-runner-workvm-limactl: refused for this account" >&2; exit 126 ;;
esac
home='{home_root}'/"$user"
cd "$home"
if [ "${{1-}}" = '{PARTIAL_VERB}' ]; then
  refuse() {{ echo "agent-runner-workvm-limactl: partial clone NOT removed: $1" >&2; exit 1; }}
  [ "$#" -eq 2 ] || refuse usage
  name=$2
  case "$name" in
    [a-z0-9]*) ;;
    *) refuse name ;;
  esac
  case "$name" in
    *[!a-z0-9._-]*|*[._-]|*[._-][._-]*) refuse name ;;
  esac
  dir="$home/lima/$name"
  if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then echo {PARTIAL_ABSENT}; exit 0; fi
  if [ -L "$dir" ] || [ ! -d "$dir" ]; then refuse not_a_directory; fi
  if [ -e "$dir/lima.yaml" ] || [ -L "$dir/lima.yaml" ]; then refuse has_lima_yaml; fi
  /bin/rm -rf -- "$dir"
  echo {PARTIAL_REMOVED}
  exit 0
fi
if [ "${{1-}}" = '{DISK_VERB}' ]; then
  refuse() {{ echo "agent-runner-workvm-limactl: disk NOT read: $1" >&2; exit 1; }}
  [ "$#" -eq 2 ] || refuse usage
  name=$2
  case "$name" in
    [a-z0-9]*) ;;
    *) refuse name ;;
  esac
  case "$name" in
    *[!a-z0-9._-]*|*[._-]|*[._-][._-]*) refuse name ;;
  esac
  dir="$home/lima/$name"
  if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then echo {DISK_ABSENT}; exit 0; fi
  if [ -L "$dir" ] || [ ! -d "$dir" ]; then refuse not_a_directory; fi
  disk="$dir/disk"
  if [ ! -e "$disk" ] && [ ! -L "$disk" ]; then echo {DISK_ABSENT}; exit 0; fi
  if [ -L "$disk" ] || [ ! -f "$disk" ]; then refuse not_a_file; fi
  exec /usr/bin/stat -f '%b %z' -- "$disk"
fi
if [ "${{1-}}" = '{ALLOCATED_VERB}' ]; then
  shift
  for name in "$@"; do
    case "$name" in
      [a-z0-9]*) ;;
      *) continue ;;
    esac
    case "$name" in
      *[!a-z0-9._-]*|*[._-]|*[._-][._-]*) continue ;;
    esac
    dir="$home/lima/$name"
    if [ -L "$dir" ] || [ ! -d "$dir" ]; then continue; fi
    kib=$(/usr/bin/du -skx "$dir" 2>/dev/null | /usr/bin/awk '{{print $1}}') || kib=
    case "$kib" in
      ''|*[!0-9]*) ;;
      *) echo "$name $kib" ;;
    esac
  done
  exit 0
fi
exec /usr/bin/env -i HOME="$home" LIMA_HOME="$home/lima" PATH='{bindir}:/usr/bin:/bin' '{limactl}' "$@"
"""


_WRAPPER_CASE = re.compile(r"^  ([0-9]+)\) user=([a-z_][a-z0-9_-]{0,31}) ;;$", re.MULTILINE)
"""One account line of the UID table of `wrapper_script`."""


def wrapper_accounts(text: str) -> dict[str, int] | None:
    """The slot accounts and their UIDs the UID table of a wrapper of `wrapper_script` names, read from its text with no
    directory lookup; None for a text without one (a wrapper of an older installation with `id -un`, no wrapper)."""
    found = {name: int(uid) for uid, name in _WRAPPER_CASE.findall(text)}
    return found or None


_SUDOERS_ARGUMENT = re.compile(r"^[A-Za-z0-9/_.-]+$")


def sudoers(
    runner_account: str,
    accounts: Sequence[str],
    wrapper: str = WRAPPER_PATH,
    volume_commands: Sequence[Sequence[str]] = (),
) -> str:
    """`/etc/sudoers.d/agent-runner-workvm`: the runner may run only the wrapper, only as a slot account, and as root
    only the exact read-only `pfctl` commands of the boundary check (`firewall.READ_COMMANDS`) and the exact commands
    that mount the volume of the slot homes back (`volume_commands`, `volume.daemon_commands` of this volume's UUID:
    the daemon mounts it again when it was unmounted while the device runs). Every word of such a command is a plain
    path or name: a sudoers wildcard or separator would widen the rule (`workvm_accounts_invalid volume_command`)."""
    _account(runner_account)
    if not accounts:
        raise _invalid("accounts")
    names = ", ".join(_account(a) for a in accounts)
    _path(wrapper, "wrapper")
    reads = ", ".join(" ".join(argv) for argv in firewall.READ_COMMANDS)
    for argv in volume_commands:
        if not argv or not all(_SUDOERS_ARGUMENT.fullmatch(word) for word in argv):
            raise _invalid("volume_command")
    mounts = ", ".join(" ".join(argv) for argv in volume_commands)
    return (
        "# agent-runner work VM slots, generated by agent-runner workvm install (spec 11 section 6.1).\n"
        f"Defaults!{wrapper} env_reset\n"
        f"Runas_Alias AGENT_WORKVM = {names}\n"
        f"{runner_account} ALL = (AGENT_WORKVM) NOPASSWD: {wrapper}\n"
        f"{runner_account} ALL = (root) NOPASSWD: {reads}\n"
    ) + (f"{runner_account} ALL = (root) NOPASSWD: {mounts}\n" if mounts else "")


def sudoers_check(run: RunInput, text: str) -> bool:
    """True when `visudo -c -f -` accepts `text` (read from standard input)."""
    return run([VISUDO, "-c", "-f", "-"], text, COMMAND_TIMEOUT).returncode == 0


def apfs_container(run: Run) -> str:
    """The APFS container of the boot volume (`APFSContainerReference` of `diskutil info -plist /`)."""
    result = run([DISKUTIL, "info", "-plist", "/"], COMMAND_TIMEOUT)
    if result.returncode != 0:
        raise RunnerError("workvm_volume_container", "diskutil")
    try:
        data = plistlib.loads(result.stdout.encode())
    except (ValueError, ExpatError):
        raise RunnerError("workvm_volume_container", "diskutil") from None
    container = data.get("APFSContainerReference") if isinstance(data, dict) else None
    if not isinstance(container, str) or not _CONTAINER_RE.fullmatch(container):
        raise RunnerError("workvm_volume_container", "diskutil")
    return container


def apfs_volume_commands(
    container: str, volume_name: str = VOLUME_NAME, mountpoint: str = HOME_ROOT
) -> list[list[str]]:
    """Commands adding the APFS volume of the work VM homes, mounted at `mountpoint`, without a quota: it shares the
    container's whole free space (#1855)."""
    if not _CONTAINER_RE.fullmatch(container):
        raise _invalid("container")
    if not _VOLUME_RE.fullmatch(volume_name):
        raise _invalid("volume_name")
    _path(mountpoint, "mountpoint")
    return [
        ["/bin/mkdir", "-p", mountpoint],
        [DISKUTIL, "apfs", "addVolume", container, "APFS", volume_name, "-mountpoint", mountpoint],
        ["/usr/sbin/chown", "root:wheel", mountpoint],
        ["/bin/chmod", "0755", mountpoint],
    ]
