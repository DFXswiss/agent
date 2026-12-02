"""The daemon's check of itself (05-runner.md section 1.1, 08-monitoring.md sections 3 and 5).

On 2026-12-02 a runner reached the operating system's limit of threads per process. From then on every step that
starts a thread failed - on macOS that is every `asyncio.create_subprocess_exec`, so every `limactl shell` of a work
VM (`runner.workvm step_failed ... error=RuntimeError at=threading.py:...:start<agent_runner/workvm/shell.py:...`) -
for 27 minutes, until a person restarted the daemon. Each failure was caught and logged where it happened; nothing
saw that the process itself could no longer work, and a new process would have.

Every `PROBE_S` the task `self-check` asks the process three things in the event loop's own thread, so the answer
never depends on a free thread of a pool: start a thread and wait for it (`start_thread`), open and close a pipe
(`open_pipe`) and start `/usr/bin/true` (`start_process`). A refusal of the system is named by `refused`: `threads`
(`RuntimeError: can't start new thread`), `open_files` (`EMFILE`, `ENFILE`) or `processes` (`EAGAIN` of `fork`).
Any other failure of a probe is no verdict on the process: it ends the round (the supervisor logs it and restarts
the task) and never restarts the daemon.

The first refused probe of a series logs `runner.alert self_check_failed reason=<reason>` and counts
`agent_runner_device_self_check_failures_total{reason}` (alert `agent-runner-self-check-failed`). When the probes are
still refused `RESTART_AFTER_S` after the first one, nothing in the process heals it any more: the check writes
`runner.alert self_restart reason=<reason> failed_s=<n>`, the task stores the restart (`runner.sync_state` key
`STATE_KEY`, so `agent_runner_device_self_restarts_total{reason}` counts every daemon's restarts and the alarm sees one
even when the exhausted process could no longer write its metrics) and asks the supervisor to end the daemon with
`supervisor.EXIT_RESTART` (`Supervisor.restart`); launchd's `KeepAlive` starts it again. A probe that passes ends the
series (`runner.selfcheck recovered failed_s=<n>`). A restart does not help a failure outside the process (a
broken Lima, a missing slot home): those never stop the probes, so they never restart the daemon (HOT-59).
"""

from __future__ import annotations

import errno
import os
import subprocess
import threading
from collections.abc import Callable
from typing import Any

PROBE_S = 15.0
RESTART_AFTER_S = 60.0
"""How long the probes must be refused without a pass in between before the daemon ends itself for a restart."""
JOIN_S = 5.0
TRUE = "/usr/bin/true"
REASONS = ("threads", "open_files", "processes")
ATTRIBUTE = "self_check"
"""The context attribute that holds the running `SelfCheck` (for its counters in the metrics)."""
STATE_KEY = "self_restarts"
"""The key in `runner.sync_state` of the restarts per reason (JSON object)."""
_THREAD_REFUSED = "can't start new thread"
_FILES = {errno.EMFILE, errno.ENFILE}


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
    seen: BaseException | None = exc
    for _ in range(8):
        if seen is None:
            return None
        if isinstance(seen, RuntimeError) and str(seen).startswith(_THREAD_REFUSED):
            return "threads"
        if isinstance(seen, OSError) and seen.errno in _FILES:
            return "open_files"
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
    decided (once per daemon), `restarts` the restarts of every daemon so far (from the store, `selfcheck.tasks`)."""

    def __init__(
        self,
        log: Any,
        clock: Callable[[], float],
        *,
        look_once: Callable[[], str | None] = probe,
        restart_after: float = RESTART_AFTER_S,
        restarts: dict[str, int] | None = None,
    ) -> None:
        self.log = log
        self.clock = clock
        self.look_once = look_once
        self.restart_after = restart_after
        self.failures = dict.fromkeys(REASONS, 0)
        """Refused probes per reason since the daemon started (`agent_runner_device_self_check_failures_total`)."""
        self.restarts = {reason: (restarts or {}).get(reason, 0) for reason in REASONS}
        """Restarts per reason of every daemon of this device (`agent_runner_device_self_restarts_total`)."""
        self.since: float | None = None
        """When the first refused probe of the current series was seen."""
        self.due: str | None = None

    def _line(self, text: str) -> None:
        self.log.write(text + "\n")
        self.log.flush()

    def look(self) -> str | None:
        """One round of probes; the refused resource or None."""
        reason = self.look_once()
        now = self.clock()
        if reason is None:
            if self.since is not None:
                self._line(f"runner.selfcheck recovered failed_s={int(now - self.since)}")
                self.since = None
            return None
        self.failures[reason] += 1
        if self.since is None:
            self.since = now
            self._line(f"runner.alert self_check_failed reason={reason}")
        failed = now - self.since
        if failed >= self.restart_after and self.due is None:
            self.due = reason
            self.restarts[reason] += 1
            self._line(f"runner.alert self_restart reason={reason} failed_s={int(failed)}")
        return reason


def _found(context: Any) -> SelfCheck | None:
    found: SelfCheck | None = vars(context).get(ATTRIBUTE)
    return found


def failures(context: Any, reason: str) -> int:
    """The refused probes of `reason` of the daemon's check (0 before it ran)."""
    found = _found(context)
    return found.failures[reason] if found is not None else 0


def restarts(context: Any, reason: str) -> int:
    """The restarts of `reason` of every daemon of this device (0 before the check ran)."""
    found = _found(context)
    return found.restarts[reason] if found is not None else 0
