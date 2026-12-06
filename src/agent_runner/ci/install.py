"""`agent-ci install` and `agent-ci uninstall`: the CI controller on a macOS pool device (spec 16 section 18.7).

The operator runs `sudo <venv>/bin/agent-ci --config <file> install ...` once per pool device (passwordless `sudo`);
every step is idempotent, so a second run changes only what differs. `--dry-run` prints every step and changes nothing
(it reads the directory service only). What install creates is recorded in `/var/db/agent-ci/install.json` (root's
own directory, 0700, outside the base the controller's account owns, so that account cannot rewrite what root removes
later), written **before** each step that creates something: a run that fails half-way leaves a record of everything
it may have created, a second run goes on from there (with the same `--account`, `--runner-account`, `--base` and
runner home; another account is refused as `account_changed`, another base as `base_changed`, another runner home as
`runner_home_changed`, all before anything changes, so the record never names an account install did not create or a
path uninstall would refuse), and `uninstall` removes
exactly what the record names and
nothing else - and only paths where install puts them (the configuration given, below the base, the record directory,
a recorded textfile directory or the runner's `ci/` directory; `record_invalid` otherwise).

Root writes into directories less privileged accounts own (the runner's home, the controller's base); `MacHost` walks
every path with directory descriptors and refuses a symbolic link such an account could have planted (class
docstring), so install never changes, reads or creates a file through one.

Install, in this order:

1. **Account**: the controller's own hidden account and group (`--account`, default `agentci`; decision D-3 (b)) with
   one free ID of at least 600 for both (`dscl . -create`, no password, shell `/usr/bin/false`); an existing account
   is taken as it is. The runner's account (`--runner-account`, default `agentrunner`) must exist; it becomes a member
   of the controller's group, so the runner can give its socket that group and read the spool.
2. **Directories** below `--base` (default `/var/agent-ci`): the base and `log/` (controller, 0750), `spool/`
   (controller, group-readable by the runner: 0750, its archives 0640), `run/` (the runner's socket directory: owned by
   the runner's account, group the controller's, 0750; not under `/var/run`, which macOS empties at boot) and the
   textfile directory of the metrics (`--textfile-dir`, default `<base>/metrics`, controller, 0755).
3. **Configuration** (`--config`, controller, 0600; `repos.py`): the repositories (`--repository
   repo=<owner/name>,org=<uuid>,wg=<uuid>,task=<uuid>,session=<uuid>[,size=<size>]`, repeatable; the fixed task of each
   repository, D-12), `task_url`, `poll_seconds`, `socket` (`<base>/run/ci.sock`), `spool` and `app.key_file`
   (`<base>/app.pem`). An existing configuration keeps its `app` entries (`client_id`, `app_id`, `slug`, `key_file`) and
   the `installation_id` of every repository it names: install never overwrites what `agent-ci setup` wrote. Without
   `--repository` the existing repositories stay.
4. **The runner's switch** `<runner home>/ci/area.json` (`--runner-home`, default `<home of the runner account>/
   .local/share/agent-runner`; runner, 0640): `socket`, `gid` (the controller's group) and `spool`; every other key -
   `merge_gate` above all - stays as it is and is never written by install. The runner reads it at its next start.
5. **Service** `/Library/LaunchDaemons/swiss.dfx.agent-ci.plist` (root, 0644): `agent-ci --config <file>
   --textfile-dir <dir>` as the controller's account, `RunAtLoad`, `KeepAlive`, logs in `<base>/log/`. It is loaded
   only with `--start` (`launchctl bootout` + `bootstrap system`): the controller serves only once `agent-ci setup`
   made the app (`ready`), so the operator starts it after the setup.

Uninstall (`--purge` also removes the app key and the setup state of `agent-ci setup`) unloads the service, removes the
plist if install wrote it, restores the three keys of `area.json` it changed (or removes the file it created),
removes the configuration it created, the membership it added, the account and group it created, the record, and the
directories it created (the record directory last) when they are empty (a directory that still holds files, or a link
in its place, is kept and named).

The system calls go through `Host` (`MacHost` on the device); the tests use a double of it.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import plistlib
import re
import secrets
import stat
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_runner.ci.repos import SIZES, UUID, ConfigError, parse, repo_name
from agent_runner.ci.setup import state_path

DSCL = "/usr/bin/dscl"
LAUNCHCTL = "/bin/launchctl"
LABEL = "swiss.dfx.agent-ci"
PLIST = Path("/Library/LaunchDaemons") / f"{LABEL}.plist"
ACCOUNT = "agentci"
RUNNER_ACCOUNT = "agentrunner"
BASE = Path("/var/agent-ci")
RECORD = "install.json"
RECORD_DIR = Path("/var/db/agent-ci")
"""Root's own directory (root, 0700) of the record: outside the controller's base, which its account owns."""
RUNNER_HOME = Path(".local/share/agent-runner")
AREA = Path("ci") / "area.json"
FIRST_ID = 600
MAX_ID = 2**31 - 1
SOCKET = "ci.sock"
KEY_FILE = "app.pem"
NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
REQUIRED = {"repo", "org", "wg", "task", "session"}
REPOSITORY_KEYS = REQUIRED | {"size"}
_UNLOADED = ("no such process", "could not find service", "not loaded", "not found")


class InstallFailed(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code} {detail}".strip())
        self.code = code
        self.detail = detail


class Host(Protocol):
    """The system calls of install and uninstall (module docstring)."""

    def run(self, argv: Sequence[str]) -> tuple[int, str]: ...

    def read(self, path: Path) -> bytes | None: ...

    def write(self, path: Path, data: bytes, *, mode: int, uid: int, gid: int) -> None: ...

    def mkdir(self, path: Path, *, mode: int, uid: int, gid: int) -> None: ...

    def exists(self, path: Path) -> bool: ...

    def remove(self, path: Path) -> None: ...

    def rmdir(self, path: Path) -> bool: ...

    def euid(self) -> int: ...


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY
NOFOLLOW = DIRECTORY | os.O_NOFOLLOW


@dataclass
class MacHost:
    """`Host` on the device: `dscl`, `launchctl` and the file system as root.

    Root writes into directories that less privileged accounts own (the runner's home, the controller's base), where
    such an account could plant a symbolic link to make root change or read a file elsewhere. Every file operation
    therefore walks the path from `/` with one descriptor per directory (`_parent`): a symbolic link is followed only
    when root (`trusted_uid`) owns it and the directory holding it (the system's own links such as `/var` ->
    `/private/var`); any other link, and a component that is no directory, is refused (`ELOOP`/`ENOTDIR`). The last
    component is then opened, created, renamed or removed relative to that descriptor with `O_NOFOLLOW`, and modes and
    owners are set on the opened descriptor (`fchmod`, `fchown`), never through a path."""

    timeout: float = 30.0
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    trusted_uid: int | None = 0
    """The owner whose symbolic links are followed (root); None follows none (tests)."""

    def run(self, argv: Sequence[str]) -> tuple[int, str]:
        try:
            done = self.runner(list(argv), capture_output=True, text=True, timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            return 127, type(error).__name__
        return done.returncode, done.stdout + done.stderr

    def _step(self, directory: int, name: str) -> int:
        """The descriptor of directory `name` below `directory` (class docstring)."""
        found = os.lstat(name, dir_fd=directory)
        if stat.S_ISLNK(found.st_mode):
            holder = os.fstat(directory)
            if self.trusted_uid is None or found.st_uid != self.trusted_uid or holder.st_uid != self.trusted_uid:
                raise OSError(errno.ELOOP, "symbolic link refused", name)
            return os.open(name, DIRECTORY, dir_fd=directory)
        return os.open(name, NOFOLLOW, dir_fd=directory)

    def _parent(self, path: Path) -> int:
        """A descriptor of the directory holding `path`, walked from `/` (class docstring); the caller closes it."""
        if not path.is_absolute() or ".." in path.parts:
            raise OSError(errno.EINVAL, "absolute path without .. required", str(path))
        current = os.open("/", DIRECTORY)
        try:
            for name in path.parts[1:-1]:
                following = self._step(current, name)
                os.close(current)
                current = following
        except OSError:
            os.close(current)
            raise
        return current

    def read(self, path: Path) -> bytes | None:
        try:
            parent = self._parent(path)
        except FileNotFoundError:
            return None  # a directory on the way is missing (a fresh device); a link or a file there is refused
        try:  # non-blocking: a FIFO planted in place of the file never hangs the installer
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return None
        finally:
            os.close(parent)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read()

    def write(self, path: Path, data: bytes, *, mode: int, uid: int, gid: int) -> None:
        parent = self._parent(path)
        temporary = f".{path.name}.{secrets.token_hex(6)}"
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    os.fchmod(handle.fileno(), mode)
                    os.fchown(handle.fileno(), uid, gid)
                    handle.write(data)
                os.replace(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(temporary, dir_fd=parent)
                raise
        finally:
            os.close(parent)

    def mkdir(self, path: Path, *, mode: int, uid: int, gid: int) -> None:
        parent = self._parent(path)
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(path.name, mode, dir_fd=parent)
            descriptor = os.open(path.name, NOFOLLOW, dir_fd=parent)  # a link or a file in its place is refused
        finally:
            os.close(parent)
        try:
            os.fchown(descriptor, uid, gid)
            os.fchmod(descriptor, mode)
        finally:
            os.close(descriptor)

    def exists(self, path: Path) -> bool:
        return os.path.lexists(path)

    def remove(self, path: Path) -> None:
        parent = self._parent(path)
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path.name, dir_fd=parent)
        finally:
            os.close(parent)

    def rmdir(self, path: Path) -> bool:
        try:
            parent = self._parent(path)
        except FileNotFoundError:
            return True
        except OSError:
            return False  # a link on the way: kept
        try:
            os.rmdir(path.name, dir_fd=parent)
        except FileNotFoundError:
            return True
        except OSError:
            return False  # not empty, or a link or file in its place: kept
        finally:
            os.close(parent)
        return True

    def euid(self) -> int:
        return os.geteuid()


@dataclass(frozen=True)
class Options:
    """The arguments of `agent-ci install` (module docstring)."""

    config: Path
    program: Path
    repositories: tuple[dict[str, str], ...] = ()
    task_url: str | None = None
    poll_seconds: int | None = None
    account: str = ACCOUNT
    runner_account: str = RUNNER_ACCOUNT
    runner_home: Path | None = None
    base: Path = BASE
    textfile_dir: Path | None = None
    start: bool = False
    dry_run: bool = False
    record_dir: Path = RECORD_DIR


def repository_option(text: str) -> dict[str, str]:
    """`repo=<owner/name>,org=<uuid>,wg=<uuid>,task=<uuid>,session=<uuid>[,size=<size>]` as a configuration entry."""
    pairs = [part.partition("=") for part in text.split(",")]
    found = {key.strip(): value.strip() for key, sep, value in pairs if sep}
    if len(found) != len(pairs) or not REQUIRED <= set(found) <= REPOSITORY_KEYS:
        raise InstallFailed("repository_invalid", "repo=,org=,wg=,task=,session= are required, size= is optional")
    if repo_name(found["repo"]) is None or found.get("size", "standard") not in SIZES:
        raise InstallFailed("repository_invalid", "repo or size")
    if not all(UUID.fullmatch(found[key]) for key in ("org", "wg", "task", "session")):
        raise InstallFailed("repository_invalid", "the IDs are UUIDv7")
    entry = {
        "repo": found["repo"],
        "org_id": found["org"],
        "wg_id": found["wg"],
        "task_id": found["task"],
        "session_id": found["session"],
        "size": found.get("size", "standard"),
    }
    return entry


@dataclass
class Step:
    text: str
    apply: Callable[[], None]
    mark: Callable[[], None] | None = None
    """Notes in the record what the step is about to create; the record is written before the step runs."""


@dataclass
class Plan:
    """The steps of one run and what the record keeps."""

    host: Host
    record: dict[str, Any]
    record_path: Path | None = None
    steps: list[Step] = field(default_factory=list)

    def add(self, text: str, apply: Callable[[], None], mark: Callable[[], None] | None = None) -> None:
        self.steps.append(Step(text, apply, mark))

    def save(self) -> None:
        assert self.record_path is not None  # only an install plan marks steps
        self.host.write(self.record_path, _text(self.record), mode=0o600, uid=0, gid=0)

    def execute(self, line: Callable[[str], None], *, dry_run: bool) -> None:
        """Run the steps; before a step that creates something, its mark goes into the record on disk, so a run that
        fails half-way leaves a record of everything it may have created (module docstring)."""
        for step in self.steps:
            line(("would " if dry_run else "+ ") + step.text)
            if dry_run:
                continue
            if step.mark is not None:
                step.mark()
                self.save()
            step.apply()


# -- the directory service --------------------------------------------------------------------------------------------


def _read_attribute(host: Host, record: str, attribute: str) -> str | None:
    """The first value of `attribute` of a local directory record, None when the record or attribute is missing."""
    code, out = host.run([DSCL, ".", "-read", record, attribute])
    if code != 0:
        return None
    text = out.split(":", 1)[1] if ":" in out else ""
    words = text.split()
    return words[0] if words else None


def _members(host: Host, group: str) -> list[str]:
    code, out = host.run([DSCL, ".", "-read", f"/Groups/{group}", "GroupMembership"])
    if code != 0 or ":" not in out:
        return []
    return out.split(":", 1)[1].split()


def _used_ids(host: Host) -> set[int]:
    used: set[int] = set()
    for path, attribute in (("/Users", "UniqueID"), ("/Groups", "PrimaryGroupID")):
        code, out = host.run([DSCL, ".", "-list", path, attribute])
        if code != 0:
            raise InstallFailed("directory_unreadable", path)
        for row in out.splitlines():
            words = row.split()
            if len(words) == 2 and words[1].lstrip("-").isdigit():
                used.add(int(words[1]))
    return used


def _free_id(used: set[int]) -> int:
    ident = FIRST_ID
    while ident in used:
        ident += 1
    return ident


def _ident(text: str | None, what: str) -> int:
    if text is None or not text.isdigit() or not 0 <= int(text) <= MAX_ID:
        raise InstallFailed("directory_unreadable", what)
    return int(text)


def _run_checked(host: Host, argv: Sequence[str]) -> None:
    code, out = host.run(argv)
    if code != 0:
        raise InstallFailed("command_failed", " ".join(argv[:4]) + f": {out.strip()[:200]}")


def _commands(host: Host, commands: Sequence[Sequence[str]]) -> Callable[[], None]:
    def apply() -> None:
        for argv in commands:
            _run_checked(host, argv)

    return apply


# -- install -----------------------------------------------------------------------------------------------------------


def _load_record(host: Host, record_dir: Path) -> dict[str, Any]:
    return _json_file(host, record_dir / RECORD, "record_invalid") or {}


def _json_file(host: Host, path: Path, code: str) -> dict[str, Any] | None:
    raw = host.read(path)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        raise InstallFailed(code, str(path)) from None
    if not isinstance(data, dict):
        raise InstallFailed(code, str(path))
    return data


def _text(data: Mapping[str, Any]) -> bytes:
    return (json.dumps(data, indent=2) + "\n").encode()


def configuration(existing: Mapping[str, Any] | None, options: Options) -> dict[str, Any]:
    """The controller's configuration of `options`, keeping what `agent-ci setup` wrote (module docstring step 3)."""
    data: dict[str, Any] = dict(existing or {})
    app = dict(data["app"]) if isinstance(data.get("app"), dict) else {}
    app.setdefault("key_file", str(options.base / KEY_FILE))
    listed = data.get("repositories")
    kept = {
        str(entry.get("repo", "")).lower(): entry.get("installation_id")
        for entry in (listed if isinstance(listed, list) else [])
        if isinstance(entry, dict)
    }
    if options.repositories:
        repositories = []
        for entry in options.repositories:
            installation = kept.get(entry["repo"].lower())
            repositories.append({**entry, **({} if installation is None else {"installation_id": installation})})
        data["repositories"] = repositories
    data["app"] = app
    data["socket"] = str(options.base / "run" / SOCKET)
    data["spool"] = str(options.base / "spool")
    if options.task_url is not None:
        data["task_url"] = options.task_url
    if options.poll_seconds is not None:
        data["poll_seconds"] = options.poll_seconds
    try:
        parse(data)
    except ConfigError as error:
        raise InstallFailed("config_invalid", error.pointer) from None
    return data


def service_plist(options: Options, textfile_dir: Path) -> dict[str, Any]:
    log = options.base / "log"
    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(options.program),
            "--config",
            str(options.config),
            "--textfile-dir",
            str(textfile_dir),
        ],
        "UserName": options.account,
        "GroupName": options.account,
        "RunAtLoad": True,
        "KeepAlive": True,
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
        "StandardOutPath": str(log / "agent-ci.log"),
        "StandardErrorPath": str(log / "agent-ci.log"),
    }


def _marker(created: dict[str, Any], what: str) -> Callable[[], None]:
    def mark() -> None:
        created[what] = True

    return mark


def _account_steps(plan: Plan, options: Options) -> tuple[int, int]:
    """Module docstring step 1: `(uid, gid)` of the controller's account."""
    host, record, account = plan.host, plan.record, options.account
    created = record.setdefault("created", {"group": False, "user": False, "membership": False})
    uid_text = _read_attribute(host, f"/Users/{account}", "UniqueID")
    gid_text = _read_attribute(host, f"/Groups/{account}", "PrimaryGroupID")
    used = _used_ids(host) if uid_text is None or gid_text is None else set()
    ident = _free_id(used)
    gid = _ident(gid_text, f"group {account}") if gid_text is not None else ident
    if gid_text is None:
        group = f"/Groups/{account}"
        plan.add(
            f"create group {account} (gid {gid})",
            _commands(
                host,
                [
                    [DSCL, ".", "-create", group],
                    [DSCL, ".", "-create", group, "PrimaryGroupID", str(gid)],
                    [DSCL, ".", "-create", group, "RealName", "agent CI controller"],
                    [DSCL, ".", "-create", group, "Password", "*"],
                ],
            ),
            _marker(created, "group"),
        )
    if uid_text is None:
        uid = gid if gid not in used else _free_id(used | {gid})
        user = f"/Users/{account}"
        plan.add(
            f"create account {account} (uid {uid}, gid {gid}, home {options.base})",
            _commands(
                host,
                [
                    [DSCL, ".", "-create", user],
                    [DSCL, ".", "-create", user, "UserShell", "/usr/bin/false"],
                    [DSCL, ".", "-create", user, "RealName", "agent CI controller"],
                    [DSCL, ".", "-create", user, "UniqueID", str(uid)],
                    [DSCL, ".", "-create", user, "PrimaryGroupID", str(gid)],
                    [DSCL, ".", "-create", user, "NFSHomeDirectory", str(options.base)],
                    [DSCL, ".", "-create", user, "IsHidden", "1"],
                    [DSCL, ".", "-create", user, "Password", "*"],
                ],
            ),
            _marker(created, "user"),
        )
    else:
        uid = _ident(uid_text, f"account {account}")
    if options.runner_account not in _members(host, account):
        plan.add(
            f"add {options.runner_account} to group {account}",
            _commands(host, [[DSCL, ".", "-append", f"/Groups/{account}", "GroupMembership", options.runner_account]]),
            _marker(created, "membership"),
        )
    return uid, gid


def _dir(plan: Plan, path: Path, mode: int, owner: tuple[int, int], name: str) -> None:
    created: list[str] = plan.record.setdefault("dirs", [])
    new = not plan.host.exists(path) and str(path) not in created

    def mark() -> None:
        created.append(str(path))

    plan.add(
        f"directory {path} ({name}, {mode:04o})",
        lambda: plan.host.mkdir(path, mode=mode, uid=owner[0], gid=owner[1]),
        mark if new else None,
    )


def _write(
    plan: Plan,
    path: Path,
    data: bytes,
    owner: tuple[int, int, int],
    name: str,
    *,
    mark: Callable[[], None] | None = None,
) -> None:
    """A file of `data` with `owner` = `(mode, uid, gid)`."""
    mode, uid, gid = owner
    plan.add(
        f"write {path} ({name}, {mode:04o})",
        lambda: plan.host.write(path, data, mode=mode, uid=uid, gid=gid),
        mark,
    )


def _setter(record: dict[str, Any], key: str, value: object) -> Callable[[], None]:
    def mark() -> None:
        record[key] = value

    return mark


def _unchanged(record: Mapping[str, Any], options: Options) -> None:
    """The accounts and the base of a later run are those of the record (module docstring): uninstall removes the
    recorded accounts only and takes paths below the recorded base only."""
    for key, name in (("account", options.account), ("runner_account", options.runner_account)):
        if record.get(key, name) != name:
            raise InstallFailed("account_changed", f"{key} {record[key]}")
    if record.get("base", str(options.base)) != str(options.base):
        raise InstallFailed("base_changed", str(record["base"]))


def plan_install(host: Host, options: Options) -> Plan:
    """Every step of `install` (module docstring), nothing applied yet."""
    for name in (options.account, options.runner_account):
        if NAME.fullmatch(name) is None:
            raise InstallFailed("account_invalid", name)
    plan = Plan(host, _load_record(host, options.record_dir), options.record_dir / RECORD)
    _unchanged(plan.record, options)
    plan.record["account"], plan.record["runner_account"] = options.account, options.runner_account
    plan.record.setdefault("base", str(options.base))
    if not host.exists(options.record_dir):
        plan.record["record_dir"] = str(options.record_dir)
    plan.add(
        f"directory {options.record_dir} (root, 0700)",
        lambda: host.mkdir(options.record_dir, mode=0o700, uid=0, gid=0),
    )
    runner_uid = _ident(_read_attribute(host, f"/Users/{options.runner_account}", "UniqueID"), options.runner_account)
    runner_gid = _ident(
        _read_attribute(host, f"/Users/{options.runner_account}", "PrimaryGroupID"), options.runner_account
    )
    runner_home = options.runner_home
    if runner_home is None:
        home = _read_attribute(host, f"/Users/{options.runner_account}", "NFSHomeDirectory")
        if home is None or not home.startswith("/"):
            raise InstallFailed("runner_home_unknown", options.runner_account)
        runner_home = Path(home) / RUNNER_HOME
    recorded = plan.record.get("area")
    if isinstance(recorded, dict) and recorded.get("path") != str(runner_home / AREA):  # the area uninstall restores
        raise InstallFailed("runner_home_changed", str(recorded.get("path")))
    uid, gid = _account_steps(plan, options)
    controller, runner = (uid, gid), (runner_uid, runner_gid)
    textfile_dir = options.textfile_dir or options.base / "metrics"
    textfile_dirs: list[str] = plan.record.setdefault("textfile_dirs", [])
    if str(textfile_dir) not in textfile_dirs:
        textfile_dirs.append(str(textfile_dir))
    _dir(plan, options.base, 0o750, controller, "controller")
    for name, path, mode, owner in (
        ("controller", options.base / "log", 0o750, controller),
        ("spool, group-readable by the runner", options.base / "spool", 0o750, controller),
        ("runner's socket directory", options.base / "run", 0o750, (runner_uid, gid)),
        ("metrics", textfile_dir, 0o755, controller),
        ("runner's CI area", runner_home / "ci", 0o750, runner),
    ):
        _dir(plan, path, mode, owner, name)
    existing = _json_file(host, options.config, "config_invalid")
    config_mark = _setter(plan.record, "config", str(options.config)) if existing is None else None
    text = _text(configuration(existing, options))
    _write(plan, options.config, text, (0o600, *controller), "controller", mark=config_mark)
    area_path = runner_home / AREA
    area = _json_file(host, area_path, "area_invalid")
    area_mark = None
    if "area" not in plan.record:
        previous = None if area is None else {key: area[key] for key in ("socket", "gid", "spool") if key in area}
        area_mark = _setter(plan.record, "area", {"path": str(area_path), "previous": previous, "owner": list(runner)})
    settings = {
        **(area or {}),
        "socket": str(options.base / "run" / SOCKET),
        "gid": gid,
        "spool": str(options.base / "spool"),
    }
    _write(plan, area_path, _text(settings), (0o640, *runner), "runner", mark=area_mark)
    plist_mark = None if host.exists(PLIST) else _setter(plan.record, "plist", True)
    plist = plistlib.dumps(service_plist(options, textfile_dir), sort_keys=True)
    _write(plan, PLIST, plist, (0o644, 0, 0), "root", mark=plist_mark)
    if options.start:
        plan.add(f"load the service {LABEL}", lambda: _bootstrap(host))
    plan.add(f"write {plan.record_path} (root, 0600)", plan.save)
    return plan


def _bootout(host: Host) -> None:
    code, out = host.run([LAUNCHCTL, "bootout", f"system/{LABEL}"])
    if code != 0 and not any(needle in out.lower() for needle in _UNLOADED):
        raise InstallFailed("command_failed", f"launchctl bootout: {out.strip()[:200]}")


def _bootstrap(host: Host) -> None:
    _bootout(host)
    _run_checked(host, [LAUNCHCTL, "bootstrap", "system", str(PLIST)])


# -- uninstall ---------------------------------------------------------------------------------------------------------


def _restore_area(host: Host, path: Path, previous: Mapping[str, Any], owner: Sequence[int]) -> None:
    """The runner's `area.json` with the three keys install changed as they were before it (module docstring)."""
    current = _json_file(host, path, "area_invalid")
    if current is None:
        return
    for key in ("socket", "gid", "spool"):
        current.pop(key, None)
    current.update(previous)
    host.write(path, _text(current), mode=0o640, uid=owner[0], gid=owner[1])


def _area_steps(plan: Plan, area: object) -> None:
    if not isinstance(area, dict) or not isinstance(area.get("path"), str):
        return
    host, path, previous = plan.host, Path(area["path"]), area.get("previous")
    if previous is None:
        plan.add(f"remove {path}", _remover(host, path))
        return
    owner = area.get("owner") or [0, 0]
    plan.add(f"restore socket, gid and spool of {path}", lambda: _restore_area(host, path, previous, owner))


def _directory_steps(plan: Plan, record: Mapping[str, Any]) -> None:
    """Membership, account and group install created, as far as they still exist (a second run finds nothing)."""
    host = plan.host
    account = str(record.get("account", ACCOUNT))
    runner_account = str(record.get("runner_account", RUNNER_ACCOUNT))
    created = record.get("created") or {}
    if created.get("membership") and runner_account in _members(host, account):
        plan.add(
            f"remove {runner_account} from group {account}",
            _commands(host, [[DSCL, ".", "-delete", f"/Groups/{account}", "GroupMembership", runner_account]]),
        )
    if created.get("user") and _read_attribute(host, f"/Users/{account}", "UniqueID") is not None:
        plan.add(f"delete account {account}", _commands(host, [[DSCL, ".", "-delete", f"/Users/{account}"]]))
    if created.get("group") and _read_attribute(host, f"/Groups/{account}", "PrimaryGroupID") is not None:
        plan.add(f"delete group {account}", _commands(host, [[DSCL, ".", "-delete", f"/Groups/{account}"]]))


def _remover(host: Host, path: Path) -> Callable[[], None]:
    return lambda: host.remove(path)


def _inside(path: Path, roots: Sequence[Path]) -> bool:
    """`path` is absolute, has no `..` and is one of `roots` or below one of them."""
    return path.is_absolute() and ".." not in path.parts and any(path == root or root in path.parents for root in roots)


def _checked(record: Mapping[str, Any], base: Path, config: Path, record_dir: Path) -> None:
    """Every path the record names lies where install puts it (module docstring); `record_invalid` otherwise."""
    area = record.get("area")
    area_path = Path(area["path"]) if isinstance(area, dict) and isinstance(area.get("path"), str) else None
    if area_path is not None and (not _inside(area_path, [area_path.parent]) or area_path.parts[-2:] != AREA.parts):
        raise InstallFailed("record_invalid", "area")
    if isinstance(record.get("config"), str) and Path(record["config"]) != config:
        raise InstallFailed("record_invalid", "config")
    textfiles = [Path(text) for text in record.get("textfile_dirs") or [] if isinstance(text, str)]
    roots = [base, record_dir, *textfiles, *([] if area_path is None else [area_path.parent])]
    for text in record.get("dirs") or []:
        if not isinstance(text, str) or not _inside(Path(text), roots):
            raise InstallFailed("record_invalid", "dirs")


def plan_uninstall(host: Host, base: Path, config: Path, *, purge: bool, record_dir: Path = RECORD_DIR) -> Plan:
    """Every step of `uninstall` (module docstring), nothing applied yet."""
    record = _load_record(host, record_dir)
    if not record:
        raise InstallFailed("nothing_installed", str(record_dir / RECORD))
    _checked(record, base, config, record_dir)
    plan = Plan(host, record)
    plan.add(f"unload the service {LABEL}", lambda: _bootout(host))
    removed: list[Path] = [PLIST] if record.get("plist") else []
    for path in removed:
        plan.add(f"remove {path}", _remover(host, path))
    _area_steps(plan, record.get("area"))
    removed = [config] if isinstance(record.get("config"), str) else []
    removed += [base / KEY_FILE, state_path(config)] if purge else []
    for path in removed:
        plan.add(f"remove {path}", _remover(host, path))
    _directory_steps(plan, record)
    plan.add(f"remove {record_dir / RECORD}", _remover(host, record_dir / RECORD))
    dirs = list(record.get("dirs") or [])
    if isinstance(record.get("record_dir"), str):
        dirs.insert(0, str(record_dir))  # created first, removed last
    for text in reversed(dirs):
        directory = Path(text)

        def remove_dir(directory: Path = directory) -> None:
            if not host.rmdir(directory):
                raise _Kept(directory)

        plan.add(f"remove directory {directory} when empty", remove_dir)
    return plan


class _Kept(Exception):
    def __init__(self, path: Path) -> None:
        super().__init__(str(path))
        self.path = path


def run_uninstall(plan: Plan, line: Callable[[str], None], *, dry_run: bool) -> None:
    """Execute the uninstall plan; a directory that is not empty is kept and named, the rest goes on."""
    for step in plan.steps:
        line(("would " if dry_run else "+ ") + step.text)
        if dry_run:
            continue
        try:
            step.apply()
        except _Kept as kept:
            line(f"kept {kept.path} (not empty)")


def _reason(error: Exception) -> str:
    """The code and detail of a refusal; for a failure of the file system its class (no path content)."""
    if isinstance(error, InstallFailed):
        return f"{error.code} {error.detail}".rstrip()
    return type(error).__name__


def install(options: Options, line: Callable[[str], None], host: Host | None = None) -> int:
    """`agent-ci install` (module docstring): 0 when done (or printed with `--dry-run`), 1 when refused."""
    system = host or MacHost()
    if system.euid() != 0 and not options.dry_run:
        line("agent-ci install: run it as root (sudo)")
        return 1
    try:
        plan = plan_install(system, options)
        plan.execute(line, dry_run=options.dry_run)
    except (InstallFailed, OSError) as error:
        line(f"agent-ci install failed: {_reason(error)}")
        return 1
    line("agent-ci install: dry run, nothing changed" if options.dry_run else "agent-ci install: done")
    return 0


def uninstall(
    base: Path,
    config: Path,
    line: Callable[[str], None],
    *,
    purge: bool,
    dry_run: bool,
    host: Host | None = None,
    record_dir: Path = RECORD_DIR,
) -> int:
    """`agent-ci uninstall` (module docstring)."""
    system = host or MacHost()
    if system.euid() != 0 and not dry_run:
        line("agent-ci uninstall: run it as root (sudo)")
        return 1
    try:
        plan = plan_uninstall(system, base, config, purge=purge, record_dir=record_dir)
        run_uninstall(plan, line, dry_run=dry_run)
    except (InstallFailed, OSError) as error:
        line(f"agent-ci uninstall failed: {_reason(error)}")
        return 1
    line("agent-ci uninstall: dry run, nothing changed" if dry_run else "agent-ci uninstall: done")
    return 0
