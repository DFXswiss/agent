"""Typed wrapper of `limactl` (docs/platform/spec/05-runner.md sections 3.1-3.5, ADR-009, ADR-027 section 7).

Every Lima operation the runner needs is one method with its own time limit; nothing else runs `limactl`. The
command itself is an injected callable `run(argv, timeout) -> CompletedProcess` (legacy injection style,
07-testing.md section 1): production uses `run_limactl` (the binary from `PATH`), tests a fake that answers with
recorded `limactl` output (`tests/platform/runner/vm/fixtures/`).

Instance names always start with the runner's `AGENT_RUNNER_VM_PREFIX`: `name(suffix)` builds them, every method
refuses a name outside the prefix (`lima_foreign_instance`) and `list()` reports only own instances, so the runner
never touches a VM it did not create (other runners, other work packages, a developer's VMs).

| Method | `limactl` |
|---|---|
| `version()` | `--version`; `check_version()` refuses Lima < 2.3.0 (`lima_version`) |
| `create(name, template, cpus=, memory_mib=, disk_gib=)` | `create -y --name=NAME [--cpus --memory --disk] TEMPLATE` |
| `start(name, params=)` | `start -y [--set '.param.KEY="VALUE"' ...] NAME` |
| `stop(name)` / `delete(name)` | `stop NAME` / `delete -f NAME` (plus the leftover of an interrupted clone, below) |
| `clone(source, name, sets=)` | `clone --tty=false [--set EXPR ...] SOURCE NAME` (`-y` is deprecated for clone) |
| `rename(old, new)` | `rename OLD NEW` (stopped instances only) |
| `list()` / `get(name)` | `list --json` / `list --json NAME` (one JSON object per line) |
| `shell(name, argv, timeout=)` | `shell --workdir / NAME ARGV...` |
| `copy(source, target)` | `copy SOURCE TARGET` (`NAME:/path` names the guest side) |

A `limactl clone` killed early (a stop signal to the runner's process group) can leave an instance directory without
`lima.yaml`: `list` reports it `Broken` and `delete -f` refuses it "in case it is currently being cloned into"
(measured with Lima 2.3.0, decisions KOR-03). The runner deletes only instances whose `limactl` calls have returned
(provisioning serialises the deletion behind them; the startup reconciliation runs before any other VM work), so
`delete` then removes that directory itself - only an own instance (prefix), reported `Broken`, whose directory has
the instance's name, lies directly in Lima's home (`LimaHome` of the listing) and holds no `lima.yaml`. The refusal is
recognised by its own line ("it was NOT deleted"), with or without Lima's warning before it.

Failures raise `LimaError` subclasses with a closed code and the operation as name (`RunnerError` contract: never
a value). The tail of `limactl`'s stderr is kept in `detail` for logs written by the caller; it is never part of
the message, because it may repeat argument values.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import errno
import functools
import json
import os
import re
import shutil
import subprocess
import threading
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from agent_runner import spawner
from agent_runner.errors import RunnerError

LimactlRun = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]
PartialRemover = Callable[["Instance", float], bool]
"""Removes the directory of an interrupted clone (`Lima._remove_partial`): `(instance, timeout) -> removed`."""

MIN_VERSION = (2, 3, 0)
EXIT_NOT_FOUND = 127
EXIT_TIMEOUT = 124
DETAIL_LIMIT = 2000
# Time limits in seconds per operation (05 section 3: clone 0.04 s, start 4-6 s, stop ~1.2 s, delete ~0.2 s on the
# runner device; the build start includes the slim provisioning, ~16 s). Generous, but a hung `limactl` never
# blocks the runner for ever.
DEFAULT_TIMEOUTS: Mapping[str, float] = MappingProxyType(
    {
        "version": 15.0,
        "create": 120.0,
        "start": 600.0,
        "stop": 180.0,
        "delete": 120.0,
        "clone": 120.0,
        "rename": 60.0,
        "list": 30.0,
        "shell": 120.0,
        "copy": 300.0,
    }
)
# Lima instance names (Lima's identifier rule; dots allowed for versioned golden names). The guest hostname is
# `lima-<name>` (dots become dashes), a DNS label of at most 63 characters.
_NAME_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")
_MAX_NAME = 58
# Shared golden caches every work package may clone (ADR-027 section 7).
SHARED_PREFIX = "cache-golden-"
_PARAM_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_PARAM_VALUE_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{0,512}$")
_VERSION_RE = re.compile(r"limactl version v?(\d+)\.(\d+)\.(\d+)")
_MISSING_RE = re.compile(r"instance `[^`]*` (?:does not exist|not found)")
_IGNORED_MISSING = "Ignoring non-existent instance"
_NOT_DELETED = "it was NOT deleted"
_NOT_INSTALLED = "limactl: not found"
_TIMED_OUT = "limactl: timed out"
_GUEST_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]{0,255}$")
# Starts under load (HOT-42). Lima waits 5 s for the host agent of a starting instance to write its PID file and fails
# the start otherwise ("hostagent ... did not start up in 5s"); a host agent that dies while `limactl start` waits ends
# the start with "host agent process has exited: <signal>". Both happen when many VMs start at once on one device, so
# the runner tries such a start again, and starts at most one instance per CPU of the host at the same time
# (`starts_at_once`): no fixed number - the 36 CPUs of the platform device start 36 at once (owner, 2026-12-01: a
# wait for a place while the host has reserves is a bug).
START_ATTEMPTS = 3
START_PAUSE_S = 3.0
"""Pause before the next attempt, times the number of the attempt that failed."""
START_REASONS: tuple[tuple[str, str], ...] = (
    ("did not start up", "hostagent_slow"),
    ("host agent process has exited", "hostagent_exited"),
)
"""`(marker in Lima's stderr, reason)` of the start failures `Lima.start` tries again."""
TRANSIENT_REASONS = frozenset(reason for _, reason in START_REASONS)


def starts_at_once(cpus: int | None = None) -> int:
    """Instance starts the runner runs at the same time: one per CPU of the host (`os.cpu_count()`), at least 1."""
    found = os.cpu_count() if cpus is None else cpus
    return max(1, found or 1)


_START_GATE = threading.BoundedSemaphore(starts_at_once())
"""The one gate of the runner process: `limactl start` of every Lima home (workgroup VMs, every work VM slot)."""

OTHER_CALLS_AT_ONCE = 32
"""Threads for the `limactl` calls beside the starts the gate admits (stops, clones, deletes, lists and the starts that
wait for the gate) - the default pool's own ceiling, now on top of the starts instead of shared with them."""
_pool: concurrent.futures.ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def calls_at_once(cpus: int | None = None) -> int:
    """Threads of the pool of `limactl` calls (`blocking`): every start the gate admits (`starts_at_once`) and
    `OTHER_CALLS_AT_ONCE` more."""
    return starts_at_once(cpus) + OTHER_CALLS_AT_ONCE


def _calls() -> concurrent.futures.ThreadPoolExecutor:
    global _pool  # noqa: PLW0603 - one pool per process, made on first use
    with _pool_lock:
        if _pool is None:
            _pool = concurrent.futures.ThreadPoolExecutor(max_workers=calls_at_once(), thread_name_prefix="limactl")
        return _pool


async def blocking[T](call: Callable[..., T], /, *args: Any, **keywords: Any) -> T:
    """Run a blocking `Lima` call (or anything that waits for `limactl`) in the runner's own pool of `limactl` calls,
    never in the event loop's default pool (`asyncio.to_thread`).

    The default pool has at most `min(32, CPUs + 4)` threads - fewer than the starts the gate admits (one per CPU) - and
    every other blocking step of the runner shares it, so long starts (up to 600 s per attempt), stops and clones under
    load could hold every thread while the next clone, the preparation of every process start and the other blocking
    steps waited behind them. A cancelled caller stops waiting; a call that already runs goes on and is waited for by
    `drain` before the event loop ends (KOR-03: a deletion behind a cancelled start still happens)."""
    return await asyncio.wrap_future(_submit(functools.partial(call, *args, **keywords)))


_cut_off: set[str] = set()
"""The instances `cut_off` ends: no start of this process brings one up again, also none asked for later (`Lima.start`).
Never emptied: the process ends."""


class Asked:
    """One start of an instance, from the moment it is asked for (`ask`) until nobody holds it any more. A caller that
    hands a start to a thread asks first and gives it to `Lima.start`: an end that comes before the thread begins then
    counts as well."""

    __slots__ = ("__weakref__", "ended", "name")

    def __init__(self, name: str) -> None:
        self.name = name
        self.ended = False
        """The instance was ended by force or deleted since (`Lima.halt`, `Lima.delete`, `end_starts`)."""

    def over(self) -> bool:
        return self.ended or self.name in _cut_off


_asked: weakref.WeakSet[Asked] = weakref.WeakSet()
"""The starts asked for and not over: one leaves by itself with its last holder, the caller or its thread."""
_asked_lock = threading.Lock()


def ask(name: str) -> Asked:
    """A new start of the instance (its full name); every end from now on holds for it."""
    asked = Asked(name)
    with _asked_lock:
        _asked.add(asked)
    return asked


def _all_asked() -> list[Asked]:
    """The starts asked for so far. One may go with its last holder in another thread just as the walk begins, which
    Python answers with a `RuntimeError`: then once more."""
    while True:
        try:
            return list(_asked)
        except RuntimeError:
            continue


def end_starts(ended: Callable[[str], bool]) -> None:
    """The starts asked for so far of the instances `ended` names leave none of them running (`Lima.start`)."""
    with _asked_lock:
        for asked in _all_asked():
            if ended(asked.name):
                asked.ended = True


def cut_off(lima: Lima, name: str) -> None:
    """End the instance's processes (`Lima.halt`) without waiting for it, for a caller that is cancelled because the
    daemon ends. `drain` waits for the call before the event loop ends; its result and its failure are not read. A start
    of the instance that still runs in its thread tries no further attempt, and stops it again when it came up."""
    _cut_off.add(name)
    hand_over(lima.halt, name)


def hand_over(call: Callable[..., Any], /, *args: Any) -> None:
    """Submit a blocking call nobody waits for but `drain`, at the end of the daemon (`cut_off`)."""
    _submit(functools.partial(call, *args))


async def settled[T](call: Callable[..., T], /, *args: Any, **keywords: Any) -> T:
    """`blocking` for a call under a lock: a cancelled caller leaves only once its call ended, so the lock it holds
    covers the whole call, not only the wait for it. A call that has not begun is taken back and the caller leaves at
    once; for a begun one the cancellation is raised after its end, whatever its result, also when the caller is
    cancelled again meanwhile. Every `limactl` call has its time limit, so the wait has one."""
    submitted = _submit(functools.partial(call, *args, **keywords))
    waiting = asyncio.wrap_future(submitted)  # a future, not a task: the end of the event loop does not cancel it
    try:
        return await asyncio.shield(waiting)
    except asyncio.CancelledError:
        if not submitted.cancel():
            while not waiting.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.wait([waiting])
            waiting.exception()  # read, so the event loop does not report it as never retrieved
        raise


def _submit[T](call: Callable[[], T]) -> concurrent.futures.Future[T]:
    """Hand the call to the pool of `limactl` calls and count it as in flight until it ended."""
    submitted = _calls().submit(call)
    _in_flight.add(submitted)
    submitted.add_done_callback(_in_flight.discard)
    return submitted


_in_flight: set[concurrent.futures.Future[Any]] = set()
"""The calls `blocking` and `settled` submitted that have not ended, also those whose caller was cancelled (`drain`)."""


async def drain() -> None:
    """Wait until every call of `_submit` has ended - also one whose caller was cancelled, such as the deletion
    behind a start the daemon's stop abandoned (KOR-03 item 2). The event loop's default pool gave this for free: the
    end of `asyncio.run` joins its threads. The daemon awaits it before its loop ends, while its exit watchdog is armed
    (`lifecycle`), so a call that hangs never keeps the process alive."""
    while True:
        pending = [future for future in list(_in_flight) if not future.done()]
        if not pending:
            # a task the last call woke may submit its next call a few loop steps later (Review 2 of #1203): the loop
            # runs some steps before an empty set is believed
            for _step in range(16):
                await asyncio.sleep(0)
            pending = [future for future in list(_in_flight) if not future.done()]
            if not pending:
                return
        await asyncio.wait([asyncio.wrap_future(future) for future in pending])


def start_reason(detail: str) -> str | None:
    """The closed reason of a failed `limactl start` from its stderr tail (`START_REASONS`), None when unknown."""
    for marker, reason in START_REASONS:
        if marker in detail:
            return reason
    return None


class LimaError(RunnerError):
    """A failed `limactl` call; `detail` holds the stderr tail (for logs only, may repeat argument values)."""

    def __init__(self, code: str, operation: str, *, returncode: int | None = None, detail: str = "") -> None:
        super().__init__(code, operation)
        self.operation = operation
        self.returncode = returncode
        self.detail = detail[-DETAIL_LIMIT:]
        self.attempts = 1
        """How many times the call was made (a start is tried again on a transient reason, `Lima.start`)."""

    @property
    def reason(self) -> str | None:
        """Why Lima failed, as a closed value without paths (`start_reason`; `lima_timeout` for a time-out)."""
        return "lima_timeout" if self.code == "lima_timeout" else start_reason(self.detail)


class LimaTimeout(LimaError):
    def __init__(self, operation: str, *, detail: str = "") -> None:
        super().__init__("lima_timeout", operation, returncode=EXIT_TIMEOUT, detail=detail)


class LimaNotInstalled(LimaError):
    def __init__(self, operation: str) -> None:
        super().__init__("lima_missing", operation, returncode=EXIT_NOT_FOUND)


class LimaNotFound(LimaError):
    """The named instance does not exist."""

    def __init__(self, operation: str, *, detail: str = "") -> None:
        super().__init__("lima_instance_missing", operation, returncode=1, detail=detail)


class LimaVersionError(LimaError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("lima_version", "version", detail=detail)


def run_limactl(
    argv: Sequence[str], timeout: float, *, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run `limactl ARGV` (list form, never a shell) with `timeout`; never raises for exit codes.

    `env` is the process environment (default: this process's); `limactl` is looked up on its `PATH`. A missing
    binary answers 127, a timeout 124 (the child is killed), like `agent_runner.host.run_command`. The start goes
    through `agent_runner.spawner` (`posix_spawn`, never a `fork` of the runner); a start it refuses (its process
    bound) answers 1 with the refusal on stderr: nothing ran.
    """
    environment = dict(os.environ if env is None else env)
    binary = shutil.which("limactl", path=environment.get("PATH", os.defpath))
    if binary is None:
        return subprocess.CompletedProcess(["limactl", *argv], EXIT_NOT_FOUND, "", _NOT_INSTALLED)
    try:
        return spawner.run(
            [binary, *argv],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=environment,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess([binary, *argv], EXIT_TIMEOUT, "", _TIMED_OUT)
    except spawner.SpawnRefused as refused:  # nothing started (the device's process bound): a failed call
        return subprocess.CompletedProcess([binary, *argv], 1, "", f"limactl: {refused}")


NO_VMS = _NOT_INSTALLED + " (no VM on this host)"


def refused_limactl(argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
    """The `limactl` of the central executor's Linux host (`Config.container_host`): it runs nothing and answers every
    call as a missing `limactl` (`LimaNotInstalled`), so no VM of any kind starts there, also when a `limactl`
    happens to be installed (ADR-538 sections 1 and 2)."""
    return subprocess.CompletedProcess(["limactl", *argv], EXIT_NOT_FOUND, "", NO_VMS)


def parse_version(text: str) -> tuple[int, int, int]:
    """`(major, minor, patch)` from `limactl --version` output; `LimaVersionError` when it is not recognised."""
    match = _VERSION_RE.search(text)
    if match is None:
        raise LimaVersionError(text)
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def memory_gib(memory_mib: int) -> str:
    """`--memory` value (GiB, Lima accepts fractions) of a size in MiB."""
    return f"{memory_mib / 1024:g}"


@dataclass(frozen=True)
class Instance:
    """One entry of `limactl list --json` (the fields the runner uses)."""

    name: str
    status: str
    dir: str
    cpus: int
    memory_bytes: int
    disk_bytes: int
    raw: Mapping[str, Any] = field(repr=False, compare=False)

    @property
    def running(self) -> bool:
        return self.status == "Running"

    @property
    def control_socket(self) -> str:
        """Host end of the forwarded guest control socket (`images/golden.yaml`)."""
        return os.path.join(self.dir, "sock", "agent-guest.sock")


def _instance(item: object) -> Instance:
    if not isinstance(item, dict):
        raise LimaError("lima_output_invalid", "list")
    try:
        name, status, directory = item["name"], item["status"], item["dir"]
        cpus, memory, disk = item.get("cpus", 0), item.get("memory", 0), item.get("disk", 0)
    except KeyError:
        raise LimaError("lima_output_invalid", "list") from None
    if not all(isinstance(value, str) for value in (name, status, directory)) or not all(
        type(value) is int for value in (cpus, memory, disk)
    ):
        raise LimaError("lima_output_invalid", "list")
    return Instance(name=name, status=status, dir=directory, cpus=cpus, memory_bytes=memory, disk_bytes=disk, raw=item)


def parse_list(text: str) -> list[Instance]:
    """Instances of `limactl list --json` output (one JSON document per line; empty output = none)."""
    instances = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            raise LimaError("lima_output_invalid", "list") from None
        instances.append(_instance(item))
    return instances


class Lima:
    """`limactl` operations on the instances of one runner (prefix)."""

    def __init__(
        self,
        run: LimactlRun,
        *,
        prefix: str = "",
        timeouts: Mapping[str, float] | None = None,
        start_gate: threading.BoundedSemaphore | None = None,
        pause: Callable[[float], None] = time.sleep,
        remove_partial: PartialRemover | None = None,
    ) -> None:
        self._run = run
        self.prefix = prefix
        self.timeouts = {**DEFAULT_TIMEOUTS, **(timeouts or {})}
        self.start_gate = _START_GATE if start_gate is None else start_gate
        self.pause = pause
        self.remove_partial: PartialRemover = remove_own_partial if remove_partial is None else remove_partial

    # -- names -----------------------------------------------------------------------------------------------

    def name(self, suffix: str) -> str:
        """Instance name `<prefix><suffix>` (validated)."""
        return self._own(self.prefix + suffix, "name")

    def owns(self, name: str) -> bool:
        return name.startswith(self.prefix) and bool(_NAME_RE.fullmatch(name)) and len(name) <= _MAX_NAME

    def _own(self, name: str, operation: str) -> str:
        if not self.owns(name):
            raise LimaError("lima_foreign_instance", operation)
        return name

    # -- execution -------------------------------------------------------------------------------------------

    def _call(
        self, operation: str, argv: Sequence[str], *, timeout: float | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """Run one `limactl` command; Lima's own failures always raise, a plain non-zero exit only with `check`.

        `limactl shell` passes the guest command's exit code through, so 127 and 124 count as "limactl missing" and
        "timed out" only together with the messages of `run_limactl`.
        """
        limit = self.timeouts[operation] if timeout is None else timeout
        result = self._run(list(argv), limit)
        if result.returncode == 0:
            return result
        stderr = result.stderr or ""
        if result.returncode == EXIT_NOT_FOUND and _NOT_INSTALLED in stderr:
            raise LimaNotInstalled(operation)
        if result.returncode == EXIT_TIMEOUT and _TIMED_OUT in stderr:
            raise LimaTimeout(operation, detail=stderr)
        if _missing(stderr):
            raise LimaNotFound(operation, detail=stderr)
        if not check:
            return result
        raise LimaError("lima_failed", operation, returncode=result.returncode, detail=stderr)

    # -- operations ------------------------------------------------------------------------------------------

    def version(self) -> tuple[int, int, int]:
        result = self._call("version", ["--version"])
        return parse_version(result.stdout)

    def check_version(self) -> tuple[int, int, int]:
        """The installed version; `LimaVersionError` below 2.3.0 (05 section 1.2 doctor, section 3.1)."""
        found = self.version()
        if found < MIN_VERSION:
            raise LimaVersionError(".".join(map(str, found)))
        return found

    def create(
        self,
        name: str,
        template: str,
        *,
        cpus: int | None = None,
        memory_mib: int | None = None,
        disk_gib: int | None = None,
    ) -> None:
        argv = ["create", "-y", f"--name={self._own(name, 'create')}"]
        if cpus is not None:
            argv += ["--cpus", str(cpus)]
        if memory_mib is not None:
            argv += ["--memory", memory_gib(memory_mib)]
        if disk_gib is not None:
            argv += ["--disk", str(disk_gib)]
        self._call("create", [*argv, template])

    def start(
        self,
        name: str,
        *,
        params: Mapping[str, str] | None = None,
        timeout: float | None = None,
        asked: Asked | None = None,
    ) -> None:
        """Start (and wait until ready); `params` become `--set '.param.KEY="VALUE"'` before boot (05 section 3.2).

        At most one start per CPU of the host runs at once (`starts_at_once`, `start_gate`, every `Lima` of the device
        shares it). A start that failed because Lima's host agent came up too late or
        ended during the start (`start_reason`, the failures of a device under load) is stopped (`stop -f`) and tried
        again after a pause, `START_ATTEMPTS` times in all; the last failure keeps its reason (`LimaError.reason`) and
        the number of attempts (`LimaError.attempts`).

        An instance that is ended by force or deleted (`halt`, `delete`, `end_starts`, `cut_off`) after this start was
        asked for never stays up: this start makes no further attempt, and after an attempt that was under way, whatever
        it answered, the instance is ended again (`lima_cut_off`). `asked` is the start as it was asked for (`ask`;
        default: now). A later start of the instance is another one and goes ahead."""
        argv = ["start", "-y"]
        for key, value in sorted((params or {}).items()):
            if not _PARAM_RE.fullmatch(key) or not _PARAM_VALUE_RE.fullmatch(value):
                raise LimaError("lima_param_invalid", "start")
            argv += ["--set", f'.param.{key}="{value}"']
        own = self._own(name, "start")
        asked = asked or ask(own)
        attempt = 0
        while True:  # every attempt returns, raises or pauses for the next one: the last one never pauses
            attempt += 1
            with self.start_gate:
                # `limactl start NAME` of a missing instance would create one from template:default (it mounts the
                # host's home): refuse it - checked right before every attempt, after the wait for the gate, since the
                # instance may have been deleted meanwhile (a cancelled start whose thread still waited; review of
                # HOT-42)
                self._require(name, "start")
                if asked.over():
                    raise LimaError("lima_cut_off", "start")
                failed: LimaError | None = None
                try:
                    self._call("start", [*argv, own], timeout=timeout)
                except LimaError as exc:
                    failed = exc
                try:
                    if asked.over():  # the end may have come before the instance ran
                        self._end_again(own)
                        raise LimaError("lima_cut_off", "start") from failed
                    if failed is None:
                        return
                    failed.attempts = attempt
                    if failed.reason not in TRANSIENT_REASONS or attempt == START_ATTEMPTS:
                        raise failed
                finally:
                    del failed  # its traceback holds this frame (HOT-63)
                with contextlib.suppress(LimaError):  # the host agent that came up late, before the next try
                    self._call("stop", ["stop", "-f", own])
            self.pause(START_PAUSE_S * attempt)

    def _end_again(self, own: str) -> None:
        """End what a start brought up after the instance was ended; a stop Lima refuses is tried again, as a start."""
        for attempt in range(1, START_ATTEMPTS + 1):
            try:
                self._call("stop", ["stop", "-f", own])
                return
            except LimaNotFound:  # deleted: nothing runs
                return
            except LimaError:
                if attempt < START_ATTEMPTS:
                    self.pause(START_PAUSE_S * attempt)

    def stop(self, name: str) -> None:
        self._call("stop", ["stop", self._own(name, "stop")])

    def halt(self, name: str) -> None:
        """`stop -f`: end the instance's processes at once, without its guest's shutdown; its disk stays. A start asked
        for before it does not bring the instance up again (`start`)."""
        own = self._own(name, "stop")
        end_starts(own.__eq__)  # first: a start that runs now then sees it, whichever of the two ends first
        self._call("stop", ["stop", "-f", own])

    def delete(self, name: str, *, missing_ok: bool = True) -> bool:
        """`delete -f`; returns False when the instance did not exist (`LimaNotFound` unless `missing_ok`).

        The leftover of an interrupted clone that Lima refuses to delete is removed here (module docstring). A start
        asked for before it does not bring the instance up again (`start`).
        """
        own = self._own(name, "delete")
        end_starts(own.__eq__)  # before the call, as in `halt`
        try:
            result = self._call("delete", ["delete", "-f", own])
        except LimaError as exc:
            if _NOT_DELETED not in exc.detail:
                raise
            if self._remove_partial(name):
                return True
            if not missing_ok:
                raise LimaNotFound("delete", detail=exc.detail) from None
            return False
        if _IGNORED_MISSING in (result.stderr or ""):
            if not missing_ok:
                raise LimaNotFound("delete", detail=result.stderr)
            return False
        return True

    def clone(self, source: str, name: str, *, sets: Sequence[str] = ()) -> None:
        """APFS clone of a stopped instance (05 section 3.2); `sets` are `--set` yq expressions for the copy.

        The source may be any own instance; a shared golden cache (`cache-golden-...`) is the one exception to
        the prefix rule, because every work package may clone it (ADR-027 section 7).
        """
        if not (self.owns(source) or (source.startswith(SHARED_PREFIX) and _NAME_RE.fullmatch(source))):
            raise LimaError("lima_foreign_instance", "clone")
        argv = ["clone", "--tty=false"]
        for expression in sets:
            argv += ["--set", expression]
        self._call("clone", [*argv, source, self._own(name, "clone")])

    def rename(self, old: str, new: str) -> None:
        self._call("rename", ["rename", self._own(old, "rename"), self._own(new, "rename")])

    def list(self) -> list[Instance]:
        """Own instances (prefix), in `limactl` order."""
        result = self._call("list", ["list", "--json"])
        return [instance for instance in parse_list(result.stdout) if self.owns(instance.name)]

    def get(self, name: str) -> Instance | None:
        """The own instance `name`, or None; `list --json NAME` inspects that instance only (KOR-15).

        A full listing inspects every instance of the device (0.17-0.20 s with 67 instances, 0.03 s by name with Lima
        2.3.0) and ran twice on every clone and restart (`start` checks the instance, then the socket path is looked
        up). Lima ends the call for a missing name with "No instance matching ..." and exit 1 (`LimaNotFound`).
        """
        try:
            result = self._call("list", ["list", "--json", self._own(name, "list")])
        except LimaNotFound:
            return None
        return next((instance for instance in parse_list(result.stdout) if instance.name == name), None)

    def shared(self, name: str) -> Instance | None:
        """A shared golden cache (`cache-golden-...`, the one foreign source `clone` accepts) by name."""
        if not (name.startswith(SHARED_PREFIX) and _NAME_RE.fullmatch(name)):
            raise LimaError("lima_foreign_instance", "list")
        result = self._call("list", ["list", "--json"])
        return next((instance for instance in parse_list(result.stdout) if instance.name == name), None)

    def _remove_partial(self, name: str) -> bool:
        """Remove the directory of an interrupted clone (`Broken`, no `lima.yaml`, directly below Lima's home);
        False when the instance is gone meanwhile; anything else stays refused (`lima_failed`).

        The listing comes through `limactl` like every other call; the removal itself is the injected
        `remove_partial` (default `remove_own_partial`: the directory belongs to this process's account). A work VM
        slot belongs to another account whose home this process may not read: its remover goes through the same
        wrapper as its `limactl` (HOT-59). A failure of the file system never escapes as `OSError`: it is the
        `lima_failed` of the deletion, with the error's name as detail (never the path)."""
        instance = self.get(name)
        if instance is None:
            return False
        directory = PurePosixPath(instance.dir)
        home = instance.raw.get("LimaHome")
        if (
            instance.status != "Broken"
            or not isinstance(home, str)
            or not directory.is_absolute()
            or directory.parent != PurePosixPath(home)
            or directory.name != name
        ):
            raise LimaError("lima_failed", "delete", returncode=1, detail="partial clone: not removable")
        try:
            return self.remove_partial(instance, self.timeouts["delete"])
        except OSError as error:
            detail = f"partial clone: {_os_error(error)}"
            raise LimaError("lima_failed", "delete", returncode=1, detail=detail) from None

    def _require(self, name: str, operation: str) -> Instance:
        instance = self.get(self._own(name, operation))
        if instance is None:
            raise LimaNotFound(operation)
        return instance

    def shell(
        self, name: str, argv: Sequence[str], *, timeout: float | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """Run `argv` in the guest as the Lima default user (`--workdir /`: no host directory is mounted).

        With `check=False` a non-zero exit of the guest command is returned instead of raised (Lima's own
        failures - missing instance, missing binary, timeout - still raise).
        """
        if not argv:
            raise LimaError("lima_argv_invalid", "shell")
        full = ["shell", "--workdir", "/", self._own(name, "shell"), *argv]
        return self._call("shell", full, timeout=timeout, check=check)

    def copy_to(self, source: str, name: str, guest_path: str) -> None:
        """Copy the host file `source` to `guest_path` (owned by the Lima default user)."""
        if not _GUEST_PATH_RE.fullmatch(guest_path):
            raise LimaError("lima_argv_invalid", "copy")
        self._call("copy", ["copy", source, f"{self._own(name, 'copy')}:{guest_path}"])


def remove_own_partial(instance: Instance, _timeout: float) -> bool:
    """Remove the leftover of an interrupted clone whose directory belongs to this process's account (the workgroup
    VMs and the work VMs in self mode); True when removed. A directory that holds a `lima.yaml` stays
    (`lima_failed`)."""
    directory = Path(instance.dir)
    if directory.is_symlink():
        raise LimaError("lima_failed", "delete", returncode=1, detail="partial clone: not a directory")
    if (directory / "lima.yaml").exists() or (directory / "lima.yaml").is_symlink():
        raise LimaError("lima_failed", "delete", returncode=1, detail="partial clone: has lima.yaml")
    if not directory.exists():
        return False
    shutil.rmtree(directory)  # a failure raises (`OSError`, turned into `lima_failed` by `_remove_partial`)
    if directory.exists():
        raise LimaError("lima_failed", "delete", returncode=1, detail="partial clone: still there")
    return True


def _os_error(error: OSError) -> str:
    """The name of a file system error without its path (`PermissionError errno=EACCES`)."""
    code = errno.errorcode.get(error.errno, str(error.errno)) if error.errno is not None else "-"
    return f"{type(error).__name__} errno={code}"


def _missing(stderr: str) -> bool:
    """True when `limactl` reports an instance that does not exist."""
    return (
        "No instance matching" in stderr
        or "lima.yaml: no such file or directory" in stderr
        or bool(_MISSING_RE.search(stderr))
    )
