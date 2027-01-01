"""How the running runner starts a helper process: through `posix_spawn`, never through `fork`.

`subprocess` and asyncio start a child with `fork` and `exec` by default (`close_fds=True`). On macOS `fork` first
locks every malloc zone of the process, which takes longer the more allocations the process holds, and the interpreter
lock is held meanwhile: the event loop and every thread wait. Measured from a Python 3.12 process holding 6 GB in
small allocations, the median start of `/usr/bin/true` took about 150 ms through `fork` and 0.4 ms through
`posix_spawn`, which copies nothing of the parent: its start time does not grow with the memory the runner holds.

CPython 3.11 to 3.13 (`Popen._execute_child`) start through `os.posix_spawn` only when all of these hold:

- `subprocess._USE_POSIX_SPAWN` (macOS; Linux with glibc 2.24 or later);
- the executable has a directory part (a bare name goes through `fork`, which searches `PATH`);
- `close_fds` is false (3.13 also accepts true where `posix_spawn_file_actions_addclosefrom_np` exists);
- no `preexec_fn`, `pass_fds`, `cwd`, `start_new_session`, `process_group`, `user`, `group`, `extra_groups`, `umask`;
- every redirected standard stream of the child is a descriptor above 2 (a redirect to the parent's own 0, 1 or 2,
  `STDOUT` for `stdin` or `stdout`, `stderr=STDOUT` without a `stdout` of its own, or a pipe that lands on 0-2 because
  the parent has one of them closed).

`end(process)` ends a process of `start` without waiting for it (a descendant may hold its pipes as long as it lives):
SIGTERM, SIGKILL after a grace, drain and reap in a task of its own. `abandon(process)` ends one for a caller that is
cancelled: SIGTERM and its pipes closed now, SIGKILL after the grace by a timer of the loop, no task.

`run(argv, **options)` (blocking, `subprocess.run`) and `start(argv, **options)` (asyncio,
`asyncio.create_subprocess_exec`) check these conditions before anything starts and refuse a call that would fall back
to `fork` with `SpawnRefused` (code `spawn_refused`, name: the option or the reason), never forking silently. They
accept only the options listed in `RUN_OPTIONS` and `START_OPTIONS`; arguments, environment, time limits and output
handling are those of `subprocess` and asyncio. A bare program name is looked up on the `PATH` of the child's
environment as `exec` would (`executable`), and the child keeps the argv it was given (also `argv[0]`); a name found
nowhere raises `FileNotFoundError` like `subprocess`.

With `close_fds` false the child inherits every inheritable descriptor of the runner. Python opens its descriptors
non-inheritable (PEP 446) and libpq marks its sockets close-on-exec, but a C library or a descriptor made inheritable
on purpose would reach every helper. `seal()` therefore marks every open descriptor above 2 non-inheritable right
before each start: a helper gets its standard streams and nothing else.

Every start of `run` and `start` holds one place of the device-wide bound `RUNNING` (`RUNNING_LIMIT` processes that
still run, inventory item VM-58, a bound of the device's own processes like `workvm.shell.LINGER_LIMIT`, ADR-820
section 3 items 1 and 2): a `run` holds it until its process ended and `subprocess.run` returned, a `start` until the
event loop saw its process exit (`process_exited` of its protocol). A start while the bound is full waits for a place
at most `RUNNING_WAIT_S` - a thread of `run` on a condition, a `start` on a future of its event loop, never queued
without limit; a `run` on the thread of a running event loop (the self-check's probe, a blocking call of a task) does
not wait at all, because the places of `start` come free only on that loop - and is then refused with
`SpawnRefused` (name `process_limit`) and the log line
`runner.spawn refused reason=process_limit running=<n> limit=<n> program=<name>` (`log`, the daemon's standard error).
The callers read a refusal as a command that could not run, as they read any `OSError` of a start. Seen
2026-12-22 on a production runner device: once macOS's directory service stopped answering, every `sudo -u <slot>`,
`id`, `limactl` and `ssh` of the runner hung up to five minutes in a user lookup while the samplers and passes kept
starting new ones; the bound keeps what such a stall costs the device at `RUNNING_LIMIT` processes of the runner
instead of a number that grows with every round. A process of another account that a timed-out `sudo` left behind
is not the runner's to see or signal and is not counted.

Starts of the running daemon that stay on `subprocess` (none is hot; each needs what `posix_spawn` cannot give, or is
started by a library): `vm/tasks.py` `start_build` (`start_new_session`), `login/pty.py` (`cwd`, `start_new_session`,
the pty as controlling terminal), `contexts/offload.py` and `github/gitwhole.py` (the workers of `multiprocessing`,
`pass_fds`), the cluster's creation, start and stop (`store/cluster.py` `initdb`; `agent_cli.pg` `start_cluster` with
its status check, and `stop_cluster`) and the Playwright driver of the login automation (`login/sandbox.py`, started by
the library through asyncio with `close_fds=True`).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import errno
import functools
import os
import shutil
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from agent_runner.logstamp import stamp

FD_DIR = "/dev/fd"
"""The open descriptors of the calling process (macOS; on Linux a link to `/proc/self/fd`)."""
STREAMS = ("stdin", "stdout", "stderr")
RUN_OPTIONS = frozenset({"input", "capture_output", "timeout", "check", "text", "encoding", "errors", "env", *STREAMS})
START_OPTIONS = frozenset({"env", "limit", *STREAMS})


class SpawnRefused(OSError):
    """A start that `posix_spawn` cannot honour; `code` is `spawn_refused`, `name` the option or the reason (module
    docstring). It is an `OSError` and no `RunnerError`, exactly like a start `subprocess` could not make: a caller
    that turns a failure to run into a failed command does the same with a refusal, and a handler of `RunnerError`
    (such as one that reads an error as an absent instance) never takes it for one of its own."""

    code = "spawn_refused"

    def __init__(self, reason: str) -> None:
        super().__init__(f"{self.code} {reason}")
        self.name = reason


def executable(program: str, env: Mapping[str, str] | None = None) -> str:
    """`program` itself when it has a directory part, else its absolute path on the `PATH` of `env` (this process's
    environment when None), like `exec` searches it; `FileNotFoundError` when it is nowhere."""
    if os.path.dirname(program):
        return program
    found = shutil.which(program, path=os.pathsep.join(os.get_exec_path(env)))
    if found is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), program)
    return os.path.abspath(found)


def seal(fd_dir: str = FD_DIR) -> int:
    """Mark every open descriptor above 2 non-inheritable; the number of descriptors that were inheritable. A listing
    that cannot be read, or a descriptor that is open but cannot be marked, refuses the start
    (`descriptors_unreadable`): the child could inherit what it must not."""
    try:
        names = os.listdir(fd_dir)
    except OSError:
        raise SpawnRefused("descriptors_unreadable") from None
    sealed = 0
    for name in names:
        descriptor = int(name)
        if descriptor <= 2:
            continue
        try:
            if os.get_inheritable(descriptor):
                os.set_inheritable(descriptor, False)
                sealed += 1
        except OSError as error:
            if error.errno == errno.EBADF:  # closed in the meantime, such as the descriptor of the listing itself
                continue
            raise SpawnRefused("descriptors_unreadable") from error
    return sealed


def _stream_spawns(name: str, value: Any) -> bool:
    """True when `posix_spawn` honours the standard stream `name` of the child: inherited, `PIPE` or `DEVNULL` (a new
    descriptor), `STDOUT` for `stderr` (it follows `stdout`), or a descriptor of the parent above 2. Any other negative
    value is no sentinel of `subprocess` and makes it fork."""
    if value is None:
        return True
    if isinstance(value, int) and value < 0:
        return value in (subprocess.PIPE, subprocess.DEVNULL) or (name == "stderr" and value == subprocess.STDOUT)
    descriptor = value if isinstance(value, int) else int(value.fileno())
    return descriptor > 2


def _stdio_open() -> bool:
    """True when this process holds its descriptors 0, 1 and 2 (else a new pipe could land on one of them)."""
    for descriptor in (0, 1, 2):
        try:
            os.fstat(descriptor)
        except OSError:
            return False
    return True


def prepare(argv: Sequence[str], options: Mapping[str, Any], allowed: frozenset[str]) -> str:
    """Check a start (module docstring), seal the descriptors and return the executable; `SpawnRefused` when the start
    would fork, `FileNotFoundError` when the program is nowhere."""
    if not getattr(subprocess, "_USE_POSIX_SPAWN", False):
        raise SpawnRefused("posix_spawn_unavailable")
    for name in options:
        if name not in allowed:
            raise SpawnRefused(name)
    if not argv:
        raise SpawnRefused("argv")
    for name in STREAMS:
        if not _stream_spawns(name, options.get(name)):
            raise SpawnRefused(name)
    if options.get("stderr") == subprocess.STDOUT and options.get("stdout") is None:
        raise SpawnRefused("stderr")
    if not _stdio_open():
        raise SpawnRefused("stdio_closed")
    program = executable(os.fspath(argv[0]), options.get("env"))
    seal(FD_DIR)
    return program


RUNNING_LIMIT = 256
"""Processes of `run` and `start` that may run at once on the device (module docstring, VM-58): far above what the
runner starts at once in normal work - per work VM its samples, the health pass, a job's calls and relays, a
screencast - and far below the per-account process limit of macOS, whose exhaustion would stop every start of the
runner's account."""
RUNNING_WAIT_S = 10.0
"""How long a start waits for a place of `RUNNING` before it is refused (module docstring, VM-58)."""
REFUSED_LIMIT = "process_limit"
"""The name of `SpawnRefused` for a start the bound refused."""


def _write_log(text: str) -> None:
    sys.stderr.write(f"{stamp(time.time())}{text}\n")
    sys.stderr.flush()


log: Callable[[str], None] = _write_log
"""Where a refusal's line goes: the daemon's standard error, which the LaunchDaemon keeps as its log."""


def _wake(freed: asyncio.Future[None]) -> None:
    with contextlib.suppress(asyncio.InvalidStateError):  # its wait ended meanwhile
        freed.set_result(None)


class Running:
    """The device-wide bound of the processes `run` and `start` started that still run (module docstring).

    `run` holds a place in its thread (`hold`, `unhold`), `start` per event loop (`hold_async`, `unhold_async`): the
    places of a closed event loop no longer count, as its processes are no longer the runner's to reap."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._condition = threading.Condition()
        self._threads = 0
        self._loops: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, set[object]] = weakref.WeakKeyDictionary()
        self._waiting: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = []

    def count(self) -> int:
        """The places held now."""
        with self._condition:
            return self._count()

    def _count(self) -> int:
        return self._threads + sum(len(held) for loop, held in self._loops.items() if not loop.is_closed())

    def hold(self, wait: float) -> bool:
        """Take a place for a `run`, waiting at most `wait` seconds; False when none became free."""
        with self._condition:
            if not self._condition.wait_for(lambda: self._count() < self.limit, wait):
                return False
            self._threads += 1
            return True

    def unhold(self) -> None:
        with self._condition:
            self._threads -= 1
        self._freed()

    async def hold_async(self, wait: float) -> object | None:
        """Take a place for a `start` of the running event loop, waiting at most `wait` seconds on a future of the loop
        (never in a thread); its token, None when none became free."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while True:
            with self._condition:
                if self._count() < self.limit:
                    token = object()
                    self._loops.setdefault(loop, set()).add(token)
                    return token
                freed: asyncio.Future[None] = loop.create_future()
                self._waiting.append((loop, freed))
            try:
                await asyncio.wait_for(freed, max(0.0, deadline - loop.time()))
            except TimeoutError:
                self._forget(loop, freed)
                return None
            except BaseException:  # cancelled (or its loop ends): the wait leaves no entry behind
                self._forget(loop, freed)
                raise

    def _forget(self, loop: asyncio.AbstractEventLoop, freed: asyncio.Future[None]) -> None:
        """Take a wait that ended out of `_waiting` (`_freed` may have taken it already)."""
        with self._condition, contextlib.suppress(ValueError):
            self._waiting.remove((loop, freed))

    def unhold_async(self, loop: asyncio.AbstractEventLoop, token: object) -> None:
        with self._condition:
            self._loops.get(loop, set()).discard(token)
        self._freed()

    def _freed(self) -> None:
        """A place became free: every waiting thread and event loop looks again. A loop that closed meanwhile (also
        between a check and the call) is passed over: it never stops the wakeups of the others and never raises into
        the caller that freed the place (`run`'s `finally`, a callback of a loop)."""
        with self._condition:
            self._condition.notify_all()
            waiting, self._waiting = self._waiting, []
        for loop, freed in waiting:
            with contextlib.suppress(RuntimeError):  # `Event loop is closed`
                loop.call_soon_threadsafe(_wake, freed)


RUNNING = Running(RUNNING_LIMIT)


def _refused(command: Sequence[str]) -> SpawnRefused:
    log(
        f"runner.spawn refused reason={REFUSED_LIMIT} running={RUNNING.count()} limit={RUNNING.limit}"
        f" program={os.path.basename(os.fspath(command[0])) if command else '-'}"
    )
    return SpawnRefused(REFUSED_LIMIT)


def _run_wait() -> float:
    """How long a `run` may wait for a place: `RUNNING_WAIT_S` in a thread without an event loop, nothing on the thread
    of a running event loop - the places of `start` come free only when that loop sees their processes exit, so a wait
    there would block the loop for the whole wait and free nothing."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return RUNNING_WAIT_S
    return 0.0


def run(argv: Sequence[str], **options: Any) -> subprocess.CompletedProcess[Any]:
    """`subprocess.run(argv, **options)` through `posix_spawn`, within the bound `RUNNING` (module docstring). On the
    thread of a running event loop a full bound refuses at once (`_run_wait`)."""
    command = list(argv)
    if not RUNNING.hold(_run_wait()):  # first: the descriptors are sealed right before the start
        raise _refused(command)
    try:
        program = prepare(command, options, RUN_OPTIONS)
        check = bool(options.pop("check", False))  # the default of `subprocess.run`
        return subprocess.run(command, executable=program, close_fds=False, check=check, **options)
    finally:
        RUNNING.unhold()


PREPARE_THREADS = 4
"""Threads of the pool that prepares process starts (`start`): its work takes milliseconds, so a few suffice."""
_prepare_pool: concurrent.futures.ThreadPoolExecutor | None = None
_prepare_lock = threading.Lock()


def prepare_pool() -> concurrent.futures.ThreadPoolExecutor:
    """The runner's own pool for the preparation of process starts, never the event loop's default pool.

    The default pool (`asyncio.to_thread`, at most `min(32, CPUs + 4)` threads) also runs the long blocking calls of
    the runner - `limactl start` waits up to 600 s per attempt, `stop`, `clone`, `delete` and `list` minutes under load.
    While such calls could hold every thread of the default pool, every `limactl shell` - the readiness probe of a
    booting VM, the transfer and the polls of a CI check, every job of a session - would wait for a thread to prepare
    its start. Here a process start never waits behind such a call."""
    global _prepare_pool  # noqa: PLW0603 - one pool per process, made on first use
    with _prepare_lock:
        if _prepare_pool is None:
            _prepare_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=PREPARE_THREADS, thread_name_prefix="spawn-prepare"
            )
        return _prepare_pool


STREAM_LIMIT_BYTES = 2**16
"""The buffer bound of a started process's streams when the caller names no `limit`: asyncio's own default."""


class _Counted(asyncio.subprocess.SubprocessStreamProtocol):
    """asyncio's protocol of `create_subprocess_exec` that gives the process's place of `RUNNING` back once the event
    loop saw the process exit (module docstring)."""

    def __init__(self, limit: int, loop: asyncio.AbstractEventLoop, token: object) -> None:
        super().__init__(limit=limit, loop=loop)
        self._loop = loop
        self._token = token

    def process_exited(self) -> None:
        super().process_exited()
        RUNNING.unhold_async(self._loop, self._token)


async def start(argv: Sequence[str], **options: Any) -> asyncio.subprocess.Process:
    """`asyncio.create_subprocess_exec(*argv, **options)` through `posix_spawn`, within the bound `RUNNING` (module
    docstring). The preparation (the `PATH` search and the `/dev/fd` listing of `seal`) is file and descriptor work and
    runs in a worker thread of its own pool (`prepare_pool`), never on the event loop and never behind a long blocking
    call of the default pool."""
    command = list(argv)
    loop = asyncio.get_running_loop()
    token = await RUNNING.hold_async(RUNNING_WAIT_S)  # first: the descriptors are sealed right before the start
    if token is None:
        raise _refused(command)
    try:
        program = await loop.run_in_executor(
            prepare_pool(), functools.partial(prepare, command, options, START_OPTIONS)
        )
        limit = options.pop("limit", STREAM_LIMIT_BYTES)
        for name in STREAMS:  # `create_subprocess_exec`'s defaults: inherited, where `subprocess_exec` makes pipes
            options.setdefault(name, None)
        transport, protocol = await loop.subprocess_exec(
            lambda: _Counted(limit, loop, token), *command, executable=program, close_fds=False, **options
        )
    except BaseException:
        RUNNING.unhold_async(loop, token)
        raise
    return asyncio.subprocess.Process(transport, protocol, loop)


END_GRACE_S = 1.0
"""How long `end` waits for a process after SIGTERM before SIGKILL, and after SIGKILL for its exit."""
_EXIT_POLL_S = 0.01
_ends: set[asyncio.Task[None]] = set()
"""The running ends of `end` (asyncio keeps only weak references to tasks)."""


def end(process: asyncio.subprocess.Process, done: Callable[[], None] | None = None) -> None:
    """End a process of `start` without waiting for it: the caller goes on at once.

    asyncio's `Process.wait` returns only once the process has exited and every pipe of it is closed. A descendant
    that inherited stdout - the `ssh` of `limactl shell` waiting for the banner of a guest that does not answer -
    keeps that pipe open after the process itself was killed, and an `await process.wait()` after the kill waits as
    long as the descendant lives (seen 2026-12-17: the metrics rounds and the test runs' reconciliation of a device hung
    in it for hours). Here stdin is closed and the process gets SIGTERM now (`sudo` relays it to its command); a task
    of its own sends SIGKILL when it has not exited after `END_GRACE_S`, reads and drops stdout up to its end and
    reaps it. Only this process is signalled, through its `Popen`: never a process group, never a PID found otherwise,
    so a descendant of another account and a shared SSH multiplexer (a daemon of its own session) are never touched.
    That task cancelled (also before it ran, when the event loop ends) or failed, the process is killed if it still
    runs and the runner's ends of its pipes are closed. `done` is called once the end is over, whichever way."""
    if process.stdin is not None:
        process.stdin.close()
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
    task = asyncio.get_running_loop().create_task(_finish(process))
    _ends.add(task)
    task.add_done_callback(functools.partial(_ended, process, done))


def abandon(process: asyncio.subprocess.Process) -> None:
    """End a process of `start` for a caller that is cancelled (also while the event loop ends), with nothing awaited
    and no task made: SIGTERM now (`sudo` relays it to its command, which SIGKILL could not reach) and the runner's
    ends of its pipes closed now (stdin with what is still buffered dropped; a descendant that held stdout gets EPIPE
    when it writes); after `END_GRACE_S` a timer of
    the loop sends SIGKILL if it still runs. A loop that closes within the grace runs no timer: the process then has
    SIGTERM only, and nothing sends SIGKILL after the loop closed (with Linux's pidfd watcher asyncio's transport does
    when it is collected; macOS's threaded watcher holds the transport until the process exits). The process itself
    is reaped by the event loop's child watcher."""
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
    transport = process._transport  # type: ignore[attr-defined]  # asyncio's own
    for descriptor in (0, 1, 2):  # only the pipes: closing the transport itself would SIGKILL at once
        pipe = transport.get_pipe_transport(descriptor)
        if pipe is None:
            continue
        if descriptor == 0 and pipe.get_write_buffer_size():
            pipe.abort()  # stdin with data still buffered: dropped (`close` would keep it open until it is written)
        else:
            pipe.close()
    asyncio.get_running_loop().call_later(END_GRACE_S, _kill_and_close, process)


def _kill_and_close(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    process._transport.close()  # type: ignore[attr-defined]  # asyncio's own: the runner's ends of the pipes


def _ended(process: asyncio.subprocess.Process, done: Callable[[], None] | None, task: asyncio.Task[None]) -> None:
    _ends.discard(task)
    if task.cancelled() or task.exception() is not None:
        _kill_and_close(process)  # its SIGTERM and grace were `end`'s
    if done is not None:
        done()


async def _finish(process: asyncio.subprocess.Process) -> None:
    if not await _exited(process, END_GRACE_S):
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await _exited(process, END_GRACE_S)
    if process.stdout is not None:
        while await process.stdout.read(65536):
            pass
    await process.wait()


async def _exited(process: asyncio.subprocess.Process, within: float) -> bool:
    """Whether the process itself exited within `within` seconds: its exit status, not the end of its pipes."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    while process.returncode is None:
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(_EXIT_POLL_S)
    return True
