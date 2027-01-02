"""Daemon start and runner removal (docs/platform/spec/05-runner.md sections 1.1, 1.2, 1.4).

`run_daemon`: report each retired setting that is still set (`runner.config_ignored name=VM_DISK_GIB
disk_gib_per_core=15`, once per start) and each former setting the hub decides now (`runner.config_moved
name=SESSION_IDLE_SECONDS`, a warning once per start, `config.MOVED_TO_HUB`, `_announce`: its value is not read, the
hub's decisions apply, ADR-820), prepare the home (0700;
`log/`; `tmp/` wiped), start the own PostgreSQL cluster, apply the store migrations, open the pools
(`store.pool.open_store`, sized by `STORE_CONNECTIONS` or the number of daemon tasks), run the supervisor with the
discovered tasks and shutdown hooks, then cancel the asyncio tasks that outlived the supervisor, close the pool and
stop the cluster. Once the supervisor returned the process ends within `EXIT_GRACE_S` whatever still
runs (`ExitWatchdog`, HOT-59). Every line the daemon logs carries its time as first field (`ts=`,
`logstamp.Stamped`, HOT-42); while the event loop runs, the lines are written in a thread of their own
(`logstamp.Background`), so a slow log never holds the loop.

`uninstall_runner`: unload the service, call the registered cleaners (`<area>/uninstall.py:CLEANERS`, for example
the VM deletion) while the store still exists, stop the cluster and delete the store and runner data; the
identity files are deleted too unless `keep_identity` is set. A failing cleaner stops the removal before anything
is deleted, so it can be repeated.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import shutil
import sys
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO, cast

from agent_runner import files, loopselect, registry, rlimits, service, taskkeys, vm_size
from agent_runner.config import TOKEN_FILE_NAMES, TOKEN_FILES_REPLACED, Config
from agent_runner.errors import RunnerError
from agent_runner.failplace import describe
from agent_runner.host import Host
from agent_runner.identity import Identity, ensure_private_dir, remove_identity
from agent_runner.logstamp import Background, Stamped
from agent_runner.store.cluster import restart_inherited, start_store, stop_store, store_exists, store_owner
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_store, server_connections, store_size
from agent_runner.supervisor import Supervisor, SupervisorPolicy
from agent_runner.vm import building, lima

# Runner data below the home that `uninstall` deletes (the identity files are handled separately).
DATA_ENTRIES = ("pg", "golden", "log", "tmp", "vm", building.LOCK_NAME, building.GATE_NAME, service.PLIST_NAME)
FORMER_ENTRIES = ("github-archives",)
"""Entries of the home an earlier version kept and this one does not (`prepare_home` removes them): the GitHub archives
of HOT-52 (`github.archives.FORMER_DIRECTORY`; named here, because the daemon's start imports no GitHub module)."""
# 05-runner.md section 1.1: exit within 10 s of SIGTERM. The supervisor gets 7 s; the teardowns still running (1 s),
# the cancelled remaining tasks (0.5 s), closing the pool (at most 1 s) and the fast cluster stop use the rest.
SUPERVISOR_STOP_S = 7.0
SWITCH_INTERVAL_S = 0.0002
"""`sys.setswitchinterval` of the daemon (CPython default 5 ms): a file walk in a worker thread gives the
interpreter lock up at every system call and waited up to the whole interval for it while the loop was busy
(HOT-52 stage 4, the same measurement as the guest's `control.SWITCH_SECONDS`)."""
TEARDOWN_S = 1.0
"""How long the daemon waits for teardown tasks (`registry.TEARDOWN`, a shielded VM deletion) before it cancels them."""
STRAY_TASKS_S = 0.5
"""How long the daemon waits for the tasks outside the supervisor it cancelled, before it closes the pool."""
POOL_CLOSE_S = 1.0
EXIT_GRACE_S = 10.0
"""After the supervisor returned, the process ends at the latest after this many seconds (`ExitWatchdog`, HOT-59):
before the service manager's own kill (launchd: 20 s after SIGTERM), so the store is still stopped."""
EXIT_FAILURE = 1


@dataclass
class DaemonContext:
    """Passed to every daemon task and shutdown hook."""

    config: Config
    identity: Identity | None
    host: Host
    dsn: str
    pool: Any
    log: TextIO
    stopping: asyncio.Event = field(default_factory=asyncio.Event)
    restart: Callable[[str], None] | None = None
    """`Supervisor.restart` of the running daemon: end it for a new process (`selfcheck`)."""


@dataclass(frozen=True)
class UninstallContext:
    """Passed to every cleaner; `dsn` is None when no store exists."""

    config: Config
    host: Host
    dsn: str | None


def prepare_home(config: Config) -> None:
    """Create the home, `log/` and an empty `tmp/` (per-operation scratch, wiped at start), all 0700; what an earlier
    version kept and this one does not goes (`FORMER_ENTRIES`)."""
    ensure_private_dir(config.home)
    ensure_private_dir(config.log_dir)
    for name in FORMER_ENTRIES:
        _remove(config.home / name)
    _remove(config.tmp_dir)
    ensure_private_dir(config.tmp_dir)


def _remove(path: Path) -> None:
    """Delete a file, a symbolic link (never its target) or a directory tree; missing paths are fine."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _announce(config: Config, announce: Callable[[str, dict[str, str | int]], None]) -> None:
    """The settings of an older device configuration, once per start: a retired one is not read (`VM_DISK_GIB`: the
    disk follows the cores, ADR-1085 D3; `POOL_SIZE`: no device holds a VM ready any more; `CENTRAL_BUILDS`: the hub's
    switch `central_builds`, ADR-538 section 4c; the settings of the operator's token files,
    `config.TOKEN_FILE_NAMES`: a token file is no subscription any more, ADR-538, and the line names what replaces it);
    a former setting the hub decides now (`config.MOVED_TO_HUB`) is not read either - a warning at every start until the
    device configuration drops it, so an operator sees that the value set there no longer counts (ADR-820)."""
    for name in config.ignored:
        if name == "VM_DISK_GIB":
            announce("config_ignored", {"name": name, "disk_gib_per_core": vm_size.GIB_PER_CPU})
        elif name in TOKEN_FILE_NAMES:
            announce("config_ignored", {"name": name, "reason": TOKEN_FILES_REPLACED})
        else:
            announce("config_ignored", {"name": name, "reason": "decided_by_hub"})
    for name in config.moved:
        announce("config_moved", {"name": name, "reason": "decided_by_hub"})


def run_daemon(
    config: Config,
    identity: Identity | None,
    host: Host,
    *,
    announce: Callable[[str, dict[str, str | int]], None],
    shared: bool = False,
) -> int:
    """Run the daemon in the foreground; returns the exit code (0 after SIGTERM; a failing task no longer ends the
    daemon, HOT-59). `shared`: the account is the owner's of an own device (`run --account-shared`), whose own session
    counts in the process limit (`rlimits.bound_runner`).

    The daemon runs as the unprivileged runner account (05 section 1.1); root is refused (`run_as_root`).
    """
    if host.geteuid() == 0:
        raise RunnerError("run_as_root")
    _announce(config, announce)
    prepare_home(config)
    specs = registry.tasks(host.package)
    connections = store_size(config.store_connections, len(specs))
    # HOT-61: enough open files for the largest build-out, before PostgreSQL (which inherits the limit) starts
    started = cast(TextIO, Stamped(host.stderr))
    open_files = files.start(connections, started)
    # ADR-2020 L2 and L3: the daemon, PostgreSQL and every helper stay within the account's and their own limits
    rlimits.bound_runner(connections, open_files[0], started.write, shared=shared)
    # the cluster carries the daemon's pools, whose size follows the host (HOT-42, `store.pool.store_size`)
    wanted = server_connections(connections)
    # the daemon restarts and starts its cluster alone - never under a command that uses it - and is then a user of
    # it for its whole life: a command beside it never stops it (`store_owner`, `store_user`)
    in_use = functools.partial(started.write, "runner.store waiting reason=in_use\n")
    with store_owner(config.pg_dir, in_use) as share:
        if restart_inherited(config.pg_dir, host.cluster):  # HOT-61: the cluster takes this daemon's limits
            started.write("runner.store restarted reason=inherited\n")
        dsn = start_store(config.pg_dir, host.cluster, connections=wanted)
        share()
        # one stop of the store, by the main path or the exit watchdog, whichever comes first (review of HOT-59)
        stop = _once(functools.partial(stop_store, config.pg_dir, host.cluster))
        try:
            result = migrate(dsn)
            announce("migrate", {"result": result.line})
            if result.status == "failed":
                raise RunnerError("migration_failed", result.step)
            hooks = registry.shutdown_hooks(host.package)
            for name in config.retired:  # a fixed capacity limit of an older runner.env: once per start, then ignored
                announce("config.ignored", {"name": name, "reason": "fixed_limit_removed"})
            announce("run", {"tasks": len(specs), "enrolled": "yes" if identity is not None else "no"})

            # the daemon log's writer (`logstamp.Background`); the watchdog writes what waits before it ends the process
            out = Background(host.stderr)
            # started before the event loop: arming it later needs no new thread (`ExitWatchdog`)
            watchdog = ExitWatchdog(EXIT_GRACE_S, stop, host.stderr, hard_exit=host.hard_exit, drain=out.close)
            served: list[int] = []
            closed = False

            async def serve() -> int:
                served.append(
                    await _drained(
                        _serve(
                            config,
                            identity=identity,
                            host=host,
                            dsn=dsn,
                            specs=specs,
                            hooks=hooks,
                            open_files=open_files,
                            arm_exit=watchdog.arm,
                            out=out,
                        )
                    )
                )
                return served[0]

            interval = sys.getswitchinterval()
            sys.setswitchinterval(SWITCH_INTERVAL_S)  # HOT-52 stage 4: file walks in threads beside the loop
            try:
                code = loopselect.run(serve())
                closed = True
                return code
            except Exception as error:
                if not served:
                    raise
                # the daemon decided its code; only closing the loop failed - the runner starts a thread to shut
                # down the default executor, which a process out of threads cannot (`selfcheck`): keep the code
                started.write(f"runner.loop_close_failed code={served[0]} {describe(error)}\n")
                return served[0]
            finally:
                sys.setswitchinterval(interval)
                out.close()
                # the event loop ended in time (or the daemon never decided to end): the process ends on its own way.
                # After any failure once it was armed the watchdog stays: the executor's threads may never have been
                # shut down, and the interpreter's exit would wait for one that hangs in a `limactl` call
                if closed or not watchdog.armed.is_set():
                    watchdog.cancel()
        finally:
            stop()


async def _drained(served: Awaitable[int]) -> int:
    """The daemon's code; on every path the `limactl` calls still running (a deletion behind a start its stop abandoned,
    KOR-03) end first (`lima.drain`), before the loop does and while the exit watchdog is armed: their pool is not the
    default one whose threads `asyncio.run` joins."""
    try:
        return await served
    finally:
        await lima.drain()


def _once(action: Callable[[], None]) -> Callable[[], None]:
    """`action` run at most once, also from two threads (the main path and the exit watchdog); a second call waits for
    the first to end and returns."""
    lock = threading.Lock()
    done: list[bool] = []

    def run() -> None:
        with lock:
            if done:
                return
            done.append(True)
            action()

    return run


class ExitWatchdog:
    """Make sure the daemon process ends once it decided to (HOT-59): `seconds` after `arm(code)` a daemon thread stops
    the store (`before`, best effort) and ends the process with `code`, whatever still runs - a task that ignores its
    cancellation, a thread of `lima.blocking` in a long `limactl` call, a pool that waits. On 2026-12-01 the daemon
    closed its pool after the restart limit but its process lived on (`PoolClosed`), so the service manager never
    restarted it. A process that ends in time never sees it fire (it is a daemon thread); `cancel()` ends the watch.

    The thread is started with the watchdog, before the event loop runs, and only waits until it is armed: on
    2026-12-02 the daemon could start no thread any more, and a timer started only at the end would have failed exactly
    when the daemon had to end itself (`selfcheck`), skipping the close of the pool."""

    def __init__(
        self,
        seconds: float,
        before: Callable[[], None],
        log: TextIO,
        hard_exit: Callable[[int], None] = os._exit,
        drain: Callable[[], None] = lambda: None,
    ) -> None:
        self.seconds = seconds
        self.before = before
        self.log = log
        self.hard_exit = hard_exit
        self.drain = drain
        """Writes the daemon log's waiting lines first (`logstamp.Background.close`), so they come before this one."""
        self.code = EXIT_FAILURE
        self.armed = threading.Event()
        self.cancelled = threading.Event()
        self.thread = threading.Thread(target=self._watch, name="exit-watchdog", daemon=True)
        self.thread.start()

    def arm(self, code: int) -> None:
        """From now on the process ends with `code` within `seconds`."""
        self.code = code
        self.armed.set()

    def cancel(self) -> None:
        self.cancelled.set()
        self.armed.set()

    def _watch(self) -> None:
        self.armed.wait()
        if self.cancelled.wait(self.seconds):
            return
        with contextlib.suppress(Exception):
            self.drain()
        with contextlib.suppress(Exception):
            self.log.write(f"runner.exit_forced code={self.code} after_s={self.seconds:g}\n")
            self.log.flush()
        with contextlib.suppress(Exception):
            self.before()
        self.hard_exit(self.code)


def _pool_task(task: asyncio.Task[Any]) -> bool:
    """A worker of the store's pool (psycopg_pool): it ends with `pool.close`, never by a cancel from outside."""
    code = getattr(task.get_coro(), "cr_code", None)
    return code is not None and "psycopg_pool" in code.co_filename


async def _finish_stray_tasks(timeout: float, before: set[asyncio.Task[Any]], teardown: float = 0.0) -> int:
    """End every asyncio task that outlived the supervisor (implicit starts, captures, log shippers) - not the current
    one, not those that ran before the daemon's tasks (`before`: the pool's own) and no worker of the pool - so none
    uses the pool after it is closed; returns how many there were. Teardowns (`registry.TEARDOWN`: a shielded VM
    deletion) first get `teardown` seconds to end on their own; then every one left is cancelled and waited for at most
    `timeout`. A cancelled task's open transaction rolls back (psycopg); what it did not commit, the next daemon's
    reconciliation finds (a row left `deleting` keeps its reason)."""
    current = asyncio.current_task()

    def stray() -> list[asyncio.Task[Any]]:
        return [
            task
            for task in asyncio.all_tasks()
            if task is not current and task not in before and not task.done() and not _pool_task(task)
        ]

    def is_teardown(task: asyncio.Task[Any]) -> bool:
        return task.get_name().startswith(registry.TEARDOWN)

    first = stray()
    # the others are cancelled first: a cancelled implicit start begins its own teardown then (review of HOT-59) - one
    # that awaits something else first begins it later; it is still waited for (`_to_the_end`), within `timeout`
    for task in first:
        if not is_teardown(task):
            task.cancel()
    await asyncio.sleep(0)
    teardowns = [task for task in stray() if is_teardown(task)]
    if teardowns and teardown > 0:
        await asyncio.wait(teardowns, timeout=teardown)
    left = stray()
    for task in left:
        task.cancel()
    if left:
        await asyncio.wait(left, timeout=timeout)
    return len({*first, *teardowns, *left})


async def _serve(
    config: Config,
    *,
    identity: Identity | None,
    host: Host,
    dsn: str,
    specs: list[registry.TaskSpec],
    hooks: list[registry.ShutdownHook],
    open_files: tuple[int, int],
    arm_exit: Callable[[int], None],
    out: Background,
) -> int:
    # every line of the daemon log with its time (HOT-42), written beside the event loop (`logstamp.Background`)
    log = cast(TextIO, Stamped(cast(TextIO, out)))
    pool = await open_store(dsn, store_size(config.store_connections, len(specs)), log=log)
    before = asyncio.all_tasks()  # the pool's workers: they end with `pool.close`
    code = EXIT_FAILURE
    try:
        async with pool.connection() as conn:  # for `agent-runner doctor` (check `open_files`, HOT-61)
            await conn.execute(
                "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (files.STATE_KEY, f"{open_files[0]} {open_files[1]}"),
            )
        # the keys that seal each task's operation results, destroyed by the task's wipe (ADR-776 section 2a)
        keys = taskkeys.TaskKeys.for_home(config.home)
        taskkeys.install(keys)
        await asyncio.to_thread(keys.warm)  # into memory: no writer reads a key file inside its transaction
        context = DaemonContext(config=config, identity=identity, host=host, dsn=dsn, pool=pool, log=log)
        supervisor = Supervisor(
            specs,
            hooks=hooks,
            clock=host.clock,
            sleep=host.sleep,
            policy=SupervisorPolicy(stop_timeout=SUPERVISOR_STOP_S),
            log=log,
            install_signals=host.install_signals,
        )
        context.restart = supervisor.restart
        code = await supervisor.run(context)
        return code
    finally:
        arm_exit(code)  # from here on the process ends within EXIT_GRACE_S, whatever still runs (HOT-59)
        if stray := await _finish_stray_tasks(STRAY_TASKS_S, before, teardown=TEARDOWN_S):
            log.write(f"runner.stray_tasks cancelled={stray}\n")
            log.flush()
        await pool.close(timeout=POOL_CLOSE_S)


def uninstall_runner(config: Config, host: Host, *, keep_identity: bool) -> dict[str, str | int]:
    """Remove the runner from this device; returns the facts to report.

    The LaunchDaemon needs root, the store and the VMs belong to the runner account (PostgreSQL and Lima refuse or
    misbehave as root). As root: unload and remove the service, then run `uninstall` again as the account named in
    the plist (`sudo -u`), with the plist's environment. As the runner account: refuse while a system service is
    still installed (`service_installed`: run with sudo), otherwise remove everything else.
    """
    if host.geteuid() == 0:
        return _uninstall_as_root(config, host, keep_identity=keep_identity)
    if host.under_pytest:
        removed_plist = service.uninstall(config, host)
    elif service.plist_path(config, host).exists():
        raise RunnerError("service_installed")
    else:
        removed_plist = False
    cleaners = registry.cleaners(host.package)
    dsn = start_store(config.pg_dir, host.cluster) if store_exists(config.pg_dir, host.cluster) else None
    for cleaner in cleaners:
        try:
            cleaner.run(UninstallContext(config=config, host=host, dsn=dsn))
        except Exception:
            raise RunnerError("uninstall_failed", cleaner.name) from None
    stop_store(config.pg_dir, host.cluster)
    for entry in DATA_ENTRIES:
        _remove(config.home / entry)
    if not keep_identity:
        remove_identity(config.home)
        if config.home.is_dir() and not any(config.home.iterdir()):
            config.home.rmdir()
    return {
        "service": "removed" if removed_plist else "absent",
        "cleaners": len(cleaners),
        "store": "deleted",
        "identity": "kept" if keep_identity else "deleted",
    }


def _launchd_account_env(host: Host, name: str) -> dict[str, str]:
    """What launchd sets for a LaunchDaemon with `UserName` below the plist's `EnvironmentVariables` (which win):
    `HOME`, `USER`, `LOGNAME` and `SHELL` of the account (`host.account`). The installers write none of them into the
    plist and `env -i` drops the `HOME` of `sudo -H`, so the account step gets them from here: without `HOME` Lima's
    `limactl` stops and the VM cleaner fails. An account the database does not know is `service_user_invalid`, before
    anything is removed."""
    account = host.account(name)
    if account is None:
        raise RunnerError("service_user_invalid")
    found = {"HOME": str(account.home), "USER": name, "LOGNAME": name}
    if account.shell is not None:
        found["SHELL"] = account.shell
    return found


def _uninstall_as_root(config: Config, host: Host, *, keep_identity: bool) -> dict[str, str | int]:
    data = service.read_plist(service.plist_path(config, host))
    user = data.get("UserName") if data is not None else None
    env = data.get("EnvironmentVariables") if data is not None else None
    if (
        not isinstance(user, str)
        or not isinstance(env, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        # Without an installed service the runner account is unknown: run `uninstall` as that account instead.
        raise RunnerError("uninstall_as_root")
    account = service.runner_user(host, user)
    merged = {**_launchd_account_env(host, account), **env}
    service.uninstall(config, host)
    argv = ["-u", account, "-H", "--", "/usr/bin/env", "-i", *(f"{k}={v}" for k, v in sorted(merged.items()))]
    argv += [*host.cli(), "uninstall", *(["--keep-identity"] if keep_identity else [])]
    done = host.sudo(argv)
    for line in (done.stdout + done.stderr).splitlines():
        host.stderr.write(f"runner.uninstall_step {line}\n")
    if done.returncode != 0:
        raise RunnerError("uninstall_failed", "runner_account")
    return {"service": "removed", "user": account, "identity": "kept" if keep_identity else "deleted"}
