"""The daemon's check of itself (05-runner.md section 1.1, 08-monitoring.md sections 3 and 5).

On 2026-12-02 a runner reached the operating system's limit of threads per process. From then on every step that
starts a thread failed - on macOS that is every `asyncio.create_subprocess_exec`, so every `limactl shell` of a work
VM (`runner.workvm step_failed ... error=RuntimeError at=threading.py:...:start<agent_runner/workvm/shell.py:...`) -
for 27 minutes, until a person restarted the daemon. Each failure was caught and logged where it happened; nothing
saw that the process itself could no longer work, and a new process would have.

Every `PROBE_S` the task `self-check` asks the process three things in the event loop's own thread, so the answer
never depends on a free thread of a pool: start a thread and wait for it (`start_thread`), open and close a pipe
(`open_pipe`) and start `/usr/bin/true` (`start_process`). A refusal of the system is named by `refused`: `threads`
(`RuntimeError: can't start new thread`, `threads.exhausted`), `open_files` (`EMFILE`, the process's own limit;
`files.exhausted`), `open_files_in_system` (`ENFILE`, the system's file table) or `processes` (`EAGAIN`: the
processes of the runner's account or of the system; or `spawner.SpawnRefused` `process_limit`: the device's bound of
the runner's running helpers is full, which `spawner.run` on the loop's thread answers at once). Any other failure of
a probe is no verdict on the process: it ends the round (the supervisor logs it and restarts the task) and never
restarts the daemon. CPython raises the same text
whatever made `pthread_create` fail: the process's own limit (`kern.num_taskthreads` on macOS), the system's
(`kern.num_threads`) or memory for a stack. So a `threads` refusal stays `threads` only while the process itself holds
at least `OWN_SHARE` of its own limit (`threads.count()`, as the system counts them; the limit read once with
`task_thread_limit`); below that it is `threads_in_system`. Without a known limit it stays `threads`: on another
system than macOS, and on macOS when the limit cannot be read (logged once, `runner.selfcheck thread_limit=unknown`).

Every refused probe counts `agent_runner_device_self_check_failures_total{reason}` (alert
`agent-runner-self-check-failed`). The alarm of the series is the pass alarm of the daemon's passes
(`failplace.PassAlarm`, area `selfcheck`, pass `probe`): the first refusal writes `runner.alert pass_failing
area=selfcheck pass=probe reason=<reason>` once, and `CLEAR_ROUNDS` passing rounds in a row end it (`runner.alert
pass_recovered area=selfcheck pass=probe`) - at the limit a thread that ends now and then frees a place a single probe
may catch, and the series must not end on it. The task `files-watch` (`files.Watch`) warns at 70 % of the open files;
the probe here sees the refusal itself, which decides a restart, and also one of the system's file table that no count
of the process's own descriptors shows.

Every round first reads the memory the process costs now (`procmem.memory_bytes`): above `RESTART_MEMORY_BYTES` the
round counts as refused for `memory` and the probes do not run - a process that large may fail them in a way that is
no verdict, which would end the round before its memory counted. On 2026-12-04 a runner that had grown to 5.8 GiB
stalled its event loop on every `fork` and every full collection for 1.5 to 2.2 s, and GitHub operations of sessions
stayed pending for a quarter of an hour until a person restarted it; the new process held 382 MiB. A memory that is
not read never counts.

Only the limits of the process itself are healed by a new process (`RESTART_REASONS`: `threads`, `open_files`,
`memory`). Many stalls of the event loop are no such reason: they come from blocking code, which a new process runs
again, or from the size of the process, which `memory` already covers (alert `agent-runner-loop-stalls`). When
such a limit is still refused `RESTART_AFTER_S` after its first refusal (a series of its own: refusals of a limit
outside the process never count towards that minute, and `CLEAR_ROUNDS` rounds in a row without such a refusal end
it), the check writes `runner.alert self_restart reason=<reason> failed_s=<n>`; the task stores the restart
(`runner.sync_state` key `STATE_KEY`, so `agent_runner_device_self_restarts_total{reason}` counts every daemon's
restarts and the alarm sees one even when the
exhausted process could no longer write its metrics) and asks the supervisor to end the daemon with
`supervisor.EXIT_RESTART` (`Supervisor.restart`); launchd's `KeepAlive` starts it again. The restart counts only once
it is stored (`SelfCheck.recorded`); a restart whose record failed (`runner.selfcheck save_failed`) still happens but
is neither exported nor counted for the bound below by the next daemon. A limit outside the process
(`threads_in_system`, `open_files_in_system`, `processes`) only raises the alarm: other processes hold it, and a
restart would not free it (HOT-59). At most `RESTARTS_PER_HOUR` restarts within an hour (wall time, stored with the
restarts: the host's clock is monotonic and does not survive the process): one more logs `runner.alert
self_restart_held reason= restarts_1h=` once per series instead, so a cause that comes back at once never restarts the
daemon in a loop.

The watchdog of the `metrics` task asks for its restarts here as well (`ask`, reasons `ASKED_REASONS`: a sampling
round that does not end after its cancel, or three stalled rounds in a row, 2026-12-11): they are logged, stored,
counted and bound by `RESTARTS_PER_HOUR` like the check's own, so a hang that comes back in the new process never
restarts the daemon in a loop either.

A planned restart (`PLANNED_REASONS`) can wait, so it does not cut off work that a new daemon cannot take up again: a
session that starts or resumes (`SESSION_START`: the next daemon fails a start cut off before its agent was starting,
`device_shutdown`) and an image build beside the daemon (`IMAGE_BUILD`: it uses the daemon's store until its last step,
`vm.building`). While one of them runs, `ask` answers False and logs `runner.selfcheck restart_waits reason=<reason>
for=<work>` once per wait; the asking task asks again and gets its restart in the first moment without such work. Each
kind of work holds the restart back for at most `PLANNED_WAIT_S` after the restart first met it, also when the kinds
take turns, then it comes all the same (`runner.selfcheck restart_wait_over reason=<reason> for=<work>`), so a busy
device still takes the hub's decision; a restart nobody asked for during `WAIT_LEFT_S` begins anew. On 2026-12-31 such
restarts ended starting sessions and broke an image build in its last step. Once a restart is decided or the daemon
stops (`ending`), no session of the device state is started any more: it stays `requested` and the next daemon starts
it. A restart for a fault of the process waits for nothing.
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Collection, Sequence
from typing import Any

from agent_runner import files, procmem, spawner, threads
from agent_runner.failplace import PassAlarm

PROBE_S = 15.0
RESTART_AFTER_S = 60.0
"""How long after its first refusal a series must still be refused before the daemon ends itself for a restart."""
CLEAR_ROUNDS = PassAlarm.CLEAN_PASSES
"""Rounds in a row without a refusal that end a series (the alarm's and the restart's alike)."""
AREA = "selfcheck"
PASS = "probe"
RESTARTS_PER_HOUR = 3
HOUR_S = 3600.0
JOIN_S = 5.0
"""How long a probe may take: the join of the probe's thread, the run of `/usr/bin/true`, the read of the limit."""
TRUE = "/usr/bin/true"
OWN_SHARE = 0.9
"""The share of its own limit of threads the process must hold for a thread refusal to be its own."""
LIMIT_COMMAND = ("/usr/sbin/sysctl", "-n", "kern.num_taskthreads")
REASONS = ("threads", "threads_in_system", "open_files", "open_files_in_system", "processes", "memory")
RESTART_REASONS = ("threads", "open_files", "memory")
ASKED_REASONS = ("metrics_stalled", "metrics_stuck", "vm_class", "decisions")
"""Restarts another task of the daemon asks for (`ask`): the watchdog of the `metrics` task (`metrics.tasks`), whose
round hung in a way only a new process clears, the task `vm-class` (`vm.device_class`), for a new class of the
device that every new VM must be sized with, and the reconcile step `decisions` (`decisions.reconcile`), for new
decisions of the hub that the areas read when they start (ADR-820). They take the same bound and record as the
check's own."""
PLANNED_REASONS = ("vm_class", "decisions")
"""The asked restarts an operator's decision at the hub causes (a new class, new decisions), not a fault of the daemon:
the alert `agent-runner-self-check-failed` leaves a single one out and counts them only once `RESTARTS_PER_HOUR` came
within an hour, so a decision that flaps still shows as a loop. `metrics_stalled` and `metrics_stuck` are faults."""
SESSION_START, IMAGE_BUILD = "session_start", "image_build"
"""The work a planned restart waits for (module docstring, `selfcheck.tasks.ask`)."""
PLANNED_WAIT_S = {SESSION_START: 1200.0, IMAGE_BUILD: 7200.0}
"""How long each kind of work holds a planned restart back at most: starts that follow one another without a gap as long
as a release's drain holds a device (`operations.drain.MAX_DRAIN_S`), an image build longer than its longest step may
take (an hour, `workvm.image.PROVISION_TIMEOUT_S`)."""
WAIT_LEFT_S = 300.0
"""How long nobody asks for a waiting restart before its wait counts as left: the asking tasks ask again within seconds
(`vm.device_class.INTERVAL_S`, every reconcile), so a longer silence says the decision was taken back."""
COUNTED_REASONS = (*REASONS, *ASKED_REASONS)
"""Every reason of `agent_runner_device_self_restarts_total`."""
RESTART_MEMORY_BYTES = 4 * 1024**3
"""Memory of the process above which a round counts as refused for `memory` (module docstring): ten times a fresh
daemon (about 400 MiB), twice the alert `agent-runner-memory-high`."""
ATTRIBUTE = "self_check"
"""The context attribute that holds the running `SelfCheck` (for its counters in the metrics)."""
STATE_KEY = "self_restarts"
"""The key in `runner.sync_state` of the restarts per reason and the wall times of the recent ones (JSON object)."""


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
    """Start `/usr/bin/true` the way the runner starts every helper (`agent_runner.spawner`, `posix_spawn`)."""
    spawner.run(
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
    if threads.exhausted(exc):
        return "threads"
    seen: BaseException | None = exc
    for _ in range(8):
        if seen is None:
            return None
        if isinstance(seen, OSError) and seen.errno == errno.EAGAIN:
            return "processes"
        if isinstance(seen, spawner.SpawnRefused) and seen.name == spawner.REFUSED_LIMIT:
            return "processes"  # the device's process bound (VM-58) is full: an alarm, never a restart
        seen = seen.__cause__ or seen.__context__
    return None


def task_thread_limit(log: Any, platform: str = sys.platform, command: Sequence[str] = LIMIT_COMMAND) -> int | None:
    """The limit of threads per process on macOS (`sysctl kern.num_taskthreads`); None elsewhere. On macOS a limit that
    cannot be read is logged once (`runner.selfcheck thread_limit=unknown`): every thread refusal then counts as the
    process's own."""
    if platform != "darwin":
        return None
    try:
        done = spawner.run(list(command), capture_output=True, text=True, timeout=JOIN_S, check=False)
        if done.returncode == 0:
            return int(done.stdout.strip())
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    log.write("runner.selfcheck thread_limit=unknown\n")
    log.flush()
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
        thread_limit: int | None = None,
        count_threads: Callable[[], int] = threads.count,
        memory_bytes: Callable[[], int | None] = procmem.memory_bytes,
        memory_limit: int = RESTART_MEMORY_BYTES,
    ) -> None:
        self.log = log
        self.clock = clock
        self.wall = wall
        self.look_once = look_once
        self.restart_after = restart_after
        self.thread_limit = thread_limit
        """The limit of threads per process (`task_thread_limit`), None when it is not known."""
        self.count_threads = count_threads
        self.memory_bytes = memory_bytes
        self.memory_limit = memory_limit
        """Memory of the process above which a round counts as `memory` (`RESTART_MEMORY_BYTES`)."""
        self.failures = dict.fromkeys(REASONS, 0)
        """Refused probes per reason since the daemon started (`agent_runner_device_self_check_failures_total`)."""
        self.restarts = {reason: (restarts or {}).get(reason, 0) for reason in COUNTED_REASONS}
        """Restarts per reason of every daemon of this device (`agent_runner_device_self_restarts_total`)."""
        self.recent = list(recent)
        """Wall times of the restarts within the last hour (the bound `RESTARTS_PER_HOUR`)."""
        self.alarm = PassAlarm(self._line, AREA)
        """The alarm of the refused probes (`failplace.PassAlarm`, pass `PASS`)."""
        self.own_since: float | None = None
        """When the first refusal of a limit of the process itself (`RESTART_REASONS`) in this series was seen."""
        self.own_clear = 0
        """Rounds in a row without such a refusal; `CLEAR_ROUNDS` of them end that series."""
        self.held = False
        """The restart of the current series was held back by the bound (logged once)."""
        self.asked_held: set[str] = set()
        """The asked reasons (`ask`) whose restart the bound held back, each logged once."""
        self.waits: dict[str, tuple[float, dict[str, float]]] = {}
        """Per reason of a planned restart that waits: when it was last asked for, and since when it waits for each
        kind of work it met (`_waits`)."""
        self.due: str | None = None
        self.due_at = 0.0
        """The wall time of the restart in `due`; it counts (`restarts`, `recent`) once it is stored (`recorded`)."""
        self.counted = False

    def _line(self, text: str) -> None:
        self.log.write(text + "\n")
        self.log.flush()

    def _threads(self) -> str:
        """A thread refusal of the process's own limit, or of the system's (module docstring)."""
        if self.thread_limit is None or self.count_threads() >= self.thread_limit * OWN_SHARE:
            return "threads"
        return "threads_in_system"

    def look(self) -> str | None:
        """One round of probes; the refused resource or None."""
        held = self.memory_bytes()
        if held is not None and held > self.memory_limit:
            reason: str | None = "memory"  # the probes do not run: a process this large may fail them without a verdict
        else:
            reason = self.look_once()
            if reason == "threads":
                reason = self._threads()
        now = self.clock()
        if reason is None:
            self.alarm.ok(PASS)
        else:
            self.failures[reason] += 1
            self.alarm.failed(PASS, f"reason={reason}")
        if reason in RESTART_REASONS:
            # the minute counts from the first refusal of a limit of the process itself, never from one outside it
            self.own_clear = 0
            if self.own_since is None:
                self.own_since = now
            failed = now - self.own_since
            if failed >= self.restart_after and self.due is None:
                self._decide(str(reason), failed)
        else:  # passed, or refused by a limit outside the process: the restart's series ends after CLEAR_ROUNDS
            self.own_clear += 1
            if self.own_clear >= CLEAR_ROUNDS:
                self.own_since, self.held = None, False
        return reason

    def _waits(self, reason: str, work: Collection[str]) -> bool:
        """Whether the planned restart waits for `work`, which runs now (module docstring)."""
        now = self.clock()
        asked, since = self.waits.get(reason, (now, {}))
        if now - asked > WAIT_LEFT_S:
            since = {}  # nobody asked for a while: that restart was no longer wanted, this one is another
        self.waits[reason] = now, since
        for kind in work:
            if kind not in since:
                since[kind] = now
                self._line(f"runner.selfcheck restart_waits reason={reason} for={kind}")
        if any(now - since[kind] < PLANNED_WAIT_S[kind] for kind in work):
            return True
        for kind in work:
            self._line(f"runner.selfcheck restart_wait_over reason={reason} for={kind}")
        return False

    def ask(self, reason: str, failed: float, work: Collection[str] = ()) -> bool:
        """A restart another task asks for (`ASKED_REASONS`), `failed` seconds after its trouble began: decided under
        the same bound as the check's own; True when the daemon restarts (also when a restart was decided before). A
        planned one waits for `work`, which runs now (`_waits`); that wait begins only once the bound allows it. A
        restart the bound holds back logs `self_restart_held` once per reason: the asking task asks again every interval
        until the restart comes (`metrics.tasks` pauses meanwhile and never asks for a second episode in the same
        daemon), and the held state of the probes (`held`) ends with their clean rounds, not with its."""
        if self.due is None:
            self.recent = [at for at in self.recent if self.wall() - at < HOUR_S]
            if len(self.recent) >= RESTARTS_PER_HOUR:
                if reason not in self.asked_held:
                    self.asked_held.add(reason)
                    self._line(f"runner.alert self_restart_held reason={reason} restarts_1h={len(self.recent)}")
                return False
            if reason in PLANNED_REASONS and self._waits(reason, work):
                return False
            self._decide(reason, failed)
        return self.due is not None

    def _decide(self, reason: str, failed: float) -> None:
        """Restart for `reason` unless the bound of restarts within an hour holds it back."""
        wall = self.wall()
        self.recent = [at for at in self.recent if wall - at < HOUR_S]
        if len(self.recent) >= RESTARTS_PER_HOUR:
            if not self.held:
                self.held = True
                self._line(f"runner.alert self_restart_held reason={reason} restarts_1h={len(self.recent)}")
            return
        self.due, self.due_at = reason, wall
        self._line(f"runner.alert self_restart reason={reason} failed_s={int(failed)}")

    def state(self) -> dict[str, Any]:
        """What the store keeps: the restarts per reason and the recent wall times, the decided restart included."""
        restarts, recent = dict(self.restarts), list(self.recent)
        if self.due is not None and not self.counted:
            restarts[self.due] += 1
            recent.append(self.due_at)
        return {"restarts": restarts, "recent": recent}

    def recorded(self) -> None:
        """The decided restart is stored: it counts now, once (the exported counter rises only with its record, so the
        next daemon, which reads the store, never reports fewer)."""
        stored = self.state()
        self.restarts, self.recent = stored["restarts"], stored["recent"]
        self.counted = self.due is not None


def _found(context: Any) -> SelfCheck | None:
    found: SelfCheck | None = vars(context).get(ATTRIBUTE)
    return found


def ending(context: Any) -> bool:
    """Whether the daemon stops or has decided its restart: a session start begun now would be cut off."""
    stopping = getattr(context, "stopping", None)
    if stopping is not None and stopping.is_set():
        return True
    found: SelfCheck | None = getattr(context, ATTRIBUTE, None)
    return found is not None and found.due is not None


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
