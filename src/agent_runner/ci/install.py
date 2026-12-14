"""`agent-ci install` and `agent-ci uninstall`: the CI controller on a macOS pool device (spec 16 section 18.7).

The operator runs `sudo <python> -m agent_runner.ci.controller --config <file> install ...` once per pool device
(passwordless `sudo`), with any interpreter that can import this package (a console script `agent-ci` is not assumed);
every step is idempotent, so a second run changes only what differs. `--dry-run` prints every step and changes nothing
(it reads the directory service only; as root it also runs the checks of the program below as the controller's
account, which change nothing). What install creates is recorded in `/var/db/agent-ci/install.json` (root's
own directory, 0700, outside the base the controller's account owns, so that account cannot rewrite what root removes
later), written **before** each step that creates something: a run that fails half-way leaves a record of everything
it may have created, a second run goes on from there (with the same `--account`, `--runner-account`, `--base`,
runner home and `--program-dir`; another account is refused as `account_changed`, another base as `base_changed`,
another runner home as `runner_home_changed`, another program directory as `program_dir_changed`, all before anything
changes, so the record never names an account install did not create or a path uninstall would refuse), and
`uninstall` removes exactly what the record names and nothing else - and only paths where install puts them (the
configuration given, below the base, the record directory, a recorded textfile directory, the runner's `ci/` directory
or a program environment below the recorded program directory; `record_invalid` otherwise).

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
   the runner's account, group the controller's, 0750; not under `/var/run`, which macOS empties at boot), `images/`
   (the image archives of builds, ADR-865: owned by the runner's account, group the controller's, 0770, so the runner
   writes an archive and the controller reads and deletes it), `registry/` (the registry tokens of `agent-ci registry
   set`: controller, 0700) and the textfile directory of the metrics (`--textfile-dir`, default `<base>/metrics`,
   controller, 0755).
3. **Configuration** (`--config`, controller, 0600; `repos.py`): the repositories (`--repository
   repo=<owner/name>,org=<uuid>,wg=<uuid>,task=<uuid>,session=<uuid>[,statuses=<mode>][,reports=<mode>]
   [,release=<head>><base>]...[,build=<branch>><image>:<tag>]...[,build_cpus=<cores>]`, repeatable; the fixed task of
   each repository, D-12; `statuses=` the commit statuses of its heads, `checks`, `both` (default) or `aggregate` of
   `repos.py`; `reports=` how the results reach GitHub, `statuses`, `check_runs` or `both` of `repos.py`; `release=`
   repeatable, the release rules of `repos.py`, e.g. `release=develop>main`; `build=` repeatable, the build rules of
   `repos.py`, e.g. `build=develop>example-org/example-api:beta`, a rule on `main` or `master` refused as
   `build_branch_production`; `build_cpus=` the cores of a build's VM, required with `build=` (a VM size is the
   number of CPU cores, one of the sizes of `agent_runner.vm_size`; the checks name their own `cpus` in
   `.agent/ci.json`, so an entry names no size for them, and the former `size=` is refused `vm_size_invalid`)),
   `task_url`, `poll_seconds`,
   `socket` (`<base>/run/ci.sock`), `spool`, `images` (`<base>/images`), `app.key_file` (`<base>/app.pem`) and, once a
   repository has build rules, the entry of Docker Hub in `registries` (`credential_file`
   `<base>/registry/registry-1.docker.io.json`, `token_host` `auth.docker.io`; an existing entry stays). An existing
   configuration keeps its `app` entries (`client_id`, `app_id`, `slug`, `key_file`) and the `installation_id` of
   every repository it names: install never overwrites what `agent-ci setup` wrote. Without `--repository` the
   existing repositories stay.
4. **The runner's switch** `<runner home>/ci/area.json` (`--runner-home`, default `<home of the runner account>/
   .local/share/agent-runner`; runner, 0640): `socket`, `gid` (the controller's group), `spool` and `images`; every
   other key - `merge_gate` above all - stays as it is and is never written by install. The runner reads it at its next
   start.
5. **Program**: what the service starts. With `--source <commit|path>` install provisions the controller's own
   program environment: a virtual environment `<program dir>/<id>` (`--program-dir`, default `/usr/local/agent-ci`:
   root, group the controller's, 0750; outside the base, which the controller's account owns and could rename, and
   outside the runner's home, whose checkout, `.venv` and interpreter the controller cannot read) made by root with an
   interpreter the controller's account can run (`--python`, else the first usable of `PYTHONS`; refused as
   `python_unusable`, with the way to provide one (`PYTHON_HINT`; install downloads nothing), when none is: missing,
   below the runner's home, owned by the runner's or the controller's account, or not starting as the controller's
   account with Python 3.11 or later), and the package installed into it
   with `pip` and the extra the controller needs (`EXTRA`) from the commit of this repository
   (`dfx-agent[platform] @ git+<SOURCE_URL>@<commit>`) or from a checkout (`<checkout>[platform]`) outside the
   runner's home whose real path and every directory above it are root's and writable by nobody else
   (`profiling.install.check_tree`) and every entry below it too, found by `lstat` without following a link, a link
   leading to a place inside the checkout (`source_untrusted` with the first path that is not). Everything in the
   environment belongs to root, so the service cannot rewrite its own program. A build that fails, or whose program
   the controller's account cannot run, is removed again (rollback) and the plist stays as it was; a later run with
   the same commit reuses the environment, another commit or a path builds a new one. Environments are removed only
   by a run with `--start`, after the service was loaded: every one except the loaded one and the one made before it
   (the fallback). A run without `--start` removes none, since the plist has `RunAtLoad` and launchd runs whatever it
   names after a reboot, loaded by `--start` or not. `--start` also records the environment it loaded (`loaded`).
   `--program-dir` is checked before anything is recorded (`program_dir_invalid`): absolute, without `..`, at least
   two levels below `/` (the shape the record reader takes), outside the base and the runner's homes and holding none
   of them, its parent existing, and the directory (when it exists) and every directory above it root's and writable
   by nobody else. Without `--source` the service starts `--program`, else the program the record names as the one
   the plist starts (`service_program`, written with every plist: a run that changes only the configuration keeps the
   program, and says so), else - for a record from before `service_program` - the recorded environment, else this
   interpreter (`<python> -m agent_runner.ci.controller`); a `--start` that loads no environment of install drops
   `loaded`. In every case install runs the program as the controller's account (its uid and group, also before the
   account exists) with the plist's own arguments and `--help` before anything changes, or right after the build: it
   refuses `program_not_executable` when that does not end with 0 (a bare interpreter refuses `--config`; mode bits
   alone do not show a home or an interpreter the account cannot reach) and `program_not_controller` when the answer
   is not the controller's usage (`CONTROLLER_USAGE`).
6. **Service** `/Library/LaunchDaemons/swiss.dfx.agent-ci.plist` (root, 0644): the program with `--config <file>
   --textfile-dir <dir>` as the controller's account, `RunAtLoad`, `KeepAlive`, logs in `<base>/log/`. It is loaded
   only with `--start` (`launchctl bootout` + `bootstrap system`): the controller serves only once `agent-ci setup`
   made the app (`ready`), so the operator starts it after the setup. `bootout` returns before launchd has removed
   the service, so install waits until `launchctl print` no longer knows it and, while launchd answers a bootstrap
   with `5: Input/output error`, waits again and tries anew - the window and the attempts of the firewall watcher's
   reload for the same race (`workvm.firewall`: `UNLOAD_POLLS` polls `POLL_SECONDS` apart, `BOOTSTRAP_ATTEMPTS`
   attempts). A load that still fails is
   `service_not_loaded`: the message says that the service is NOT running and names the command that loads it; the
   plist and the record stay written (without `loaded`), so a second `install --start` or that command loads it and
   `uninstall` removes it.

Every refusal and failure of `install` and `uninstall` ends the command with exit status 1 (2 for an option the parser
or `--repository` refuses); only a run that is done, or a dry run, ends with 0.

Uninstall (`--purge` also removes the app key, the setup state of `agent-ci setup` and the registry tokens of `agent-ci
registry set` the configuration names below `<base>/registry/`) unloads the service, removes the plist if install
wrote it, restores the keys of `area.json` it changed (`AREA_KEYS`, or removes the file it created), removes the
configuration it created, the program environments it built, the membership it added, the account and group it
created, the record, and the directories it created (the record directory last) when they are empty (a directory that
still holds files, or a link in its place, is kept and named - `registry/` with a token in it without `--purge`).

`agent-ci --config <file> registry set --host <host> --username <name>` (as root, after install; ADR-865 section 5)
writes the registry token of a registry the configuration names (`registries`) for the build rules' images: the token
is read from standard input (never from an argument), checked once at the registry's token service for every image of
the build rules at that registry (`publish.Publisher.check_token`), and only then written as `{"username", "token"}`
to the configuration's `credential_file` (which must lie in `<base>/registry/`; controller, 0600, in the directory
0700 of the controller's account). Nothing prints or logs the token.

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
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_runner.ci.publish import Publisher, PublishError
from agent_runner.ci.repos import (
    PRODUCTION_CODE,
    REGISTRY,
    REGISTRY_TOKEN_HOST,
    REPORT_DEFAULT,
    REPORT_MODES,
    SIZE_CODE,
    STATUS_DEFAULT,
    STATUS_MODES,
    UUID,
    ConfigError,
    CpusInvalid,
    Registry,
    builds_of,
    cpus_of,
    names_gone,
    parse,
    releases_of,
    repo_name,
)
from agent_runner.ci.setup import state_path
from agent_runner.install.release import COMMIT_RE
from agent_runner.workvm.firewall import BOOTSTRAP_ATTEMPTS, LAUNCHD_NOT_FOUND, UNLOAD_POLLS, until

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
IMAGES = "images"
REGISTRY_DIR = "registry"
AREA_KEYS = ("socket", "gid", "spool", "images")
"""The keys of the runner's `area.json` install writes and uninstall restores."""
USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,254}")
"""The account name of a registry token (`registry set`)."""
NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
REQUIRED = {"repo", "org", "wg", "task", "session"}
REPOSITORY_KEYS = REQUIRED | {"statuses", "reports", "build_cpus"}
_UNLOADED = ("no such process", "could not find service", "not loaded", "not found")
_BUSY = ("input/output error",)
"""What launchd answers a `bootstrap` while the booted-out service is still going (module docstring step 6)."""
CONTROLLER_USAGE = "usage: agent-ci "
"""The first words of the controller's `--help` (its parser's `prog`): what only the controller answers."""
PYTHON_HINT = (
    "install --source needs Python 3.11 or later outside the runner's home and owned by neither the runner's nor the "
    "controller's account, as --python <path> or one of the paths above; runbook "
    "docs/platform/runbooks/ci-controller.md, section 1.1, installs the python.org framework, which root owns"
)
"""The way out `python_unusable` names; install itself never downloads an interpreter."""
PROGRAM_HINT = (
    "; --program names an executable that is the controller itself (such as <env>/bin/agent-ci), never a bare "
    "interpreter; --source builds one"
)
"""What a refused `--program` adds to its reason."""
SERVICE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
"""`PATH` of the service (plist) and of the checks run as the controller's account."""
MODULE = "agent_runner.ci.controller"
PROGRAM_DIR = Path("/usr/local/agent-ci")
"""The controller's program environments (root, group the controller's, 0750; module docstring step 5)."""
SOURCE_URL = "https://github.com/DFXswiss/agent"
DISTRIBUTION = "dfx-agent"
EXTRA = "platform"
"""The extra the controller needs (`pyproject.toml`): `agent_runner.ci.controller` imports `psycopg_pool` through the
runner's metrics and store at import time, and only the extra `platform` installs it."""
PYTHONS = (
    Path("/opt/homebrew/bin/python3"),
    Path("/usr/local/bin/python3"),
    Path("/Library/Frameworks/Python.framework/Versions/Current/bin/python3"),
    Path("/usr/bin/python3"),
)
"""The interpreters tried in this order when `--python` is not given."""
PYTHON_CHECK = "import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
"""What the interpreter of a program environment must do as the controller's account (`requires-python`)."""
PIP_INSTALL = ("-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check")
BUILD_TIMEOUT = 1800.0
"""Seconds for `python -m venv` and `pip install` of a program environment (a download and a build)."""
ENV_ID = re.compile(r"[0-9a-z][0-9a-z-]{0,63}")


class InstallFailed(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code} {detail}".strip())
        self.code = code
        self.detail = detail


class Host(Protocol):
    """The system calls of install and uninstall (module docstring)."""

    def run(self, argv: Sequence[str], *, timeout: float | None = None) -> tuple[int, str]: ...

    def run_as(self, argv: Sequence[str], *, uid: int, gid: int) -> tuple[int, str]:
        """`argv` with the user ID `uid` and the group `gid` only (also when no account has them yet), in `/`, with
        the `PATH` of the service."""
        ...

    def resolve(self, path: Path) -> tuple[Path, int, int] | None:
        """The real path of `path` with its owner and mode, None when it does not exist."""
        ...

    def remove_tree(self, path: Path) -> None:
        """`path` and everything below it (a missing path is fine), walked like every other file operation."""
        ...

    def untrusted(self, path: Path, *, below: bool = True) -> Path | None:
        """None when the real directory `path`, every directory above it and (with `below`) every entry below it are
        root's and writable by nobody else (a symbolic link below it: root's and leading to a place inside it), else
        the first path that is not (`path` itself for a directory above it)."""
        ...

    def sleep(self, seconds: float) -> None:
        """Wait `seconds` (install is a command of its own; nothing else runs meanwhile)."""
        ...

    def read(self, path: Path) -> bytes | None: ...

    def write(self, path: Path, data: bytes, *, mode: int, uid: int, gid: int) -> None: ...

    def mkdir(self, path: Path, *, mode: int, uid: int, gid: int) -> None: ...

    def exists(self, path: Path) -> bool: ...

    def remove(self, path: Path) -> None: ...

    def rmdir(self, path: Path) -> bool: ...

    def euid(self) -> int: ...


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY
NOFOLLOW = DIRECTORY | os.O_NOFOLLOW


def _owned(found: os.stat_result, entry: Path, top: Path, owner: int) -> bool:
    """An entry below the checkout `top` of `--source` (its `lstat`): `owner`'s, and a symbolic link leading to a place
    inside `top`, anything else writable by nobody else (the mode of a link means nothing)."""
    if found.st_uid != owner:
        return False
    if stat.S_ISLNK(found.st_mode):
        target = Path(os.path.realpath(entry))
        return target == top or top in target.parents
    return not found.st_mode & 0o022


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
    top: Path = Path("/")
    """Where `trusted` stops going up (tests: their temporary directory)."""
    sleeper: Callable[[float], None] = time.sleep

    def sleep(self, seconds: float) -> None:
        self.sleeper(seconds)

    def run(self, argv: Sequence[str], *, timeout: float | None = None) -> tuple[int, str]:
        return self._call(argv, timeout=timeout or self.timeout)

    def run_as(self, argv: Sequence[str], *, uid: int, gid: int) -> tuple[int, str]:
        return self._call(
            argv,
            timeout=self.timeout,
            user=uid,
            group=gid,
            extra_groups=[gid],
            cwd="/",
            env={"PATH": SERVICE_PATH},
        )

    def _call(self, argv: Sequence[str], *, timeout: float, **extra: Any) -> tuple[int, str]:
        try:
            done = self.runner(list(argv), capture_output=True, text=True, timeout=timeout, check=False, **extra)
        except (OSError, subprocess.TimeoutExpired) as error:
            return 127, type(error).__name__
        return done.returncode, done.stdout + done.stderr

    def resolve(self, path: Path) -> tuple[Path, int, int] | None:
        try:
            real = os.path.realpath(path, strict=True)
            found = os.stat(real)
        except OSError:
            return None
        return Path(real), found.st_uid, stat.S_IMODE(found.st_mode)

    def remove_tree(self, path: Path) -> None:
        try:
            parent = self._parent(path)
        except FileNotFoundError:
            return
        try:
            shutil.rmtree(path.name, dir_fd=parent)  # by descriptors: a link below is removed, never followed
        except FileNotFoundError:
            pass
        finally:
            os.close(parent)

    def untrusted(self, path: Path, *, below: bool = True) -> Path | None:
        """`profiling.install.check_tree` (the check of the profiler's wrapper folder) on `path` up to `top`, then
        (with `below`) every entry below `path` by `lstat`, never following a link (`Host.untrusted`)."""
        from agent_runner.errors import RunnerError  # noqa: PLC0415
        from agent_runner.profiling.install import check_tree  # noqa: PLC0415 - only `--source` needs it

        owner = 0 if self.trusted_uid is None else self.trusted_uid
        try:
            check_tree(path, root_uid=owner, top=self.top)
        except (RunnerError, OSError):
            return path
        if not below:
            return None

        def refuse(error: OSError) -> None:
            raise error

        current = path
        try:
            for directory, dirnames, filenames in os.walk(path, onerror=refuse):  # links are listed, never entered
                dirnames.sort()
                for name in sorted([*dirnames, *filenames]):
                    current = Path(directory) / name
                    if not _owned(os.lstat(current), current, path, owner):
                        return current
        except OSError:
            return current
        return None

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
    program: tuple[str, ...] | None = None
    """`--program`: what the service starts; None: the program the record names (`service_program`), else the recorded
    program environment, else this interpreter."""
    source: str | None = None
    """`--source <commit|path>`: build the controller's own program environment (module docstring step 5)."""
    python: Path | None = None
    program_dir: Path = PROGRAM_DIR
    repositories: tuple[dict[str, Any], ...] = ()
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


def _builds_option(texts: Sequence[str]) -> list[dict[str, str]]:
    """The build rules of `build=<branch>><image>:<tag>` (`repository_option`)."""
    rules = []
    for text in texts:
        branch, arrow, target = text.partition(">")
        image, colon, tag = target.rpartition(":")
        if not arrow or not colon:
            raise InstallFailed("repository_invalid", "build=<branch>><image>:<tag>")
        rules.append({"branch": branch, "image": image, "tag": tag})
    try:
        builds_of(rules, "build")
    except ConfigError as error:
        if error.code == PRODUCTION_CODE:
            raise InstallFailed(PRODUCTION_CODE, "main and master are built by no build rule") from None
        raise InstallFailed(
            "repository_invalid", "build=<branch>><namespace>/<name>:<tag>, each branch and image tag once"
        ) from None
    return rules


def _no_size_option(found: Mapping[str, str]) -> None:
    """The former `size=` of `repository_option` is refused `vm_size_invalid`: each check names its own `cpus`."""
    if "size" in found:
        raise InstallFailed(SIZE_CODE, f"size=: {names_gone(found['size']).message}")


def _build_cpus_option(found: Mapping[str, str], builds: Sequence[str]) -> int | None:
    """`build_cpus=` of `repository_option`: the cores of a build's VM, required with `build=` (`vm_size_invalid`)."""
    text = found.get("build_cpus")
    if text is None and not builds:
        return None
    try:
        return cpus_of(None if text is None else int(text) if text.isdigit() else text)
    except CpusInvalid as refused:
        raise InstallFailed(SIZE_CODE, f"build_cpus=: {refused.message}") from None


def repository_option(text: str) -> dict[str, Any]:
    """`repo=<owner/name>,org=<uuid>,wg=<uuid>,task=<uuid>,session=<uuid>[,statuses=<mode>]
    [,release=<head>><base>]...[,build=<branch>><image>:<tag>]...[,build_cpus=<cores>]` as a configuration entry;
    `release=` may repeat (the release rules of `repos.py`, e.g. `release=develop>main`), `build=` too (the build rules
    of `repos.py`, e.g. `build=develop>example-org/example-api:beta`), `statuses=` is `checks`, `both` or `aggregate`
    (`repos.STATUS_MODES`), `reports=` is `statuses`, `check_runs` or `both` (`repos.REPORT_MODES`, ADR-871 section
    10), `build_cpus=` the cores of a build's VM (required with `build=`). The former `size=` is refused with
    `vm_size_invalid`: every check names its own `cpus` in `.agent/ci.json`."""
    pairs = [part.partition("=") for part in text.split(",")]
    repeated = ("release", "build")
    rules = [value.strip() for key, sep, value in pairs if sep and key.strip() == "release"]
    builds = [value.strip() for key, sep, value in pairs if sep and key.strip() == "build"]
    found = {key.strip(): value.strip() for key, sep, value in pairs if sep and key.strip() not in repeated}
    _no_size_option(found)
    if len(found) + len(rules) + len(builds) != len(pairs) or not REQUIRED <= set(found) <= REPOSITORY_KEYS:
        raise InstallFailed(
            "repository_invalid",
            "repo=,org=,wg=,task=,session= are required, statuses=, reports=, release=, build= and build_cpus= are "
            "optional",
        )
    if repo_name(found["repo"]) is None:
        raise InstallFailed("repository_invalid", "repo")
    if found.get("statuses", STATUS_DEFAULT) not in STATUS_MODES:
        raise InstallFailed("repository_invalid", "statuses=checks|both|aggregate")
    if found.get("reports", REPORT_DEFAULT) not in REPORT_MODES:
        raise InstallFailed("repository_invalid", "reports=statuses|check_runs|both")
    if not all(UUID.fullmatch(found[key]) for key in ("org", "wg", "task", "session")):
        raise InstallFailed("repository_invalid", "the IDs are UUIDv7")
    releases = [dict(zip(("head", "base"), rule.partition(">")[::2], strict=True)) for rule in rules]
    try:
        if any(rule.count(">") != 1 for rule in rules):
            raise ConfigError("release")
        releases_of(releases, "release")
    except ConfigError:
        raise InstallFailed("repository_invalid", "release=<head branch>><base branch>, each once") from None
    build_rules = _builds_option(builds)
    build_cpus = _build_cpus_option(found, builds)
    entry: dict[str, Any] = {
        "repo": found["repo"],
        "org_id": found["org"],
        "wg_id": found["wg"],
        "task_id": found["task"],
        "session_id": found["session"],
    }
    if build_cpus is not None:
        entry["build_cpus"] = build_cpus
    if "statuses" in found:
        entry["statuses"] = found["statuses"]
    if "reports" in found:
        entry["reports"] = found["reports"]
    if releases:
        entry["releases"] = releases
    if build_rules:
        entry["builds"] = build_rules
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
    data["images"] = str(options.base / IMAGES)
    entries = data.get("repositories")
    if isinstance(entries, list) and any(isinstance(entry, dict) and entry.get("builds") for entry in entries):
        registries = dict(data["registries"]) if isinstance(data.get("registries"), dict) else {}
        registries.setdefault(
            REGISTRY,
            {
                "credential_file": str(options.base / REGISTRY_DIR / f"{REGISTRY}.json"),
                "token_host": REGISTRY_TOKEN_HOST,
            },
        )
        data["registries"] = registries
    if options.task_url is not None:
        data["task_url"] = options.task_url
    if options.poll_seconds is not None:
        data["poll_seconds"] = options.poll_seconds
    try:
        parse(data)
    except ConfigError as error:
        raise InstallFailed("config_invalid", error.pointer) from None
    return data


def service_plist(options: Options, program: Sequence[str], textfile_dir: Path) -> dict[str, Any]:
    log = options.base / "log"
    return {
        "Label": LABEL,
        "ProgramArguments": [
            *program,
            "--config",
            str(options.config),
            "--textfile-dir",
            str(textfile_dir),
        ],
        "UserName": options.account,
        "GroupName": options.account,
        "RunAtLoad": True,
        "KeepAlive": True,
        "EnvironmentVariables": {"PATH": SERVICE_PATH},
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
    program = _program_record(record)
    if program is not None and program[0] != options.program_dir:
        raise InstallFailed("program_dir_changed", str(program[0]))


# -- the program the service starts (module docstring step 5) ---------------------------------------------------------


@dataclass
class Program:
    """What the service starts, the name of its program environment (None: no environment of install) and the mark of
    the plist step (the environment becomes current)."""

    argv: tuple[str, ...]
    env: str | None = None
    mark: Callable[[], None] | None = None


def _program_record(record: Mapping[str, Any]) -> tuple[Path, list[str]] | None:
    """The recorded program directory and environments; `record_invalid program` for any other shape or a path
    install never uses (absolute, no `..`, at least two levels below `/`, environment names of `ENV_ID`)."""
    entry = record.get("program")
    if entry is None:
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("dir"), str) or not isinstance(entry.get("envs"), list):
        raise InstallFailed("record_invalid", "program")
    directory, envs = Path(entry["dir"]), entry["envs"]
    if not _program_dir_shape(directory):
        raise InstallFailed("record_invalid", "program")
    if not all(isinstance(name, str) and ENV_ID.fullmatch(name) for name in envs):
        raise InstallFailed("record_invalid", "program")
    if any(entry.get(key) is not None and entry[key] not in envs for key in ("current", "loaded")):
        raise InstallFailed("record_invalid", "program")
    return directory, envs


def _program_dir_shape(directory: Path) -> bool:
    """A program directory install uses: absolute, without `..`, at least two levels below `/`."""
    return directory.is_absolute() and ".." not in directory.parts and len(directory.parts) >= 3


def _check_program_dir(host: Host, directory: Path, roots: Sequence[Path]) -> None:
    """`--program-dir` before anything is recorded (module docstring step 5): the shape the record reader takes, outside
    the base and the runner's homes (`roots`) and holding none of them, and the directory (when it exists) and every
    directory above it root's and writable by nobody else, so no other account can rename or swap it."""
    if not _program_dir_shape(directory):
        raise InstallFailed("program_dir_invalid", f"{directory} (absolute, without .., two levels below / at least)")
    if _inside(directory, roots) or any(_inside(root, [directory]) for root in roots):
        raise InstallFailed("program_dir_invalid", f"{directory} (inside the base or a runner's home, or holds one)")
    parent = host.resolve(directory.parent)
    if parent is None:
        raise InstallFailed("program_dir_invalid", str(directory.parent))
    real = parent[0] / directory.name
    offending = host.untrusted(real if host.exists(real) else parent[0], below=False)
    if offending is not None:
        raise InstallFailed("program_dir_invalid", f"{offending} (not root's alone, or a directory above it is not)")


def _service_program(record: Mapping[str, Any]) -> tuple[str, ...] | None:
    """The program the plist names (`service_program`, written with the plist; module docstring step 5), None for a
    record without one; `record_invalid service_program` for any other shape than absolute program and its words."""
    argv = record.get("service_program")
    if argv is None:
        return None
    words = argv if isinstance(argv, list) and argv else [""]
    if not all(isinstance(word, str) and word for word in words) or not words[0].startswith("/"):
        raise InstallFailed("record_invalid", "service_program")
    return tuple(words)


def _env_program(env: Path) -> tuple[str, ...]:
    """The service's program in the environment `env`: its interpreter with the module, no console script."""
    return (str(env / "bin" / "python"), "-m", MODULE)


def _last_line(code: int, out: str) -> str:
    lines = out.strip().splitlines()
    return f"exit {code}: {lines[-1][:200]}" if lines else f"exit {code}"


def _runs(host: Host, argv: Sequence[str], controller: tuple[int, int]) -> str | None:
    """None when `argv` ends with 0 as the controller's account, else why not."""
    code, out = host.run_as(argv, uid=controller[0], gid=controller[1])
    return None if code == 0 else _last_line(code, out)


def _check_program(
    host: Host, argv: Sequence[str], controller: tuple[int, int], arguments: Sequence[str], hint: str = ""
) -> None:
    """The service's program is the controller and starts as the controller's account (module docstring step 5): with
    the plist's own `arguments` and `--help` it ends with 0 and answers the controller's usage (`CONTROLLER_USAGE`).
    A bare interpreter refuses `--config` (`unknown option`), another program does not answer that usage. `hint`
    follows the reason (for `--program`)."""
    code, out = host.run_as([*argv, *arguments, "--help"], uid=controller[0], gid=controller[1])
    if code != 0:
        raise InstallFailed("program_not_executable", f"{argv[0]} ({_last_line(code, out)}){hint}")
    if not out.lstrip().startswith(CONTROLLER_USAGE):
        raise InstallFailed("program_not_controller", f"{argv[0]} (no `{CONTROLLER_USAGE.strip()}` on --help){hint}")


def _python_unusable(
    host: Host, python: Path, controller: tuple[int, int], owners: set[int], homes: Sequence[Path]
) -> str | None:
    """None when `python` can be the interpreter of a program environment, else why not (module docstring step 5)."""
    found = host.resolve(python)
    if found is None:
        return "missing"
    real, owner, _mode = found
    if _inside(real, homes):
        return "below the runner's home"
    if owner in owners:
        return f"owned by uid {owner}"
    reason = _runs(host, [str(python), "-I", "-c", PYTHON_CHECK], controller)
    return None if reason is None else f"not Python 3.11 with venv as the controller's account ({reason})"


def _python(
    host: Host, options: Options, controller: tuple[int, int], owners: set[int], homes: Sequence[Path], *, checked: bool
) -> Path:
    """`--python`, else the first usable of `PYTHONS`; unchecked only in a dry run without root."""
    candidates = [options.python] if options.python is not None else [path for path in PYTHONS if host.exists(path)]
    reasons: list[str] = []
    for candidate in candidates:
        reason = _python_unusable(host, candidate, controller, owners, homes) if checked else None
        if reason is None:
            return candidate
        reasons.append(f"{candidate}: {reason}")
    tried = "; ".join(reasons) or "none of " + ", ".join(map(str, PYTHONS))
    raise InstallFailed("python_unusable", f"{tried}; {PYTHON_HINT}")


def _source(host: Host, text: str, homes: Sequence[Path]) -> tuple[str, str]:
    """The `pip` requirement of `--source` and the prefix of its environment's name: a full commit of this
    repository, or a checkout outside the runner's home whose real path, every directory above it and every entry
    below it are root's alone (`Host.untrusted`), so no other account can swap or change what root's `pip install`
    builds; `source_untrusted` names the first path that is not."""
    if COMMIT_RE.fullmatch(text):
        return f"{DISTRIBUTION}[{EXTRA}] @ git+{SOURCE_URL}@{text}", text[:12]
    found = host.resolve(Path(text)) if text.startswith("/") else None
    if found is None:
        raise InstallFailed("source_invalid", "a full commit SHA or the absolute path of a checkout")
    real = found[0]
    offending = real if _inside(real, homes) else host.untrusted(real)
    if offending is not None:
        raise InstallFailed("source_untrusted", str(offending))
    return f"{real}[{EXTRA}]", "path"


def _build(plan: Plan, python: Path, requirement: str, env: Path, check: Callable[[], None]) -> None:
    """`python -m venv` and `pip install` into `env`, then `check`; a failure removes `env` again (rollback)."""
    host = plan.host
    try:
        for argv in ([str(python), "-m", "venv", str(env)], [str(env / "bin" / "python"), *PIP_INSTALL, requirement]):
            code, out = host.run(argv, timeout=BUILD_TIMEOUT)
            if code != 0:
                raise InstallFailed("program_build_failed", f"{' '.join(argv[1:4])} ({_last_line(code, out)})")
        check()
    except (InstallFailed, OSError):
        host.remove_tree(env)
        plan.record["program"]["envs"].remove(env.name)
        plan.save()
        raise


def _program_steps(
    plan: Plan,
    options: Options,
    controller: tuple[int, int],
    runner_uid: int,
    homes: Sequence[Path],
    *,
    arguments: Sequence[str],
) -> Program:
    """Module docstring step 5: the program the plist names (with the plist's `arguments`), checked as the
    controller's account before anything changes or, for a new environment, right after its build."""
    host, record = plan.host, plan.record
    checked = host.euid() == 0  # only a dry run goes without root; then nothing runs as the controller's account
    recorded = _program_record(record)
    entry: dict[str, Any] = record["program"] if recorded is not None else {}
    current = entry.get("current")
    current_env = None if current is None else options.program_dir / current

    def check(argv: tuple[str, ...], env: str | None = None, hint: str = "") -> Program:
        if checked:
            _check_program(host, argv, controller, arguments, hint)
        plan.add(f"check that {options.account} can run {' '.join(argv)} as the controller", lambda: None)
        return Program(argv, env)

    if options.source is None:
        if options.python is not None:
            raise InstallFailed("python_without_source", str(options.python))
        if options.program is not None:
            return check(options.program, hint=PROGRAM_HINT)
        kept = _service_program(record)
        if kept is not None:  # a change of the configuration alone keeps the program (module docstring step 5)
            plan.add(f"keep the recorded program {' '.join(kept)} (neither --program nor --source given)", lambda: None)
            same = current_env is not None and kept == _env_program(current_env)
            return check(kept, current if same else None)
        if current_env is None:
            return check((sys.executable, "-m", MODULE))
        return check(_env_program(current_env), current)
    _check_program_dir(host, options.program_dir, [options.base, *homes])
    requirement, prefix = _source(host, options.source, homes)
    reusable = entry.get("source") == options.source and prefix != "path"
    if reusable and current_env is not None and host.exists(current_env / "bin" / "python"):
        return check(_env_program(current_env), current)
    python = _python(host, options, controller, {runner_uid, controller[0]}, homes, checked=checked)
    env = options.program_dir / f"{prefix}-{secrets.token_hex(3)}"
    argv = _env_program(env)
    # The program directory goes into the record with the plan (like `textfile_dirs`), so the record the `_dir` step's
    # mark saves already names it: an install stopped between that step and the build leaves a record uninstall takes.
    environments = record.setdefault("program", {"dir": str(options.program_dir), "envs": []})["envs"]
    _dir(plan, options.program_dir, 0o750, (0, controller[1]), "program environments, root, group of the controller")

    def mark() -> None:
        environments.append(env.name)

    def current_mark() -> None:
        record["program"].update(current=env.name, source=options.source)

    plan.add(
        f"build the program environment {env} from {requirement} with {python}, then check that {options.account} "
        "can run it (removed again when either fails)",
        lambda: _build(plan, python, requirement, env, lambda: _check_program(host, argv, controller, arguments)),
        mark,
    )
    return Program(argv, env.name, current_mark)


def _prune_steps(plan: Plan, options: Options, env: str) -> list[Step]:
    """A run with `--start`, after the service was loaded with `env`: remove every program environment except `env` and
    the one made before it (the fallback). A run without `--start` removes none: the plist has `RunAtLoad`, so after a
    reboot launchd runs whatever the plist names, loaded or not (module docstring step 5)."""
    recorded = _program_record(plan.record)
    order = [] if recorded is None else list(recorded[1])
    order += [] if env in order else [env]  # a new environment is recorded only when its build starts
    index = order.index(env)
    kept = {env, *order[max(0, index - 1) : index]}
    return [
        Step(f"remove the program environment {options.program_dir / name}", _pruner(plan, name))
        for name in order
        if name not in kept
    ]


def _load(plan: Plan, env: str | None) -> None:
    """`--start`: load the service, then record the program environment it now runs (none: `loaded` goes). A load
    that fails still writes the record (module docstring step 6): everything before the load is done, and after
    `service_not_loaded` nothing is loaded, so `loaded` goes; the plist stays, so a re-run or the printed command
    loads it and `uninstall` removes it."""
    entry = plan.record.get("program")
    program: dict[str, Any] = entry if isinstance(entry, dict) else {}
    try:
        _bootstrap(plan.host)
    except InstallFailed as error:
        if error.code == "service_not_loaded":
            program.pop("loaded", None)
        plan.save()
        raise
    if env is None:
        program.pop("loaded", None)
    else:
        program["loaded"] = env


def _pruner(plan: Plan, name: str) -> Callable[[], None]:
    def prune() -> None:
        entry = plan.record["program"]
        plan.host.remove_tree(Path(entry["dir"]) / name)
        entry["envs"].remove(name)
        plan.save()

    return prune


def _marks(*marks: Callable[[], None] | None) -> Callable[[], None]:
    """One mark of all the given ones."""
    given = [mark for mark in marks if mark is not None]

    def mark() -> None:
        for each in given:
            each()

    return mark


def _runner_homes(host: Host, options: Options) -> tuple[Path, list[Path]]:
    """The runner's home of the CI area (`--runner-home`, else below the home of the runner's account) and every home
    no interpreter or source of a program environment may lie below (that one and the account's home)."""
    home = _read_attribute(host, f"/Users/{options.runner_account}", "NFSHomeDirectory")
    account_home = Path(home) if home is not None and home.startswith("/") else None
    runner_home = options.runner_home
    if runner_home is None:
        if account_home is None:
            raise InstallFailed("runner_home_unknown", options.runner_account)
        runner_home = account_home / RUNNER_HOME
    return runner_home, [runner_home, *([] if account_home is None else [account_home])]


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
    runner_home, homes = _runner_homes(host, options)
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
        ("image archives, the runner's, group of the controller", options.base / IMAGES, 0o770, (runner_uid, gid)),
        ("registry tokens, controller only", options.base / REGISTRY_DIR, 0o700, controller),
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
        previous = None if area is None else {key: area[key] for key in AREA_KEYS if key in area}
        area_mark = _setter(plan.record, "area", {"path": str(area_path), "previous": previous, "owner": list(runner)})
    settings = {
        **(area or {}),
        "socket": str(options.base / "run" / SOCKET),
        "gid": gid,
        "spool": str(options.base / "spool"),
        "images": str(options.base / IMAGES),
    }
    _write(plan, area_path, _text(settings), (0o640, *runner), "runner", mark=area_mark)
    service = service_plist(options, (), textfile_dir)
    program = _program_steps(plan, options, controller, runner_uid, homes, arguments=service["ProgramArguments"])
    plist_mark = _marks(
        None if host.exists(PLIST) else _setter(plan.record, "plist", True),
        program.mark,
        _setter(plan.record, "service_program", list(program.argv)),
    )
    plist = plistlib.dumps(service_plist(options, program.argv, textfile_dir), sort_keys=True)
    _write(plan, PLIST, plist, (0o644, 0, 0), "root", mark=plist_mark)
    if options.start:
        plan.add(f"load the service {LABEL}", lambda: _load(plan, program.env))
    plan.add(f"write {plan.record_path} (root, 0600)", plan.save)
    if options.start and program.env is not None:  # only after the load succeeded (the steps run in order)
        plan.steps += _prune_steps(plan, options, program.env)
    return plan


def _gone(host: Host) -> bool:
    """Wait until launchd no longer knows the service (`launchctl print` answers `LAUNCHD_NOT_FOUND`), within the
    firewall watcher's window for the same race (`workvm.firewall.until`, `UNLOAD_POLLS` polls `POLL_SECONDS` apart)."""
    return until(
        lambda: host.run([LAUNCHCTL, "print", f"system/{LABEL}"])[0] == LAUNCHD_NOT_FOUND, UNLOAD_POLLS, host.sleep
    )


def _bootout(host: Host) -> None:
    """Unload the service; `bootout` returns before launchd has removed it, so wait until it is gone (`_gone`; the
    bootstrap after it tries again as well)."""
    code, out = host.run([LAUNCHCTL, "bootout", f"system/{LABEL}"])
    if code != 0:
        if not any(needle in out.lower() for needle in _UNLOADED):
            raise InstallFailed("command_failed", f"launchctl bootout: {out.strip()[:200]}")
        return
    _gone(host)


def _bootstrap(host: Host) -> None:
    """Unload the service and load it from the plist, as `workvm.firewall.reload_watcher` reloads its watcher: while
    launchd answers `5: Input/output error` (the service is still going) wait until it is gone and try again,
    `BOOTSTRAP_ATTEMPTS` attempts in all. A load that still fails is `service_not_loaded`: the service is not running,
    and the message names the command that loads it."""
    _bootout(host)
    argv = [LAUNCHCTL, "bootstrap", "system", str(PLIST)]
    tries, out = 0, ""
    for tries in range(1, BOOTSTRAP_ATTEMPTS + 1):
        code, out = host.run(argv)
        if code == 0:
            return
        if not any(needle in out.lower() for needle in _BUSY):
            break
        if tries < BOOTSTRAP_ATTEMPTS:
            _gone(host)
    raise InstallFailed(
        "service_not_loaded",
        f"{LABEL} is NOT running ({out.strip()[:200]}, {tries} tries); load it with: sudo {' '.join(argv)}",
    )


# -- uninstall ---------------------------------------------------------------------------------------------------------


def _restore_area(host: Host, path: Path, previous: Mapping[str, Any], owner: Sequence[int]) -> None:
    """The runner's `area.json` with the keys install changed (`AREA_KEYS`) as they were before it (module
    docstring)."""
    current = _json_file(host, path, "area_invalid")
    if current is None:
        return
    for key in AREA_KEYS:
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
    plan.add(f"restore {', '.join(AREA_KEYS)} of {path}", lambda: _restore_area(host, path, previous, owner))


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


def _tree_remover(host: Host, path: Path) -> Callable[[], None]:
    return lambda: host.remove_tree(path)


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
    program = _program_record(record)
    roots = [base, record_dir, *textfiles, *([] if area_path is None else [area_path.parent])]
    roots += [] if program is None else [program[0]]
    for text in record.get("dirs") or []:
        if not isinstance(text, str) or not _inside(Path(text), roots):
            raise InstallFailed("record_invalid", "dirs")


def _registry_files(host: Host, config: Path, base: Path) -> list[Path]:
    """The registry tokens the configuration names in `<base>/registry/` (`--purge`); none of a configuration that
    cannot be read or names none."""
    try:
        data = _json_file(host, config, "config_invalid")
    except (InstallFailed, OSError):
        return []
    registries = data.get("registries") if data is not None else None
    entries = registries.values() if isinstance(registries, dict) else []
    files = [
        Path(entry["credential_file"])
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("credential_file"), str)
    ]
    return [path for path in files if path.parent == base / REGISTRY_DIR and _inside(path, [base / REGISTRY_DIR])]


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
    removed += [base / KEY_FILE, state_path(config), *_registry_files(host, config, base)] if purge else []
    for path in removed:
        plan.add(f"remove {path}", _remover(host, path))
    program = _program_record(record)
    if program is not None:
        for name in program[1]:
            plan.add(f"remove the program environment {program[0] / name}", _tree_remover(host, program[0] / name))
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


def _registry_target(
    system: Host, config: Path, host: str, *, username: str, token: str, record_dir: Path
) -> tuple[Registry, list[str], Path, tuple[int, int], Path]:
    """What `registry set` writes and checks: the registry, its images, the base, the controller's account and the
    file; `InstallFailed` before anything is sent or written."""
    if USERNAME.fullmatch(username) is None:
        raise InstallFailed("username_invalid", "letters, digits, ., _, @ and -")
    if not token or any(character.isspace() for character in token):
        raise InstallFailed("token_missing", "the token on standard input, one line")
    raw = system.read(config)
    if raw is None:
        raise InstallFailed("config_invalid", str(config))
    try:
        settings = parse(json.loads(raw))
    except (ValueError, ConfigError):
        raise InstallFailed("config_invalid", str(config)) from None
    registry = settings.registries.get(host)
    if registry is None:
        raise InstallFailed("registry_unknown", host)
    images = sorted({rule.image for entry in settings.repositories for rule in entry.builds if rule.registry == host})
    if not images:
        raise InstallFailed("registry_unused", f"no build rule names an image at {host}")
    record = _load_record(system, record_dir)
    if not record:
        raise InstallFailed("nothing_installed", str(record_dir / RECORD))
    base = Path(str(record.get("base", BASE)))
    if registry.credential_file.parent != base / REGISTRY_DIR or not _inside(registry.credential_file, [base]):
        raise InstallFailed("credential_file_invalid", f"{registry.credential_file} (in {base / REGISTRY_DIR}/)")
    account = str(record.get("account", ACCOUNT))
    uid = _ident(_read_attribute(system, f"/Users/{account}", "UniqueID"), f"account {account}")
    gid = _ident(_read_attribute(system, f"/Groups/{account}", "PrimaryGroupID"), f"group {account}")
    return registry, images, base, (uid, gid), registry.credential_file


def registry_set(
    config: Path,
    host: str,
    username: str,
    line: Callable[[str], None],
    read: Callable[[], str],
    *,
    system: Host | None = None,
    transport: Any = None,
    record_dir: Path = RECORD_DIR,
) -> int:
    """`agent-ci registry set --host <host> --username <name>` (module docstring): 0 when the token was checked and
    written, 1 when refused."""
    machine = system or MacHost()
    if machine.euid() != 0:
        line("agent-ci registry set: run it as root (sudo)")
        return 1
    token = read().strip()
    try:
        registry, images, base, owner, path = _registry_target(
            machine, config, host, username=username, token=token, record_dir=record_dir
        )
        Publisher(registry.host, registry.token_host, lambda: (username, token), transport=transport).check_token(
            images
        )
        machine.mkdir(base / REGISTRY_DIR, mode=0o700, uid=owner[0], gid=owner[1])
        data = json.dumps({"username": username, "token": token}).encode()
        machine.write(path, data, mode=0o600, uid=owner[0], gid=owner[1])
    except PublishError as error:
        line(f"agent-ci registry set failed: token_refused {error.call} {error.reason}")
        return 1
    except (InstallFailed, OSError) as error:
        line(f"agent-ci registry set failed: {_reason(error)}")
        return 1
    line(f"agent-ci registry set: done ({len(images)} image(s) checked, {path})")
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
