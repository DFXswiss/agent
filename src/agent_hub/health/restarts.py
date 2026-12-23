"""The hub records its own starts and stops and the memory events of its container (task 01a29f27, `health.restarts`).

**Why.** In December 2026 the production hub was killed by the kernel for memory about 37 times a day for three days,
and nothing raised an alarm: its container was simply started again, and the host runs no exporter that would have
seen the container's state. So the hub keeps the evidence itself, in its own database, its own log and its own
textfile.

**What.**

- The job `health.restarts` runs its first pass right after the start (not `at_start`: a failure of this record must
  never stop the hub from starting). It reads cgroup v2 `memory.events` of the process's own cgroup
  (`MEMORY_EVENTS`: the fields `max`, `oom` and `oom_kill`; None where the file does not exist or does not read as
  one), reads the newest record and the starts of the last `WINDOW` (one bounded statement each, on the index
  `hub_start_at`) and appends one row `start` to `hub.hub_start` (migration `20261222203500_hub_start`) with the
  version, the commit, whether the record before it is a `stop` (`clean`) and the `oom_kill` count read.
- It then writes one line on the logger `LOGGER`, at WARNING when `oom_kill` is above 0, the process before did not
  stop in order (`clean=no`) or `starts_1h` reaches `STARTS_1H_WARNING`, else at INFO:
  `hub.start oom_kill=<n|-> starts_1h=<n> starts_24h=<n> unclean_24h=<n> clean=<yes|no|first>`.
- Every later pass reads `memory.events` again, without a statement.
- The orderly shutdown of the hub appends a row `stop` (`stop`, from the app's lifespan), only in a process that
  recorded its start. It is the first step of the shutdown, before the jobs are stopped (up to 10 s), so Docker's
  default stop timeout of 10 s does not turn an orderly deploy into an unclean start; it waits at most
  `STOP_TIMEOUT_SECONDS` for a connection, and a failure is logged and never holds the shutdown up.
- **The gap.** The start is recorded by the job's first pass, right after the start, not in the start itself: a
  failure there must never stop the hub, and the start waits for nothing. A process that ends before its first pass
  (killed within its first moments) leaves no row at all, so the next start reads the `stop` before it and says
  `clean=yes`. Every start that got its first pass is counted.
- The counts are kept in memory (`STATE`): the start times of the last `WINDOW` read at the start (at most
  `WINDOW_LIMIT`) and this start. `GET /v1/platform/fleet` (`hub_starts`) and `agent_hub.prom` count them when they
  are read, without a statement and without a file (ADR-1191).

**The container's counter.** Checked with Docker on cgroup v2 (systemd cgroup driver, restart policy `always`): when
the main process of a container ends, Docker starts the container again in a new cgroup, and its `memory.events`
starts at 0. A container whose main process was killed for memory again and again (Docker's restart count 7 after 25
seconds) read `oom_kill 0` at each of the seven starts it logged. The counter survives only the kill of another process
of the container, which leaves the container running (a child killed for memory read `oom_kill 1` in the same
container). So `oom_kill` above 0 at a start names a kill of another process of the container since it was created;
the kill of the hub process itself shows as `clean=no`: the process before it wrote no `stop`. A stop that was not
orderly for another reason (a kill after the stop timeout, a crash of the host) shows the same, so `clean=no` says
that the process ended without its shutdown, not why.

Nothing about a request, a user or a value is recorded: the times, the version, the commit and the counters only.
Rule E-66: the rows are never changed or deleted (append-only, a few per day; a `record` of `agent_hub.storage.bounds`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub import __version__
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7

LOGGER = "agent_hub.restarts"
"""The logger of the line `hub.start`; the served hub writes it at INFO on stderr (`agent_hub.cli.log_config`)."""
LOG = logging.getLogger(LOGGER)
MEMORY_EVENTS = "/sys/fs/cgroup/memory.events"
"""cgroup v2's memory events of the process's own cgroup (inside a container: the container's cgroup)."""
EVENT_FIELDS = ("max", "oom", "oom_kill")
"""The fields of `memory.events` the hub keeps: the times the cgroup reached its limit, the times its memory could not
be reclaimed, and the processes the kernel killed for it."""
MAX_EVENTS_BYTES = 4096
"""`memory.events` is a few lines; a longer read is no such file."""
REFRESH_SECONDS = 60.0
"""How often a pass reads `memory.events` again after the first."""
WINDOW = timedelta(hours=24)
HOUR = timedelta(hours=1)
WINDOW_LIMIT = 1000
"""At most this many starts of the last `WINDOW` are read: about one start every 90 seconds for a whole day, far
beyond any crash loop worth counting more precisely; the counts then say `WINDOW_LIMIT`."""
STOP_TIMEOUT_SECONDS = 2.0
"""The longest the row `stop` waits for a pooled connection at the shutdown."""
STARTS_1H_WARNING = 3
"""From this many starts within an hour (this one included) the line `hub.start` is a warning."""


def read_events(path: str = MEMORY_EVENTS) -> dict[str, int] | None:
    """The fields `EVENT_FIELDS` of a `memory.events` file; None where the file does not exist, cannot be read, is
    longer than `MAX_EVENTS_BYTES`, or lacks one of the fields or holds it as no count."""
    try:
        with open(path, encoding="ascii") as found:
            text = found.read(MAX_EVENTS_BYTES + 1)
    except (OSError, ValueError):
        return None
    if len(text) > MAX_EVENTS_BYTES:
        return None
    values: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in EVENT_FIELDS and parts[1].isdigit():
            values[parts[0]] = int(parts[1])
    return values if set(values) == set(EVENT_FIELDS) else None


@dataclass(frozen=True)
class Previous:
    """What the database holds before this start: the newest record's kind (None: no record, the first start) and
    the starts of the last `WINDOW` with whether each followed an orderly stop."""

    kind: str | None
    starts: tuple[tuple[datetime, bool | None], ...]


def read_previous(connection: psycopg.Connection[Any], now: datetime) -> Previous:
    """The newest record and the starts since `now - WINDOW`, newest first, at most `WINDOW_LIMIT` (two statements on
    the index `hub_start_at`)."""
    newest = connection.execute("SELECT kind FROM hub.hub_start ORDER BY at DESC LIMIT 1").fetchone()
    rows = connection.execute(
        "SELECT at, clean FROM hub.hub_start WHERE kind = 'start' AND at > %s ORDER BY at DESC LIMIT %s",
        (now - WINDOW, WINDOW_LIMIT),
    ).fetchall()
    return Previous(None if newest is None else str(newest[0]), tuple((row[0], row[1]) for row in rows))


def insert(
    connection: psycopg.Connection[Any],
    kind: str,
    at: datetime,
    commit: str,
    *,
    clean: bool | None = None,
    oom_kill: int | None = None,
) -> None:
    """Append one record (`start` or `stop`)."""
    connection.execute(
        "INSERT INTO hub.hub_start (id, kind, at, version, commit_sha, clean, oom_kill)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), kind, at, __version__, commit, clean, oom_kill),
    )


@dataclass(frozen=True)
class Counts:
    """The starts of the last hour and the last `WINDOW` (this one included), the starts of the last `WINDOW` that did
    not follow an orderly stop, and the time of this start."""

    starts_1h: int
    starts_24h: int
    unclean_24h: int
    last_start: datetime


def count(starts: Sequence[tuple[datetime, bool | None]], now: datetime) -> Counts | None:
    """The counts of `starts` (newest first, this start first) at `now`; None without a start."""
    if not starts:
        return None
    within = [(at, clean) for at, clean in starts if at > now - WINDOW]
    return Counts(
        starts_1h=sum(1 for at, _ in within if at > now - HOUR),
        starts_24h=len(within),
        unclean_24h=sum(1 for _, clean in within if clean is False),
        last_start=starts[0][0],
    )


def warns(counts: Counts, clean: bool | None, oom_kill: int | None) -> bool:
    """Whether the line `hub.start` is a warning (module docstring)."""
    return (oom_kill or 0) > 0 or clean is False or counts.starts_1h >= STARTS_1H_WARNING


def _word(clean: bool | None) -> str:
    return "first" if clean is None else ("yes" if clean else "no")


@dataclass
class State:
    """What the process recorded: its starts of the last `WINDOW` (newest first, its own first) and the newest
    `memory.events`. `started` is False until this process recorded its start; `stopping` is the context of the hub
    whose orderly shutdown began, so a pass of its job that still runs then records no start (a hub started later in
    the same process, as in the tests, has a context of its own). `lock` guards the fields; `phase` makes the start
    record and the stop record mutually exclusive, so a start in flight is never left without its stop."""

    starts: tuple[tuple[datetime, bool | None], ...] = ()
    events: dict[str, int] | None = None
    started: bool = False
    stopping: object = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    phase: threading.Lock = field(default_factory=threading.Lock)

    def counts(self, now: datetime) -> Counts | None:
        with self.lock:
            starts = self.starts
        return count(starts, now)

    def served(self, now: datetime) -> dict[str, Any] | None:
        """The answer's `hub_starts` (`GET /v1/platform/fleet`): None before the start is recorded."""
        found = self.counts(now)
        if found is None:
            return None
        with self.lock:
            events = self.events
        return {
            "last_start": format_time(found.last_start),
            "starts_1h": found.starts_1h,
            "starts_24h": found.starts_24h,
            "unclean_24h": found.unclean_24h,
            "oom_kill": None if events is None else events["oom_kill"],
        }

    def reset(self) -> None:
        with self.lock:
            self.starts, self.events, self.started, self.stopping = (), None, False, None


STATE = State()


def record_start(context: Any, *, state: State = STATE, path: str = MEMORY_EVENTS) -> Counts | None:
    """Record this start (module docstring) and write its line `hub.start`; None (nothing written) once the shutdown
    of this hub began. It holds `State.phase` from that check through the commit, so `stop` waits for a start in
    flight and then writes its row after it."""
    events = read_events(path)
    oom_kill = None if events is None else events["oom_kill"]
    with state.phase:
        if state.stopping is context:
            return None
        with context.pool.connection() as connection, connection.transaction():
            now = context.clock()
            previous = read_previous(connection, now)
            clean = None if previous.kind is None else previous.kind == "stop"
            insert(connection, "start", now, context.config.commit, clean=clean, oom_kill=oom_kill)
        starts = ((now, clean), *previous.starts)[:WINDOW_LIMIT]
        with state.lock:
            state.starts, state.events, state.started = starts, events, True
    counts = count(starts, now)
    assert counts is not None  # this start is one
    level = logging.WARNING if warns(counts, clean, oom_kill) else logging.INFO
    LOG.log(
        level,
        "hub.start oom_kill=%s starts_1h=%d starts_24h=%d unclean_24h=%d clean=%s",
        "-" if oom_kill is None else oom_kill,
        counts.starts_1h,
        counts.starts_24h,
        counts.unclean_24h,
        _word(clean),
    )
    return counts


def refresh(context: Any, *, state: State = STATE, path: str = MEMORY_EVENTS) -> bool:
    """One pass of `health.restarts`: the first records the start (`record_start`), every later one reads
    `memory.events` again, and a pass after the shutdown began records no start; True when this pass recorded the
    start."""
    if not state.started:
        return record_start(context, state=state, path=path) is not None
    events = read_events(path)
    with state.lock:
        state.events = events
    return False


def record_stop(context: Any, *, state: State = STATE) -> bool:
    """Append the row `stop` of an orderly shutdown; False (nothing written) in a process that did not record its
    start."""
    if not state.started:
        return False
    with context.pool.connection(timeout=STOP_TIMEOUT_SECONDS) as connection, connection.transaction():
        insert(connection, "stop", context.clock(), context.config.commit)
    with state.lock:
        state.started = False
    return True


def stop(context: Any, *, state: State = STATE) -> bool:
    """`record_stop` for the app's shutdown, after which no pass records a start. It waits up to
    `STOP_TIMEOUT_SECONDS` for a start in flight (`State.phase`), so its row follows that start's; a wait that runs
    out and a failure are logged and never hold the shutdown up."""
    if not state.phase.acquire(timeout=STOP_TIMEOUT_SECONDS):
        with state.lock:
            state.stopping = context
        LOG.error("hub.stop record skipped: the start record still runs")
        return False
    try:
        with state.lock:
            state.stopping = context
        return record_stop(context, state=state)
    except Exception:
        LOG.error("hub.stop record failed", exc_info=True)
        return False
    finally:
        state.phase.release()


def prom_lines(state: State, now: datetime) -> list[str]:
    """The lines of `agent_hub.prom` (`agent_hub.storage.textfile`): the starts of the last hour and day and the
    unclean ones of the day, and the newest `memory.events` of the container; none before the start is recorded,
    and no event line where the file is not read."""
    found = state.counts(now)
    if found is None:
        return []
    lines = [
        "# HELP agent_hub_starts Starts of the hub process in the window, this one included.",
        "# TYPE agent_hub_starts gauge",
        f'agent_hub_starts{{window="1h"}} {found.starts_1h}',
        f'agent_hub_starts{{window="24h"}} {found.starts_24h}',
        "# HELP agent_hub_unclean_starts Starts in the window whose process before ended without its orderly stop.",
        "# TYPE agent_hub_unclean_starts gauge",
        f'agent_hub_unclean_starts{{window="24h"}} {found.unclean_24h}',
    ]
    with state.lock:
        events = state.events
    if events is not None:
        lines += [
            "# HELP agent_hub_memory_events_total cgroup v2 memory.events of the hub's container since its cgroup was"
            " created.",
            "# TYPE agent_hub_memory_events_total counter",
            *(f'agent_hub_memory_events_total{{event="{name}"}} {events[name]}' for name in EVENT_FIELDS),
        ]
    return lines
