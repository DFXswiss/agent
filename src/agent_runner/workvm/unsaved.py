"""What a work VM holds that its session's workspace lacks (docs/platform/spec/13-work-vm.md section 7): only a VM without
such unsaved work is given back while its session is suspended (`WorkVms.give_back_pass`); any doubt keeps it.

Two looks, both while the VM still runs, right before it is stopped (`WorkVms._unsaved`):

- outside `/workspace` (`outside_argv`): any file written since the task volume was first opened - a clone in `/root`, a
  report in `/tmp`. Left out are what the task installs or a service writes (`SYSTEM_TREES`) and hidden entries (the
  caches and settings of the tools).
- in `/workspace` (`in_workspace`): every file `workvm-job pack` lists - the files `workvm_sync` would bring back - must
  be in the workspace with the same content and execute bit: as the last mirror pushed it, or as a `workvm_sync`
  `from_vm` brought it back. A file the mirror pushed and the VM no longer has is a deletion that was not brought back.
  Git-ignored entries, protected names, links and special files are never brought back and are no work; a `.git` is,
  because the workspace never holds one and its commits may be nowhere else.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_runner.workvm import sync

MARK = "/var/lib/workvm-task/mnt/system"
"""Made once, at the end of the first opening of the task volume (`_overlay_all` of the VM's helper), after the image's
own files were copied onto it: a file changed later than this directory was written by the task."""
SYSTEM_TREES = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/lost+found", "/proc", "/run", "/sbin",
    "/snap", "/sys", "/usr", "/var", "/workspace",
)  # fmt: skip
"""Not looked at outside `/workspace`: the system, its services' data and what the task installs there."""
OUTSIDE_TIMEOUT = 20.0
PACK_TIMEOUT = 60.0
UNREADABLE = "unreadable"
OUTSIDE = "outside_workspace"


def outside_argv() -> list[str]:
    """Prints the first file the task wrote outside `/workspace` (`MARK`), nothing without one; it fails without the
    mark (an older work image, a volume that is not open), which keeps the VM."""
    trees: list[str] = []
    for tree in SYSTEM_TREES:
        trees += ["-o", "-path", tree]
    return [
        *("sudo", "-n", "find", "/", "/var/tmp"),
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


def in_workspace(pack: sync.Packed, mirrored: Mapping[str, str], brought: Mapping[str, str]) -> str | None:
    """Why the pack of `/workspace` holds unsaved work against the last mirror and the files brought back since the VM
    began (module docstring); None: nothing."""
    if pack.executable is None:
        return UNREADABLE  # a helper that names no modes: a changed execute bit would go unseen
    if any(sync.is_git(path.removesuffix("/")) for path in pack.left_out):
        return "git_directory"
    held = values(pack)
    if any(value not in (mirrored.get(path), brought.get(path)) for path, value in held.items()):
        return "changed_files"
    left_out = {path.removesuffix("/") for path in pack.left_out}
    if any(path not in held and not sync.below_any(path, left_out) for path in mirrored):
        return "deleted_files"
    return None
