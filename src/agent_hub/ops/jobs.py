"""Jobs of the operations page (ADR-4753; ADR-027 section 4).

- `ops.collect` (every `COLLECT_SECONDS`, and at once when it is woken): collects what the hub knows
  (`agent_hub.ops.collect.items`), stores it in one transaction and tells the platform's people when it wrote anything.
  A change the hub learns of wakes it after its commit (`agent_hub.ops.told.tell`): a device that came or went,
  connected anew, reported another capacity or changed whether it is reachable (`agent_hub.ops.signals`), an operator's
  change of a device, an enrolment, a new state of the backup or of the waiting subscriptions, and, from a process of
  its own, a device a release closes or opens again (`agent_hub.release.rollout`, `agent_hub.stream.bus.wake_job`). So
  it reaches an open page in under a second (KONZEPT E-105). Wakes that follow each other closely are one pass: two
  passes begin at least `agent_hub.ops.SPACING_SECONDS` apart. The interval renews the measurements and samples the data
  volume, which announces nothing. When a row of any writer expires before the next pass, the pass is due at that
  moment, so the row turns grey in time.
- `ops.sources` (every `SOURCES_SECONDS`, and at once when it is woken): stores the items of the registered operations
  sources (`agent_hub.ops.sources`) from their stored results. What stores such a result, registers a source or retires
  one wakes it after the commit (`agent_hub.opssources.store.announce`), and a pass is due at the moment the first item
  ends. It asks no source itself. A job of its own, so a report reads no device again and neither holds up the other.
- `ops.alerts` (every `ALERTS_SECONDS`, and at once when it is woken): stores the items of the firing alerts
  (`agent_hub.ops.alerts`) from the states the jobs `alerts.evaluate` and `alerts.connections` stored. The first wakes
  it after every commit, the second after one that changed the list. A device that came, went or connected anew wakes
  it too (`agent_hub.ops.signals`), for a line shows the name of its device. It judges no rule itself. When the
  evaluation stops, a pass is due at the moment the last one ends, so the lines turn grey in time.
- `ops.log_access` (every `collect.LOG_ACCESS_SECONDS`): asks the log store once whether it answers the hub's login. A
  job of its own, so a slow log store never holds up the collection. The query runs before the transaction. The log
  store cannot announce that it no longer answers, so its state is as old as the last query. The row holds only the
  newest state; each change of it is kept as the audit row `ops.log_access` (rule E-66).

Every pass reads what it stores in its turn (`agent_hub.ops.store.turn`): the lock of the writers comes first, so a pass
that had to wait stores nothing older than the row it replaces. What a pass of a wakeable job finds changed and no event
told is logged as a defect of the event path (`agent_hub.ops.watch`).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.jobs import Job, wake
from agent_hub.ops import ALERTS_JOB, COLLECT_JOB, SOURCES_JOB, SPACING_SECONDS, alerts, collect, sources, store
from agent_hub.ops.watch import Watch

COLLECT_SECONDS = 15.0
SOURCES_SECONDS = 60.0
ALERTS_SECONDS = 60.0
EXPIRY_MARGIN_SECONDS = 0.05
"""Added to the moment a row expires, so the pass finds it expired."""
LOG_ACCESS_JOB = "ops.log_access"
"""The job that asks the log store, and the audit action of a change it found."""


WATCHES = {
    COLLECT_JOB: Watch(COLLECT_JOB, sampled={"hub", "volume"}),
    SOURCES_JOB: Watch(SOURCES_JOB),
    ALERTS_JOB: Watch(ALERTS_JOB),
}
"""How the passes of each wakeable job began, in this process. The version of the hub is what each process says of
itself: while two of them overlap in a rollout, no event goes with it."""


def _wake_at(job: str, interval: float, end: datetime | None, now: datetime) -> None:
    """Make a pass of `job` due at `end`, if that is before its next pass."""
    if end is not None:
        left = (end - now).total_seconds() + EXPIRY_MARGIN_SECONDS
        if left < interval:
            wake(job, after=left)  # no event (`agent_hub.ops.told`)


def collect_items(context: Any) -> int:
    """One pass of `ops.collect`; how many items it found."""
    WATCHES[COLLECT_JOB].begin()
    with store.turn(context) as (connection, now):
        found = collect.items(connection, context.config, now)
        written = store.write(connection, found, now, owns=collect.KINDS)
    WATCHES[COLLECT_JOB].ended(found, written, now)
    store.announce(written)
    _wake_at(COLLECT_JOB, COLLECT_SECONDS, written.expires_at, now)
    return len(found)


def _first_end(found: Collection[store.Item], now: datetime) -> datetime | None:
    """When the first coloured item of `found` ends that holds `now`."""
    held = (item for item in found if item.colour != store.GREY and store.holds(item.measured_at, item.stale_at, now))
    return min((item.stale_at for item in held if item.stale_at is not None), default=None)


def store_sources(context: Any) -> int:
    """One pass of `ops.sources`; how many sources it stored an item of."""
    WATCHES[SOURCES_JOB].begin()
    with store.turn(context) as (connection, _began):
        found = sources.items(connection, context.clock)
        now = context.clock()  # a result that was stored during the read is none of the future
        written = store.write(connection, found, now, owns=sources.KINDS)
    WATCHES[SOURCES_JOB].ended(found, written, now)
    store.announce(written)
    _wake_at(SOURCES_JOB, SOURCES_SECONDS, _first_end(found, now), now)
    return len(found)


def store_alerts(context: Any) -> int:
    """One pass of `ops.alerts`; how many items it stored."""
    WATCHES[ALERTS_JOB].begin()
    with store.turn(context) as (connection, _began):
        found = alerts.items(connection, context.clock)
        now = context.clock()  # an evaluation that was stored during the read is none of the future
        written = store.write(connection, found, now, owns=alerts.KINDS)
    WATCHES[ALERTS_JOB].ended(found, written, now)
    store.announce(written)
    _wake_at(ALERTS_JOB, ALERTS_SECONDS, _first_end(found, now), now)
    return len(found)


def check_log_access(context: Any) -> str:
    """One pass of `ops.log_access`; the state it found. One that took longer than a newer query of another process is
    neither stored nor audited (`store.Item.outside`)."""
    found = collect.log_access_item(context.config.loki, context.clock())
    with store.turn(context) as (connection, now):
        before = store.state_of(connection, found.key)
        written = store.write(connection, [found], now, owns={collect.LOG_ACCESS})
        if before != found.state and found.key not in written.kept:
            detail = {"state": found.state, "from_state": before}
            append_audit(
                connection, AuditRow(at=now, actor_kind="hub", action=LOG_ACCESS_JOB, result="ok", detail=detail)
            )
    store.announce(written)
    return found.state


JOBS = (
    Job(COLLECT_JOB, COLLECT_SECONDS, collect_items, wakeable=True, spacing_seconds=SPACING_SECONDS),
    Job(SOURCES_JOB, SOURCES_SECONDS, store_sources, wakeable=True, spacing_seconds=SPACING_SECONDS),
    Job(ALERTS_JOB, ALERTS_SECONDS, store_alerts, wakeable=True, spacing_seconds=SPACING_SECONDS),
    Job(LOG_ACCESS_JOB, collect.LOG_ACCESS_SECONDS, check_log_access),
)
