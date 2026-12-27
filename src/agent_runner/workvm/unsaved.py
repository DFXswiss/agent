"""What a work VM holds that its session's workspace lacks (docs/platform/spec/13-work-vm.md section 7): only a VM
without such unsaved work is given back while its session is suspended (`WorkVms.give_back_pass`); any doubt keeps it,
as a stopped VM until `decisions.idle.workvm_keep_stopped_s` passed.

The looks run while the VM still runs, right before it is stopped (`WorkVms._unsaved`), together at most `LOOK_SECONDS`:

- what still runs or could write after the looks, also while the VM shuts down, and what `workvm_sync` cannot bring back
  (`first_argv`): a job, a process a job left in the background or moved out of its own unit (`su -`, `systemd-run`), a
  container, a service or cron table the task made or installed; a `.git` below `/workspace` - also in a git-ignored
  directory -, whose commits may be nowhere else; a name there the helper does not take and would leave out without a
  word.
- outside `/workspace` (`outside_argv`): any file written since the task volume was first opened - a clone in `/root`, a
  report in `/tmp`, a volume or a stopped container of Docker - and any `.git`. Left out is only what is named here: the
  trees of the system and of its package managers (`INSTALLED`), the state of its services (`SYSTEM_TREES`) and the
  caches and settings the tools keep in a home directory (`HOME_CACHES`, `HOME_FILES`).
- in `/workspace` (`in_workspace`): every file `workvm-job pack` lists - the files `workvm_sync` would bring back - must
  be in the workspace with the same content and execute bit (`Baseline`). A file the mirror pushed and the VM no longer
  has is a deletion that was not brought back. An entry the helper left out - git-ignored, protected, a link, special or
  unreadable - keeps the VM as well, except what a tool makes anew (`REMADE`) and mirrored files that still have the
  content of the mirror (`left_argv`, `left_as_mirrored`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatchcase

from agent_runner.workvm import sync

MARK = "/var/lib/workvm-task/mnt/system"
"""Made once, at the end of the first opening of the task volume (`_overlay_all` of the VM's helper), after the image's
own files were copied onto it: a file changed later than this directory was written by the task."""
_STATE = (
    "PackageKit app-info apparmor apport apt boltd cloud command-not-found containerd dbus dhcpcd dpkg fwupd grub"
    " ieee-data landscape libuuid logrotate man-db misc os-prober pam plymouth polkit-1 private python sgml-base"
    " shells.state shim-signed snapd sudo swcatalog systemd ubuntu-advantage ubuntu-release-upgrader ucf udisks2"
    " update-manager update-notifier usb_modeswitch vim workvm workvm-browser workvm-guestlink workvm-image.done"
    " workvm-task xfonts xkb xml-core docker/buildkit docker/image docker/network docker/overlay2 docker/tmp"
    " containers/cache containers/storage/overlay containers/storage/overlay-images containers/storage/overlay-layers"
)
SYSTEM_TREES = (
    *("/boot", "/dev", "/lost+found", "/mnt/lima-cidata", "/proc", "/run", "/snap", "/sys", "/workspace"),
    *("/var/backups", "/var/cache", "/var/crash", "/var/log", "/var/spool", "/tmp/node-compile-cache"),
    *(f"/var/lib/{name}" for name in _STATE.split()),
)
"""Not entered outside `/workspace`: the kernel's trees, the read-only image Lima makes anew at every start
(`/mnt/lima-cidata`), the cache every `npm` call writes and the state of the image's services and package managers. A
tree of `/var/lib` that is not named - the data of a database the task installed - is looked at."""
INSTALLED = (
    *("/etc/*", "/usr/bin/*", "/usr/games/*", "/usr/include/*", "/usr/lib/*", "/usr/lib32/*", "/usr/lib64/*"),
    *("/usr/libexec/*", "/usr/libx32/*", "/usr/sbin/*", "/usr/share/*", "/usr/local/bin/*", "/usr/local/go/*"),
    *("/usr/local/include/*", "/usr/local/lib/*", "/usr/local/sbin/*", "/usr/local/share/*"),
    *("/var/lib/docker/*", "/var/lib/containers/*"),
)
"""Files there come from an installation and are no work; a `.git` there is."""
KEPT_DATA = (
    "*/.config/systemd/*", "/var/lib/docker/containers/*", "/var/lib/docker/volumes/*/_data/*",
    "*/containers/storage/overlay-containers/*", "*/containers/storage/volumes/*/_data/*",
)  # fmt: skip
"""Counts although it lies in a tree left out: a user's services, every container, also a stopped one, with what it
wrote, and the volumes."""
HOME = "/(root|home/[^/]+)"
HOME_CACHES = (
    HOME + r"/(\.(bun|cache|cargo|deno|docker|dotnet|gem|gradle|java|m2|mypy_cache|npm|nvm|oh-my-zsh|pki|pnpm-store"
    r"|pub-cache|pyenv|rbenv|rustup|sdkman|yarn)|\.nuget/(packages|plugins-cache|v3-cache)|go/pkg/(mod|sumdb))"
)
"""Not entered: what tools fetch or build there again, with the repositories some of them install themselves from."""
HOME_FILES = (
    HOME + r"/(\.(config|local)/.*|\.(bash|zsh|python|node_repl|psql|sqlite|less|wget)[a-z_-]*(hist|history|hst|hsts)"
    r"|\.(bashrc|bash_profile|gitconfig|npmrc|profile|sudo_as_admin_successful|viminfo|yarnrc|zprofile|zshenv|zshrc)"
    r"|\.ssh/(authorized_keys|config|known_hosts(\.old)?)|"
    r"\.gnupg/(\.[^/]*|[^/]+\.(conf|db|kbx~?|lock)|pubring\.gpg~?|random_seed|sshcontrol|trustdb\.gpg"
    r"|(crls|openpgp-revocs|public-keys)\.d/.*))"
)
"""Settings and histories the tools write; a `.git` below `.config` or `.local` counts, and so does a private key: no
tool makes the same one again."""
REMADE = (
    ".dart_tool", ".eggs", ".gradle", ".mypy_cache", ".next", ".nox", ".nuxt", ".parcel-cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".turbo", ".venv", "*.egg-info", "*.pyc", "*.tsbuildinfo", "__pycache__", "node_modules",
    "venv",
)  # fmt: skip
"""Names of what a tool makes anew from the workspace: dependencies and caches. Not here: names people also give their
results, such as `build`, `dist` and `coverage`."""
CGROUPS = "/sys/fs/cgroup"
_IMAGE_UNITS = (
    "lima-guestagent.service lima-guestagent.service.d/workvm-control.conf sshd-vsock.socket sshd-vsock@.service"
    " workvm-control.slice workvm-guestlink.service workvm-jobs.slice multi-user.target.wants/lima-guestagent.service"
    " multi-user.target.wants/workvm-guestlink.service sockets.target.wants/sshd-vsock.socket"
)
_BOOT_UNITS = (
    "netplan-ovs-cleanup.service systemd-networkd.service.wants/netplan-ovs-cleanup.service"
    " systemd-networkd-wait-online.service.d/10-netplan.conf"
)
OWN_UNITS = (
    *(f"/etc/systemd/system/{name}" for name in _IMAGE_UNITS.split()),
    *(f"/run/systemd/system/{name}" for name in _BOOT_UNITS.split()),
)
"""What Lima, the image and netplan write there themselves, each by its whole path: a task may give a unit or a cron
table of its own a similar name."""
USER_UNITS = (f"{CGROUPS}/user.slice/user-0.slice", f"{CGROUPS}/user.slice/user-*.slice/user@*.service/*.service")
"""Root's slice and the running services of a user's own systemd: neither is there at rest."""
FIRST_LOOK = """own=$(sed -n 's|^0::.*/||p' "$0"); exec find "$@" ! -path "*/run/systemd/transient/$own" -print -quit"""
"""The first look runs in the session of the runner's one SSH connection, which `/proc/self/cgroup` names: only that
scope is exempt. Every other session was opened in the VM, whoever its user is."""
ODD_NAME = "*[^] -[^-~]*"
"""In the C locale: a name with any byte but printable ASCII, or with a backslash. The names the helper refuses are
among them; `find` knows no test for exactly those."""
FIND_TIMEOUT = 10.0
PACK_TIMEOUT = 25.0
LOOK_SECONDS = 30.0
"""All looks of one stop together: the stop holds the VM's lock and waits for them, a start may wait for the stop."""
LEFT_NAMES = 100_000
LEFT_ADDED = len("'/workspace/' ")
LEFT_LIMIT = 4 * 1024 * 1024
"""At most so many characters of names of left out entries are compared, each with what the command adds to it (Linux
takes 128 KiB in one argument, and the command reaches the VM as one), and so many bytes of their listing; more keep
the VM."""
UNREADABLE = "unreadable"
IN_USE = "in_use"
GIT = "git_directory"
NAME = "odd_name"
OUTSIDE = "outside_workspace"
LEFT_OUT = "left_out_files"
UNKNOWN = "unknown_mirror"
NOT_LOOKED = "not_looked"
"""Stopped at once because the network boundary failed (`WorkVms._cut`): nothing looked, so it counts as unsaved."""
_FIND = ("sudo", "-n", "env", "LC_ALL=C", "find")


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
    gone: set[str] = field(default_factory=set)
    """The mirrored files whose deletion it brought back since."""

    def bring(
        self,
        session_id: str,
        vm_id: str | None,
        files: Mapping[str, str],
        at: datetime,
        *,
        gone: Sequence[str] = (),
    ) -> None:
        dropped = set(gone)
        self.brought = {path: value for path, value in self.brought.items() if path not in dropped} | dict(files)
        self.gone = (self.gone | dropped) - set(files)
        self.at = max(self.at, at)
        if self.holders.setdefault(session_id, vm_id) != vm_id:
            self.holders[session_id] = None  # its workspace moved: what it held before may be lost

    def saved(self, mirrored: Mapping[str, str]) -> dict[str, str]:
        """The files the workspaces hold, `mirrored` the manifest of the mirror: path -> `sync.mirror_value`."""
        return {path: value for path, value in mirrored.items() if path not in self.gone} | self.brought

    def held_by(self, sessions: Mapping[str, str | None]) -> bool:
        """Every workspace it lies in is still there: `sessions` names the sessions that go on, each with its session
        VM (None: that is gone)."""
        return all(vm_id is not None and sessions.get(holder) == vm_id for holder, vm_id in self.holders.items())


def _any(test: str, patterns: Sequence[str]) -> list[str]:
    """`find`'s expression for one of `patterns`, in parentheses."""
    found: list[str] = []
    for pattern in patterns:
        found += ["-o", test, pattern]
    return ["(", *found[1:], ")"]


def first_argv() -> list[str]:
    """Prints the first sign of something that may still write, the first `.git` or the first odd name below
    `/workspace` (`cause_of`); nothing without one. systemd removes the cgroup of a job with its last process, so it
    also shows what a job left in the background (`KillMode=process` of its unit). What runs outside that unit - after
    `su -`, `systemd-run`, also as a scope, a timer or a unit of a user - is a transient unit of systemd, which ends
    with its last process too; so is every session but the runner's own (`FIRST_LOOK`). The user units of a user are
    `USER_UNITS`. A service or cron table, also a link to one, counts when the task made or installed it (`MARK`),
    whether it runs or not: it may write while the VM shuts down. The units Lima, netplan and the image write at a start
    (`OWN_UNITS`) do not. `find` takes an option only after the paths, and fails for a path that does not exist: these
    are in every image."""
    running = (f"{CGROUPS}/*/workvm-job-*.service", f"{CGROUPS}/*/docker-*.scope", f"{CGROUPS}/*/libpod-*.scope")
    made = (
        *("/etc/cron*", "/etc/init.d/*", "/etc/rc.*", "/etc/systemd/*", "/usr/lib/systemd/*"),
        *("/usr/local/lib/systemd/*", "/var/spool/cron/*", "/run/systemd/system/*"),
    )
    return [
        *("sudo", "-n", "env", "LC_ALL=C", "/bin/sh", "-c", FIRST_LOOK, "/proc/self/cgroup"),
        *(CGROUPS, "/run/systemd", "/run/user", "/etc", "/usr/lib/systemd", "/usr/local/lib", "/var/spool"),
        *(
            "/workspace",
            "-ignore_readdir_race",
            "(",
            *_any("-path", (*running, *USER_UNITS, "/run/user/*/systemd/transient/*")),
        ),
        *("-o", "-path", "/run/systemd/transient/*"),
        *("-o", *_any("-path", made), *_any("-type", ("f", "l")), "-cnewer", MARK, "!", *_any("-path", OWN_UNITS)),
        *("-o", "-path", "/workspace/*", "-name", ".git"),
        *("-o", "-path", "/workspace/*", "!", "-path", "*/node_modules/*", "-name", ODD_NAME, ")"),
    ]


def cause_of(found: bytes) -> str | None:
    """The cause a line of `first_argv` names, None without one."""
    if not found:
        return None
    if not found.startswith(b"/workspace/"):
        return IN_USE
    return GIT if found.rstrip(b"\n").endswith(b"/.git") else NAME


def outside_argv() -> list[str]:
    """Prints the first file the task wrote outside `/workspace` (`MARK`), or its first `.git` there, nothing without
    one; it fails without the mark (an older work image, a volume that is not open), which keeps the VM."""
    return [
        *(*_FIND, "/", "-ignore_readdir_race", "-regextype", "posix-extended"),
        *("(", *_any("-path", SYSTEM_TREES), "-o", "-regex", HOME_CACHES, ")", "-prune"),
        *("-o", "-cnewer", MARK, "(", "-name", ".git", "-o", "-type", "f"),
        *("(", *_any("-path", KEPT_DATA), "-o", "!", *_any("-path", INSTALLED), "!", "-regex", HOME_FILES, ")", ")"),
        *("-print", "-quit"),
    ]


def values(pack: sync.Packed, root: str = ".") -> dict[str, str]:
    """The files of a pack of `root` as a mirror manifest names them: workspace path -> `sync.mirror_value`."""
    prefix = "" if root == "." else root + "/"
    executable = pack.executable or frozenset()
    return {
        prefix + path: sha + sync.EXEC_SUFFIX if path in executable else sha
        for path, (_size, sha, _offset) in pack.files.items()
    }


def deletions(pack: sync.Packed, mirrored: Mapping[str, str] | None) -> list[str]:
    """The files of `mirrored` the pack neither holds nor left out: `sync.merge_from_vm` drops them from the workspace,
    unless the session changed them there since. Relative to the root of both."""
    left_out = {path.removesuffix("/") for path in pack.left_out}
    return [path for path in mirrored or {} if path not in pack.files and not sync.below_any(path, left_out)]


def in_workspace(pack: sync.Packed, saved: Mapping[str, str]) -> str | None:
    """Why the pack of `/workspace` holds unsaved work against `saved` (`Baseline.saved`); None: nothing, but for what
    the pack left out (`left_to_compare`)."""
    if pack.executable is None:
        return UNREADABLE  # a helper that names no modes: a changed execute bit would go unseen
    if any(saved.get(path) != value for path, value in values(pack).items()):
        return "changed_files"
    return "deleted_files" if deletions(pack, saved) else None


def left_to_compare(pack: sync.Packed, saved: Mapping[str, str]) -> list[str] | None:
    """The entries the pack left out that must still be as the mirror wrote them; None when one was never mirrored, or
    they are too many. What a tool makes anew (`REMADE`) is none."""
    left = [path.removesuffix("/") for path in pack.left_out]
    kept = [path for path in left if not any(fnmatchcase(path.rsplit("/", 1)[-1], name) for name in REMADE)]
    known: set[str] = set()
    for path in saved:
        parts = path.split("/")
        known.update("/".join(parts[:index]) for index in range(1, len(parts) + 1))
    length = sum(len(path) + LEFT_ADDED for path in kept)
    return kept if length <= LEFT_NAMES and all(path in known for path in kept) else None


def left_argv(paths: Sequence[str]) -> list[str]:
    """Prints `SHA-256  path` for every file at or below `paths` of `/workspace`, and `other  path` for every entry that
    is neither file nor directory, each ended by a NUL byte."""
    return [
        *(*_FIND, *(f"/workspace/{path}" for path in paths), "-ignore_readdir_race"),
        *("-type", "f", "-exec", "sha256sum", "-z", "{}", "+", "-o", "!", "-type", "d", "-printf", r"other  %p\0"),
    ]


def left_as_mirrored(listing: bytes, saved: Mapping[str, str]) -> bool:
    """Every file `left_argv` listed is mirrored with that content. Its execute bit is not compared, and a mirrored file
    that is gone is no work: `workvm_sync` brings neither back."""
    for line in listing.split(b"\0")[:-1]:
        sha, _, path = line.partition(b"  ")
        value = saved.get(path.decode("utf-8", "surrogateescape").removeprefix("/workspace/"))
        if value is None or sync.mirror_sha(value) != sha.decode("ascii", "replace"):
            return False
    return True
