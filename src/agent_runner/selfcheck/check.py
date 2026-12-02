"""The daemon's check of itself (05-runner.md section 1.1, 08-monitoring.md sections 3 and 5).

On 2026-12-02 a runner reached the operating system's limit of threads per process. From then on every step that
starts a thread failed - on macOS that is every `asyncio.create_subprocess_exec`, so every `limactl shell` of a work
VM (`runner.workvm step_failed ... error=RuntimeError at=threading.py:...:start<agent_runner/workvm/shell.py:...`) -
for 27 minutes, until a person restarted the daemon. Each failure was caught and logged where it happened; nothing
saw that the process itself could no longer work, and a new process would have.

Every `PROBE_S` the task `self-check` asks the process three things in the event loop's own thread, so the answer
never depends on a free thread of a pool: start a thread and wait for it (`start_thread`), open and close a pipe
(`open_pipe`) and start `/usr/bin/true` (`start_process`). A refusal of the system is named by `refused`: `threads`
(`RuntimeError: can't start new thread`), `open_files` (`EMFILE`, the process's own limit; `files.exhausted`),
`open_files_in_system` (`ENFILE`, the system's file table) or `processes` (`EAGAIN` of `fork`: the processes of the
runner's account or of the system). Any other failure of a probe is no verdict on the process: it ends the round (the
supervisor logs it and restarts the task) and never restarts the daemon.

The first refused probe of a series logs `runner.alert self_check_failed reason=<reason>` and counts
`agent_runner_device_self_check_failures_total{reason}` (alert `agent-runner-self-check-failed`). A series ends only
after `CLEAR_ROUNDS` passing rounds in a row (`runner.selfcheck recovered failed_s=<n>`): at the limit a thread that
ends now and then frees a place a single probe may catch, and the series must not end on it.

Only the limits of the process itself are healed by a new process (`RESTART_REASONS`: `threads`, `open_files`). When
such a limit is still refused `RESTART_AFTER_S` after its first refusal (a series of its own: refusals of a limit
outside the process never count towards that minute, and `CLEAR_ROUNDS` rounds in a row without such a refusal end
it), the check writes `runner.alert self_restart reason=<reason> failed_s=<n>`; the task stores the restart
(`runner.sync_state` key `STATE_KEY`, so
`agent_runner_device_self_restarts_total{reason}` counts every daemon's restarts and the alarm sees one even when the
exhausted process could no longer write its metrics) and asks the supervisor to end the daemon with
`supervisor.EXIT_RESTART` (`Supervisor.restart`); launchd's `KeepAlive` starts it again. A limit outside the process
(`open_files_in_system`, `processes`) only raises the alarm: other processes hold it, and a restart would not free it
(HOT-59). At most `RESTARTS_PER_HOUR` restarts within an hour (wall time, stored with the restarts: the host's clock is
monotonic and does not survive the process): one more logs `runner.alert self_restart_held reason= restarts_1h=` once
per series instead, so a cause that comes back at once never restarts the daemon in a loop.
"""

from __future__ import annotations

import errno
import os
import subprocess
import threading
from collections.abc import Callable, Sequence
from typing import Any

from agent_runner import files

PROBE_S = 15.0
RESTART_AFTER_S = 60.0
"""How long after its first refusal a series must still be refused before the daemon ends itself for a restart."""
CLEAR_ROUNDS = 3
"""Passing rounds in a row that end a series."""
RESTARTS_PER_HOUR = 3
HOUR_S = 3600.0
JOIN_S = 5.0
TRUE = "/usr/bin/true"
REASONS = ("threads", "open_files", "open_files_in_system", "processes")
RESTART_REASONS = ("threads", "open_files")
ATTRIBUTE = "self_check"
"""The context attribute that holds the running `SelfCheck` (for its counters in the metrics)."""
STATE_KEY = "self_restarts"
"""The key in `runner.sync_state` of the restarts per reason and the wall times of the recent ones (JSON object)."""
_THREAD_REFUSED = "can't start new thread"


def _nothing() -> None:
    return None


def start_thread() -> None:
    thread = threading.Thread(target=_nothing, name="self-check", daemon=True)
    thread.start()
    thread.join(JOIN_S)


def open_pipe() -> None:
    read, write = os.pipe()
    os.close(read)
    os.close(write)


def start_process() -> None:
    subprocess.run(
        [TRUE],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=JOIN_S,
        check=False,
    )


PROBES: tuple[tuple[str, Callable[[], None]], ...] = (
    ("threads", start_thread),
    ("open_files", open_pipe),
    ("processes", start_process),
)


def refused(exc: BaseException) -> str | None:
    """What the system refused the process when `exc` (or what caused it) says so (module docstring), else None."""
    code = files.exhausted(exc)
    if code is not None:
        return "open_files" if code == "EMFILE" else "open_files_in_system"
    seen: BaseException | None = exc
    for _ in range(8):
        if seen is None:
            return None
        if isinstance(seen, RuntimeError) and str(seen).startswith(_THREAD_REFUSED):
            return "threads"
        if isinstance(seen, OSError) and seen.errno == errno.EAGAIN:
            return "processes"
        seen = seen.__cause__ or seen.__context__
    return None


def probe(probes: tuple[tuple[str, Callable[[], None]], ...] = PROBES) -> str | None:
    """The first resource the system refuses the process now, or None when every probe passed."""
    for _name, step in probes:
        try:
            step()
        except Exception as error:
            reason = refused(error)
            if reason is None:
                raise
            return reason
    return None


class SelfCheck:
    """The series of refused probes (module docstring); `look()` is one round, `due` the reason of the restart it
    decided (once per daemon). `restarts` and `recent` are the restarts of every daemon so far and the wall times of
    the recent ones (from the store, `selfcheck.tasks`)."""

    def __init__(
        self,
        log: Any,
        clock: Callable[[], float],
        wall: Callable[[], float],
        *,
        look_once: Callable[[], str | None] = probe,
        restart_after: float = RESTART_AFTER_S,
        restarts: dict[str, int] | None = None,
        recent: Sequence[float] = (),
    ) -> None:
        self.log = log
        self.clock = clock
        self.wall = wall
        self.look_once = look_once
        self.restart_after = restart_after
        self.failures = dict.fromkeys(REASONS, 0)
        """Refused probes per reason since the daemon started (`agent_runner_device_self_check_failures_total`)."""
        self.restarts = {reason: (restarts or {}).get(reason, 0) for reason in REASONS}
        """Restarts per reason of every daemon of this device (`agent_runner_device_self_restarts_total`)."""
        self.recent = list(recent)
        """Wall times of the restarts within the last hour (the bound `RESTARTS_PER_HOUR`)."""
        self.since: float | None = None
        """When the first refused probe of the current series was seen."""
        self.own_since: float | None = None
        """When the first refusal of a limit of the process itself (`RESTART_REASONS`) in this series was seen."""
        self.own_clear = 0
        """Rounds in a row without such a refusal; `CLEAR_ROUNDS` of them end that series on its own."""
        self.passes = 0
        """Passing rounds in a row within the current series."""
        self.held = False
        """The restart of the current series was held back by the bound (logged once)."""
        self.due: str | None = None

    def _line(self, text: str) -> None:
        self.log.write(text + "\n")
        self.log.flush()

    def look(self) -> str | None:
        """One round of probes; the refused resource or None."""
        reason = self.look_once()
        now = self.clock()
        if reason in RESTART_REASONS:
            self.own_clear = 0
        else:  # passed, or refused by a limit outside the process: the restart's own series ends on its own
            self.own_clear += 1
            if self.own_clear >= CLEAR_ROUNDS:
                self.own_since = None
        if reason is None:
            if self.since is not None:
                self.passes += 1
                if self.passes >= CLEAR_ROUNDS:
                    self._line(f"runner.selfcheck recovered failed_s={int(now - self.since)}")
                    self.since, self.own_since, self.passes, self.held = None, None, 0, False
            return None
        self.failures[reason] += 1
        self.passes = 0
        if self.since is None:
            self.since = now
            self._line(f"runner.alert self_check_failed reason={reason}")
        if reason in RESTART_REASONS:
            # the minute counts from the first refusal of a limit of the process itself, never from one outside it
            if self.own_since is None:
                self.own_since = now
            failed = now - self.own_since
            if failed >= self.restart_after and self.due is None:
                self._decide(reason, failed)
        return reason

    def _decide(self, reason: str, failed: float) -> None:
        """Restart for `reason` unless the bound of restarts within an hour holds it back."""
        wall = self.wall()
        self.recent = [at for at in self.recent if wall - at < HOUR_S]
        if len(self.recent) >= RESTARTS_PER_HOUR:
            if not self.held:
                self.held = True
                self._line(f"runner.alert self_restart_held reason={reason} restarts_1h={len(self.recent)}")
            return
        self.due = reason
        self.restarts[reason] += 1
        self.recent.append(wall)
        self._line(f"runner.alert self_restart reason={reason} failed_s={int(failed)}")


def _found(context: Any) -> SelfCheck | None:
    found: SelfCheck | None = vars(context).get(ATTRIBUTE)
    return found


def failures(context: Any, reason: str) -> int:
    """The refused probes of `reason` of the daemon's check (0 before it ran)."""
    found = _found(context)
    return found.failures[reason] if found is not None else 0


def restarts(context: Any, reason: str) -> int | None:
    """The restarts of `reason` of every daemon of this device; None until the check has read them from the store, so
    the series is left out rather than reported as 0 (a 0 before the stored count would look like a counter reset and
    count every earlier restart again)."""
    found = _found(context)
    return found.restarts[reason] if found is not None else None
