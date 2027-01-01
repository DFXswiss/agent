"""One job on one thread of its own (ADR-4716 section 2).

The hub's job runner (`agent_hub.jobs.runner`) shares its few threads among all jobs, so a job may wait for a thread
while others wait for a lock.
A `Lane` runs one job alone: `begin` lets its passes run, one after another with the job's interval between them, and
`halt` ends that after the running pass.
A pass that fails is logged and the next one runs after the interval, as in the job runner.
A lane never runs two passes at once, also when `begin` follows a `halt` before the running pass ended.
After the last pass before a halt the lane calls the job's `on_halt` on the same thread, so what the job keeps between its
passes does not outlast its duty.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from agent_hub.http import timing
from agent_hub.jobs import Job

LOG = logging.getLogger("agent_hub.jobs")
THREAD_PREFIX = "agent-hub-lane-"


class Lane:
    """The thread of one job (module docstring); `begin`, `halt`, `busy` and `running_for` on any thread."""

    def __init__(self, job: Job, context: Any, *, timer: Callable[[], float] = time.monotonic) -> None:
        self.job = job
        self._context = context
        self._timer = timer
        self._changed = threading.Condition()
        self._on = False
        self._ended = False
        self._since: float | None = None
        self._thread: threading.Thread | None = None

    @property
    def on(self) -> bool:
        """Whether passes may begin now."""
        return self._on

    @property
    def busy(self) -> bool:
        """Whether a pass runs now."""
        return self._since is not None

    def running_for(self) -> float:
        """The seconds the running pass has taken, 0 without one."""
        since = self._since
        return 0.0 if since is None else max(0.0, self._timer() - since)

    def begin(self) -> None:
        """Let the passes run from now on; the first one begins at once, or right after the pass that still runs. The
        job hears of it before (`Job.on_duty`): another process may have run it since this one's last pass."""
        with self._changed:
            if self._ended:
                return
            if not self._on and self.job.on_duty is not None:
                self.job.on_duty()
            self._on = True
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name=THREAD_PREFIX + self.job.name, daemon=True)
                self._thread.start()
            self._changed.notify_all()

    def halt(self) -> None:
        """No further pass begins; the running one ends by itself (`busy`)."""
        with self._changed:
            self._on = False
            self._changed.notify_all()

    def stop(self, timeout: float) -> bool:
        """`halt` for good, and wait up to `timeout` seconds for the running pass; whether it ended."""
        with self._changed:
            self._ended = True
            self._on = False
            self._changed.notify_all()
            thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, timeout))
        return not thread.is_alive()

    def _run(self) -> None:
        while self._next():
            try:
                with timing.attributed(self.job.name):
                    self.job.run(self._context)
            except Exception:
                LOG.error("job %s failed", self.job.name, exc_info=True)
            with self._changed:
                self._since = None
                self._changed.wait_for(lambda: not self._on, timeout=self.job.interval_seconds)

    def _next(self) -> bool:
        """Wait until a pass may begin and mark it as running; False once the lane was stopped."""
        while True:
            with self._changed:
                if self._on:
                    self._since = self._timer()
                    return True
            self._halted()  # without the lock: it may ask the database
            with self._changed:
                self._changed.wait_for(lambda: self._on or self._ended)
                if self._ended:
                    return False

    def _halted(self) -> None:
        """No pass may begin now: the job gives back what it keeps between its passes."""
        if self.job.on_halt is None:
            return
        try:
            self.job.on_halt()
        except Exception:
            LOG.error("job %s failed at its halt", self.job.name, exc_info=True)
