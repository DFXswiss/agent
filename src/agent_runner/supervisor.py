"""Internal supervisor of the daemon (docs/platform/spec/05-runner.md section 1.1).

Runs the named tasks discovered from `agent_runner/<area>/tasks.py:TASKS` in one asyncio process. A task that
raises is restarted with exponential backoff 1 s -> 30 s (the backoff resets after a run of at least one restart
window). The 60 s window is measured on the task's own clock, which stands still while the task waits for its
restart (decisions/RUN-01.md). A task that returns is finished and not restarted.

More than 10 restarts of the same task within that window raise the alarm once per series of failures - log line
`runner.alert task_failing name=<task> restarts=<n>` and the task's name in `failing` - and the task stays in its
restart with the 30 s backoff; the daemon and its other tasks go on (HOT-59). Before, the limit ended the daemon with
exit 1 so the service manager would restart it; on 2026-12-01 a task that failed on a leftover of a work VM brought
down sessions, GitHub operations and the hub link that did not need it, and a restart did not help (the leftover was
still there). More than 20 failures within one hour of wall clock raise it as well (`task_failing name=<task>
failures=21 window_s=3600`): a task that runs longer than the 60 s window before each failure would never reach the
quick count. The series ends - and the alarm with it, `runner.alert task_recovered name=<task>` - once the task ran
the window of the rule that raised the alarm (60 s or one hour) without failing.

SIGTERM (and SIGINT): stop accepting work (`context.stopping` is set), await the shutdown hooks of
`<area>/shutdown.py:HOOKS` (outbox flush), cancel the tasks and return 0, all within 10 s. Running sessions are
left as they are; VMs keep running. `restart(reason)` stops the same way but returns `EXIT_RESTART`: the daemon's
check of itself (`selfcheck.check`) found that the process's own limit of threads or of open files refuses it, or its
memory stayed too high, or the watchdog of the sampling round (`metrics.tasks`) found a round hung in a way the process
cannot clear (`metrics_stuck`, `metrics_stalled`, through the same check), which only a new process heals; launchd's
`KeepAlive` starts the daemon again (log line `runner.supervisor restart_requested reason=<reason>`). A failing task
never does that (HOT-59).

A failure is logged with its type, closed code, errno name and place (`failplace.describe`: the innermost frames of the
traceback), never its message (it may carry content, a path or a secret). A task that ran out of descriptors (`EMFILE`,
`ENFILE`, also as the cause of another exception) has `errno=<code>` in its `task_failed` line and writes
`runner.alert open_files_exhausted task=<name> errno=<code> reason=too_many_open_files open=<n> limit=<soft>` on every
failure (HOT-61, `files`). A task that failed because no thread could be started (`RuntimeError: can't start new
thread`, also as the cause) has `reason=threads_exhausted` in its `task_failed` line and writes `runner.alert
threads_exhausted task=<name> threads=<n>` on every failure (`threads`).
"""

from __future__ import annotations

import asyncio
import signal
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, TextIO

from agent_runner import files, threads
from agent_runner.errors import RunnerError
from agent_runner.failplace import describe
from agent_runner.registry import ShutdownHook, TaskSpec

BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 30.0
RESTART_LIMIT = 10
RESTART_WINDOW_S = 60.0
LONG_LIMIT = 20
LONG_WINDOW_S = 3600.0
"""More than `LONG_LIMIT` failures within `LONG_WINDOW_S` of wall clock raise the alarm too: a task that runs longer
than a restart window before each failure resets the quick count every time and would never raise it."""
STOP_TIMEOUT_S = 10.0
# Share of the stop budget given to the shutdown hooks; the rest is for cancelling the tasks.
HOOK_SHARE = 0.8
EXIT_OK = 0
EXIT_RESTART = 75
"""`EX_TEMPFAIL`: the daemon ended itself so that the service manager starts a new process (`Supervisor.restart`)."""


@dataclass
class SupervisorPolicy:
    backoff_base: float = BACKOFF_BASE_S
    backoff_cap: float = BACKOFF_CAP_S
    restart_limit: int = RESTART_LIMIT
    restart_window: float = RESTART_WINDOW_S
    stop_timeout: float = STOP_TIMEOUT_S
    long_limit: int = LONG_LIMIT
    long_window: float = LONG_WINDOW_S

    def backoff(self, failures: int) -> float:
        """Delay before restart number `failures` (1-based) of an uninterrupted failure series."""
        return float(min(self.backoff_cap, self.backoff_base * 2 ** (failures - 1)))


@dataclass
class _TaskState:
    spec: TaskSpec
    # Restart times on the task's active clock (sum of its run durations; backoff waits do not count).
    restarts: list[float] = field(default_factory=list)
    active: float = 0.0
    failures: int = 0
    task: asyncio.Task[None] | None = None
    alerted: bool = False
    """The alarm of this series of failures is raised (`task_failing`)."""
    recent: list[float] = field(default_factory=list)
    """Failure times on the wall clock within `long_window` (at most `long_limit + 1`)."""
    alert_window: float = RESTART_WINDOW_S
    """How long the task must run without failing to end its alarm: the window of the rule that raised it."""
    watch: asyncio.TimerHandle | None = None
    """The pending check that ends the alarm of a task that runs without failing (`_settled`)."""


class Supervisor:
    """Keeps the daemon tasks alive; `run(context)` returns the exit code."""

    def __init__(
        self,
        specs: Sequence[TaskSpec],
        *,
        hooks: Sequence[ShutdownHook] = (),
        policy: SupervisorPolicy | None = None,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
        log: TextIO | None = None,
        install_signals: bool = True,
    ) -> None:
        names = [spec.name for spec in specs]
        duplicate = next((name for name in names if names.count(name) > 1), None)
        if duplicate is not None:
            raise RunnerError("registry_duplicate", duplicate)
        self._initial = list(specs)
        self._hooks = list(hooks)
        self.policy = policy or SupervisorPolicy()
        self._clock = clock
        self._sleep = sleep
        self._log = log if log is not None else sys.stderr
        self._install_signals = install_signals
        self._states: dict[str, _TaskState] = {}
        self._wake: asyncio.Event | None = None
        self._stopping: asyncio.Event | None = None
        self._context: Any = None
        self._exit = EXIT_OK

    def _line(self, text: str, *, prefix: str = "runner.supervisor") -> None:
        self._log.write(f"{prefix} {text}\n")
        self._log.flush()

    def _recovered(self, state: _TaskState) -> None:
        """The task ran one window without failing: its series of failures and its alarm end."""
        if state.alerted:
            state.alerted = False
            self._line(f"task_recovered name={state.spec.name}", prefix="runner.alert")

    def _settled(self, state: _TaskState) -> None:
        """The task in alarm ran the window of its alarm without failing: recovered - unless the hour's count still
        holds (a quick alarm of a task that failed more than 20 times this hour): then its alarm waits for the hour."""
        state.watch = None
        now = self._clock()
        if len([t for t in state.recent if now - t < self.policy.long_window]) > self.policy.long_limit:
            # the watch is set again for the hour: a task that now runs without failing still recovers (review of
            # HOT-59: the deferred alarm stayed raised for ever)
            state.alert_window = self.policy.long_window
            state.watch = asyncio.get_running_loop().call_later(self.policy.long_window, self._settled, state)
            return
        self._recovered(state)

    def _exhausted(self, name: str, code: str | None, exc: BaseException) -> None:
        """The alarms of a task that ran out of descriptors (`code`, HOT-61) or could not start a thread (2026-12-02):
        never a silent restart loop."""
        if code is not None:
            self._log.write(files.alert_line(name, code) + "\n")
        if threads.exhausted(exc):
            self._log.write(threads.alert_line(name) + "\n")
        self._log.flush()

    @staticmethod
    def _unwatch(state: _TaskState) -> None:
        if state.watch is not None:
            state.watch.cancel()
            state.watch = None

    @property
    def running(self) -> list[str]:
        """Names of the tasks that currently run (sorted)."""
        return sorted(name for name, state in self._states.items() if state.task is not None and not state.task.done())

    @property
    def failing(self) -> list[str]:
        """Names of the tasks whose alarm `task_failing` is raised now (sorted)."""
        return sorted(name for name, state in self._states.items() if state.alerted)

    def request_stop(self) -> None:
        """Begin the graceful stop (signal handler; idempotent)."""
        if self._stopping is not None and self._wake is not None and not self._stopping.is_set():
            self._line("stop_requested")
            self._stopping.set()
            self._wake.set()

    def restart(self, reason: str) -> None:
        """Stop like SIGTERM, but end the daemon with `EXIT_RESTART` (module docstring); ignored once a stop began."""
        if self._stopping is None or self._stopping.is_set():
            return
        self._exit = EXIT_RESTART
        self._line(f"restart_requested reason={reason}")
        self.request_stop()

    def spawn(self, spec: TaskSpec) -> None:
        """Start an additional task while running (for example `guestlink` per VM)."""
        if self._stopping is None or self._stopping.is_set():
            raise RunnerError("supervisor_not_running")
        current = self._states.get(spec.name)
        if current is not None and current.task is not None and not current.task.done():
            raise RunnerError("registry_duplicate", spec.name)
        state = _TaskState(spec)
        self._states[spec.name] = state
        state.task = asyncio.create_task(self._keep(state), name=spec.name)

    async def cancel(self, name: str) -> None:
        """Stop the task `name` (no restart); unknown or finished names are ignored."""
        state = self._states.pop(name, None)
        if state is None or state.task is None:
            return
        state.task.cancel()
        await asyncio.gather(state.task, return_exceptions=True)

    async def _keep(self, state: _TaskState) -> None:
        assert self._stopping is not None
        loop = asyncio.get_running_loop()
        while True:
            started = self._clock()
            # a task in alarm that now runs the window of its alarm without failing has recovered (the loop's clock)
            if state.alerted:
                state.watch = loop.call_later(state.alert_window, self._settled, state)
            try:
                await state.spec.run(self._context)
            except Exception as exc:
                self._unwatch(state)  # the run failed: no recovery may be reported during the backoff below
                if self._stopping.is_set():
                    return
                ended = self._clock()
                ran = ended - started
                # the long count: failures on the wall clock, also of a task that runs longer than a window each time
                state.recent = [t for t in state.recent if ended - t < self.policy.long_window]
                state.recent = [*state.recent, ended][-(self.policy.long_limit + 1) :]
                steady = len(state.recent) > self.policy.long_limit
                if ran >= self.policy.restart_window:
                    state.failures = 0
                # recovered only after running the window of the rule that raised the alarm (60 s or one hour) - and
                # never while the hour's count still holds: no task_failing / task_recovered flapping (review of HOT-59)
                if ran >= state.alert_window and not steady:
                    self._recovered(state)
                state.failures += 1
                state.active += ran
                now = state.active
                state.restarts = [t for t in state.restarts if now - t < self.policy.restart_window]
                # bounded: a task in alarm that fails at once barely moves its clock, so the window keeps every entry
                state.restarts = [*state.restarts, now][-(self.policy.restart_limit + 1) :]
                count = len(state.restarts)
                described = describe(exc)
                code = files.exhausted(exc)
                # HOT-61: out of descriptors also as the cause of another error (describe names a direct OSError's)
                cause = "" if code is None or f"errno={code}" in described else f" errno={code}"
                self._line(f"task_failed name={state.spec.name} {described} restarts={count}{cause}")
                self._exhausted(state.spec.name, code, exc)
                quick = count > self.policy.restart_limit
                if (quick or steady) and not state.alerted:
                    state.alerted = True
                    state.alert_window = self.policy.long_window if steady else self.policy.restart_window
                    steady_detail = f"failures={len(state.recent)} window_s={state.alert_window:g}"
                    detail = f"restarts={count}" if quick else steady_detail
                    self._line(f"task_failing name={state.spec.name} {detail}", prefix="runner.alert")
                await self._sleep(self.policy.backoff(state.failures))
                if self._stopping.is_set():
                    return
                continue
            finally:
                self._unwatch(state)
            self._recovered(state)
            self._line(f"task_finished name={state.spec.name}")
            return

    async def run(self, context: Any) -> int:
        """Run until SIGTERM/SIGINT or `restart`; return the exit code (0, or `EXIT_RESTART` after `restart`; a failing
        task never ends the daemon, HOT-59).

        `context` is passed to every task and hook; when it has an attribute `stopping` that is an
        `asyncio.Event`, the supervisor uses that event as its stop flag so tasks can observe it.
        """
        loop = asyncio.get_running_loop()
        stopping = getattr(context, "stopping", None)
        self._stopping = stopping if isinstance(stopping, asyncio.Event) else asyncio.Event()
        self._wake = asyncio.Event()
        self._context = context
        installed: list[signal.Signals] = []
        if self._install_signals:
            for signum in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(signum, self.request_stop)
                installed.append(signum)
        try:
            for spec in self._initial:
                self.spawn(spec)
            self._line(f"started tasks={len(self._initial)}")
            await self._wake.wait()
            await self._graceful_stop(loop)
            return self._exit
        finally:
            for signum in installed:
                loop.remove_signal_handler(signum)

    async def _graceful_stop(self, loop: asyncio.AbstractEventLoop) -> None:
        deadline = loop.time() + self.policy.stop_timeout
        hook_deadline = loop.time() + self.policy.stop_timeout * HOOK_SHARE
        for hook in self._hooks:
            remaining = hook_deadline - loop.time()
            try:
                await asyncio.wait_for(hook.run(self._context), timeout=max(remaining, 0.0))
            except TimeoutError:
                self._line(f"hook_timeout name={hook.name}")
            except Exception as exc:
                self._line(f"hook_failed name={hook.name} {describe(exc)}")
        await self._cancel_all(max(deadline - loop.time(), 0.0))
        self._line("stopped")

    async def _cancel_all(self, timeout: float) -> None:
        tasks = [state.task for state in self._states.values() if state.task is not None and not state.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=timeout)
            for task in pending:
                self._line(f"task_unresponsive name={task.get_name()}")
