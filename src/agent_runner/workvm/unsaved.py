"""What a work VM holds that its session's workspace lacks (docs/platform/spec/13-work-vm.md section 7): only a VM
without such unsaved work is given back while its session is suspended (`WorkVms.give_back_pass`); any doubt keeps it.

The looks run while the VM still runs, right before it is stopped (`WorkVms._unsaved`), together at most `LOOK_SECONDS`:

- what still runs, and the `.git` directories (`first_argv`): a job, a process a job left in the background, a
  container or a service of the task could write after the looks; a `.git` below `/workspace` - also in a git-ignored
  directory - never reaches the workspace, and its commits may be nowhere else.
- outside `/workspace` (`outside_argv`): any file written since the task volume was first opened - a clone in `/root`, a
  report in `/tmp`. Left out are what the task installs or a service writes (`SYSTEM_TREES`) and hidden entries (the
  caches and settings of the tools).
- in `/workspace` (`in_workspace`): every file `workvm-job pack` lists - the files `workvm_sync` would bring back - must
  be in the workspace with the same content and execute bit (`Baseline`). A file the mirror pushed and the VM no longer
  has is a deletion that was not brought back. Git-ignored entries, protected names, links, special files and names the
  helper does not take are never brought back and are no work.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from agent_runner.workvm import sync

MARK = "/var/lib/workvm-task/mnt/system"
"""Made once, at the end of the first opening of the task volume (`_overlay_all` of the VM's helper), after the image's
own files were copied onto it: a file changed later than this directory was written by the task."""
SYSTEM_TREES = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/lost+found", "/mnt/lima-cidata",
    "/proc", "/run", "/sbin", "/snap", "/sys", "/usr", "/var", "/workspace",
)  # fmt: skip
"""Not looked at outside `/workspace`: the system, its services' data, what the task installs there, and the read-only
image Lima makes anew at every start (`/mnt/lima-cidata`)."""
CGROUPS = "/sys/fs/cgroup"
OWN_UNITS = ("lima-*", "sshd-vsock*", "workvm-*")
FIND_TIMEOUT = 10.0
PACK_TIMEOUT = 25.0
LOOK_SECONDS = 30.0
"""All looks of one stop together: the stop holds the VM's lock and waits for them, a start may wait for the stop."""
UNREADABLE = "unreadable"
IN_USE = "in_use"
GIT = "git_directory"
OUTSIDE = "outside_workspace"


@dataclass(eq=False)
class Baseline:
    """What the workspaces hold of a VM's `/workspace`: the last mirror of a whole workspace (`pushed_by`, its manifest
    in `runner.workvm_mirror`) and over it the files brought back since. A new mirror begins a new one."""

    pushed_by: str
    at: datetime
    """When a workspace last took or gave files: only a checkpoint taken later saves them."""
    holders: dict[str, str | None]
    """The sessions whose workspaces hold it, each with the session VM its workspace lay on: lost with that VM."""
    brought: dict[str, str] = field(default_factory=dict)
    """The files `workvm_sync` `from_vm` brought back since that mirror (`values`)."""

    def bring(self, session_id: str, vm_id: str | None, files: Mapping[str, str], at: datetime) -> None:
        self.brought.update(files)
        self.at = max(self.at, at)
        if self.holders.setdefault(session_id, vm_id) != vm_id:
            self.holders[session_id] = None  # its workspace moved: what it held before may be lost

    def held_by(self, sessions: Mapping[str, str | None]) -> bool:
        """Every workspace it lies in is still there: `sessions` names the sessions that go on, each with its session
        VM (None: that is gone)."""
        return all(vm_id is not None and sessions.get(holder) == vm_id for holder, vm_id in self.holders.items())


def first_argv() -> list[str]:
    """Prints the first sign of something that may still write, or the first `.git` below `/workspace` (`cause_of`);
    nothing without one. systemd removes the cgroup of a job with its last process, so it also shows what a job left in
    the background (`KillMode=process` of its unit). A service or cron table counts when the task made it (`MARK`); the
    units Lima and the image write at a start (`OWN_UNITS`) do not."""
    own: list[str] = []
    for name in OWN_UNITS:
        own += ["!", "-name", name]
    return [
        *("sudo", "-n", "find", CGROUPS, "/run/systemd", "/etc/systemd/system", "/var/spool", "/workspace"),
        *("-ignore_readdir_race", "("),
        *("-path", f"{CGROUPS}/*/workvm-job-*.service", "-o", "-path", f"{CGROUPS}/*/docker-*.scope"),
        *("-o", "-path", f"{CGROUPS}/*/libpod-*.scope"),
        *("-o", "-path", "/run/systemd/transient/*.service"),
        *("-o", "(", "-path", "/etc/systemd/system/*", "-o", "-path", "/var/spool/cron/*", ")"),
        *("-type", "f", "-cnewer", MARK, *own),
        *("-o", "-path", "/workspace/*", "-name", ".git", ")", "-print", "-quit"),
    ]


def cause_of(found: bytes) -> str | None:
    """The cause a line of `first_argv` names, None without one."""
    if not found:
        return None
    return GIT if found.startswith(b"/workspace/") else IN_USE


def outside_argv() -> list[str]:
    """Prints the first file the task wrote outside `/workspace` (`MARK`), nothing without one; it fails without the
    mark (an older work image, a volume that is not open), which keeps the VM."""
    trees: list[str] = []
    for tree in SYSTEM_TREES:
        trees += ["-o", "-path", tree]
    return [
        *("sudo", "-n", "find", "/", "/var/tmp", "-ignore_readdir_race"),
        *("(", *trees[1:], "-o", "-name", ".?*", ")", "-prune"),
        *("-o", "-type", "f", "-cnewer", MARK, "-print", "-quit"),
    ]


def values(pack: sync.Packed, root: str = ".") -> dict[str, str]:
    """The files of a pack of `root` as a mirror manifest names them: workspace path -> `sync.mirror_value`."""
    prefix = "" if root == "." else root + "/"
    executable = pack.executable or frozenset()
    return {
        prefix + path: sha + sync.EXEC_SUFFIX if path in executable else sha
        for path, (_size, sha, _offset) in pack.files.items()
    }


def in_workspace(pack: sync.Packed, saved: Mapping[str, str]) -> str | None:
    """Why the pack of `/workspace` holds unsaved work against `saved`, the last mirror with the files brought back
    since over it (`Baseline`); None: nothing."""
    if pack.executable is None:
        return UNREADABLE  # a helper that names no modes: a changed execute bit would go unseen
    held = values(pack)
    if any(saved.get(path) != value for path, value in held.items()):
        return "changed_files"
    left_out = {path.removesuffix("/") for path in pack.left_out}
    if any(path not in held and not sync.below_any(path, left_out) for path in saved):
        return "deleted_files"
    return None
