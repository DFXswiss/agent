"""Jobs of the operations page (ADR-4753; ADR-027 section 4).

- `ops.collect` (every `COLLECT_SECONDS`, and at once when it is woken): collects what the hub knows
  (`agent_hub.ops.collect.items`), stores it in one transaction and tells the platform's people when it wrote anything.
  A change the hub learns of wakes it after its commit (`agent_hub.jobs.wake`): a device that came or went, connected
  anew, reported another capacity or changed whether it is reachable (`agent_hub.ops.signals`), an operator's change of
  a device, an enrolment, a new state of the backup or of the waiting subscriptions, and, from a process of its own, a
  device a release closes or opens again (`agent_hub.release.rollout`, `agent_hub.stream.bus.wake_job`). So it reaches
  an open page in under a second (KONZEPT E-105). Wakes that follow each other closely are one pass: two passes begin
  at least `agent_hub.ops.SPACING_SECONDS` apart. The interval renews the measurements and samples the data volume,
  which announces nothing. When a row of any writer expires before the next pass, the pass is due at that moment, so
  the row turns grey in time.
- `ops.sources` (every `SOURCES_SECONDS`, and at once when it is woken): stores the items of the registered operations
  sources (`agent_hub.ops.sources`) from their stored results. What stores such a result, registers a source or retires
  one wakes it after the commit (`agent_hub.opssources.store.announce`), and a pass is due at the moment the first item
  ends. It asks no source itself. A job of its own, so a report reads no device again and neither holds up the other.
- `ops.alerts` (every `ALERTS_SECONDS`, and at once when it is woken): stores the items of the firing alerts
  (`agent_hub.ops.alerts`) from the states the jobs `alerts.evaluate` and `alerts.connections` stored. The first wakes
  it after every commit, the second after one that changed the list. It judges no rule itself. When the evaluation
  stops, a pass is due at the moment the last one ends, so the lines turn grey in time.
- `ops.log_access` (every `collect.LOG_ACCESS_SECONDS`): asks the log store once whether it answers the hub's login. A
  job of its own, so a slow log store never holds up the collection. The query runs before the transaction. The log
  store cannot announce that it no longer answers, so its state is as old as the last query. The row holds only the
  newest state; each change of it is kept as the audit row `ops.log_access` (rule E-66).

Every pass reads what it stores in its turn (`agent_hub.ops.store.turn`): the lock of the writers comes first, so a pass
that had to wait stores nothing older than the row it replaces. The pass that ends the line of a source because the
clock was set back ends the results of the sources that are dated in the future as well (`_write`). What the timed pass
of a wakeable job alone finds changed is logged as a defect of the event path (`agent_hub.ops.watch`).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.jobs import Job, wake
from agent_hub.ops import ALERTS_JOB, COLLECT_JOB, SOURCES_JOB, SPACING_SECONDS, alerts, collect, sources, store
from agent_hub.ops.watch import Reported, Watch
from agent_hub.opssources import store as registered

COLLECT_SECONDS = 15.0
SOURCES_SECONDS = 60.0
ALERTS_SECONDS = 60.0
EXPIRY_MARGIN_SECONDS = 0.05
"""Added to the moment a row expires, so the pass finds it expired."""
LOG_ACCESS_JOB = "ops.log_access"
"""The job that asks the log store, and the audit action of a change it found."""


REPORTED = Reported(SOURCES_JOB)
WATCHES: dict[str, Watch] = {
    COLLECT_JOB: Watch(COLLECT_JOB, sampled={"hub", "volume"}),
    SOURCES_JOB: REPORTED,
    ALERTS_JOB: Watch(ALERTS_JOB),
}
"""How the passes of each wakeable job began, in this process. The version of the hub is what each process says of
itself: while two of them overlap in a rollout, no event goes with it."""


def _wake_at(job: str, interval: float, end: datetime | None, now: datetime) -> None:
    """Make a pass of `job` due at `end`, if that is before its next pass."""
    if end is not None:
        left = (end - now).total_seconds() + EXPIRY_MARGIN_SECONDS
        if left < interval:
            WATCHES[job].asked()
            wake(job, after=left)


def _write(
    connection: store.Connection,
    found: Sequence[store.Item],
    now: datetime,
    *,
    owns: Collection[str],
    set_back: bool = False,
) -> tuple[store.Written, list[UUID]]:
    """`store.write`, and after the clock was set back the same end for the results of the sources
    (`agent_hub.opssources.store.withdraw`), in the one transaction: the pass that greys the line of a source greys what
    the line follows from, so neither counts again once the clock has caught up. `set_back` says so where the items do
    not. Also whom to tell of the results."""
    written = store.write(connection, found, now, owns=owns)
    ended = (set_back or written.set_back) and registered.withdraw(connection, now) > 0
    return written, registered.readers(connection) if ended else []


def _announce(written: store.Written, readers: Collection[UUID]) -> None:
    """Tell the open pages what `_write` stored, after the commit: the operations page and the one of the sources."""
    store.announce(written)
    registered.tell(readers)


def collect_items(context: Any) -> int:
    """One pass of `ops.collect`; how many items it found."""
    WATCHES[COLLECT_JOB].begin()
    with store.turn(context) as (connection, now):
        found = collect.items(connection, context.config, now, context.clock())
        written, readers = _write(connection, found, now, owns=collect.KINDS)
    WATCHES[COLLECT_JOB].ended(written)
    _announce(written, readers)
    _wake_at(COLLECT_JOB, COLLECT_SECONDS, written.expires_at, now)
    return len(found)


def _first_end(found: Collection[store.Item]) -> datetime | None:
    """When the first coloured item of `found` ends."""
    ends = (item.stale_at for item in found if item.colour != store.GREY and item.stale_at is not None)
    return min(ends, default=None)


def store_sources(context: Any) -> int:
    """One pass of `ops.sources`; how many sources it stored an item of. The hub's clock dated the results and their
    ends, so it also says which have ended and when the first one will."""
    REPORTED.begin()
    with store.turn(context) as (connection, now):
        hub_now = context.clock()
        live = sources.live(connection, hub_now)
        found = [sources.source_item(source) for source in live]
        # also a result that does not decide the line of its source
        set_back = any(store.ahead(result["received_at"], now) for source in live for result in source["items"])
        written, readers = _write(connection, found, now, owns=sources.KINDS, set_back=set_back)
    REPORTED.stored(live)
    _announce(written, readers)
    _wake_at(SOURCES_JOB, SOURCES_SECONDS, _first_end(found), hub_now)
    return len(found)


def store_alerts(context: Any) -> int:
    """One pass of `ops.alerts`; how many items it stored."""
    WATCHES[ALERTS_JOB].begin()
    with store.turn(context) as (connection, now):
        found = alerts.items(connection, now)
        written, readers = _write(connection, found, now, owns=alerts.KINDS)
    WATCHES[ALERTS_JOB].ended(written)
    _announce(written, readers)
    _wake_at(ALERTS_JOB, ALERTS_SECONDS, _first_end(found), now)
    return len(found)


def check_log_access(context: Any) -> str:
    """One pass of `ops.log_access`; the state it found. One that took longer than a newer query of another process is
    neither stored nor audited (`store.Item.outside`)."""
    found = collect.log_access_item(context.config.loki, context.clock())
    with store.turn(context) as (connection, now):
        before = store.state_of(connection, found.key)
        written, readers = _write(connection, [found], now, owns={collect.LOG_ACCESS})
        if before != found.state and found.key not in written.kept:
            detail = {"state": found.state, "from_state": before}
            append_audit(
                connection, AuditRow(at=now, actor_kind="hub", action=LOG_ACCESS_JOB, result="ok", detail=detail)
            )
    _announce(written, readers)
    return found.state


JOBS = (
    Job(COLLECT_JOB, COLLECT_SECONDS, collect_items, wakeable=True, spacing_seconds=SPACING_SECONDS),
    Job(SOURCES_JOB, SOURCES_SECONDS, store_sources, wakeable=True, spacing_seconds=SPACING_SECONDS),
    Job(ALERTS_JOB, ALERTS_SECONDS, store_alerts, wakeable=True, spacing_seconds=SPACING_SECONDS),
    Job(LOG_ACCESS_JOB, collect.LOG_ACCESS_SECONDS, check_log_access),
)
