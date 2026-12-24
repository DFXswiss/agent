"""What the hub keeps of the holds by urgency (ADR-1148 sections 6 to 8): `hub.urgency_hold`, migration
`20261214121724_urgency_hold`.

- `open_hold` reads the open hold of a session, `held_sessions` which of several sessions have one (the attention
  derivation), `Holds` the open holds of the sessions of one pass of decisions in one statement; `record` writes what
  a verdict of `agent_hub.urgency.rule.judge` changes - a new row with the audit `session.urgency_held` and the log
  line `urgency.held`, or the end of the open row with the audit `session.urgency_released` and the log line
  `urgency.released` (actor `hub`, with the task and the session; logger `agent_hub.scheduler`, beside
  `access.chosen`). The caller holds the task's row lock and writes in the transaction that records the order
  (`agent_hub.models.access.decide`, section 6 point 4).
- `end_ended` ends the open holds of sessions that ended (cause `ended`; the job `urgency.sweep`), one task per short
  transaction (`holds_by_task`, `end_task`); the same job ends those of live sessions while the switch is off (cause
  `switch_off`, `agent_hub.urgency.jobs.switched_off`).
- `open_counts` (the open holds of live sessions) and `totals` (every hold so far), per urgency, for the hub's
  textfile (`agent_hub_urgency_holds`, `agent_hub_urgency_holds_total`, section 8 point 3).
- `task_hold` is the open hold of a task for `GET /v1/tasks/{task}` (section 7 point 2), `summary_holds` the line of
  "My subscriptions" (section 7 point 3): per organization of the caller the figure of each variant and how many tasks
  are held now. Both read the kept figure (`hub.urgency_figure`, migration `20261215092422_urgency_figure`), none
  older than `rule.STALE`, and compute nothing (ADR-1191 section 4); so does the rule's decision (`rule.Kept`). Only
  the job `urgency.sweep` writes it, every 60 seconds while the switch is on, in a transaction of its own without the
  lock of the audit chain: `live_figures` computes both variants of every organization with a live main session on
  its subscriptions or an open hold (`rule.Figures`, `rule.org_figures`), `keep_figures` stores them in one upsert. A
  decision never writes it (`record`).

The audit holds no fractions (`agent_hub.audit.chain`): a figure is written there as text with two decimals, cut off
(`percent_text`), so a figure below its threshold never reads as the threshold. The rows are never deleted (E-66).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import member_orgs
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task
from agent_hub.subscriptions.shared import admin_orgs_of
from agent_hub.subscriptions.summary import OrgFigure
from agent_hub.urgency import rule

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler")
"""The logger of the placement log (`agent_hub.models.access.LOG`): `urgency.held` and `urgency.released` stand next to
`access.chosen`."""
HELD = "session.urgency_held"
RELEASED = "session.urgency_released"
HELD_URGENCIES = tuple(rule.THRESHOLDS)
"""The urgencies a hold can have (`urgent` is never held)."""
ENDED_STATES = ("stopped", "failed")
"""The states of a session that ended (`contracts/enums/session-states.json`, `terminal`)."""
COLUMNS = "id, session_id, task_id, org_id, urgency, threshold, variant, free_percent, measured_at, held_at"


@dataclass(frozen=True)
class OpenHold:
    """An open hold of a session (`hub.urgency_hold` without `released_at`)."""

    id: UUID
    session_id: UUID
    task_id: UUID
    org_id: UUID
    urgency: str
    threshold: float
    variant: str
    free_percent: float
    measured_at: datetime
    held_at: datetime


def _hold(row: Sequence[Any]) -> OpenHold:
    return OpenHold(*row)


def open_hold(connection: Connection, session: UUID | str) -> OpenHold | None:
    """The open hold of the session, None without one."""
    row = connection.execute(
        f"SELECT {COLUMNS} FROM hub.urgency_hold WHERE session_id = %s AND released_at IS NULL", (session,)
    ).fetchone()
    return None if row is None else _hold(row)


def held_sessions(connection: Connection, sessions: Sequence[UUID]) -> set[UUID]:
    """The sessions of `sessions` with an open hold: one statement for all of them on the partial unique index of the
    open hold (the attention derivation, `agent_hub.attention.store`)."""
    return held_sessions_sent(connection, sessions)()


def held_sessions_sent(connection: Connection, sessions: Sequence[UUID]) -> Callable[[], set[UUID]]:
    """`held_sessions` with its statement sent now and its answer read by the returned function: in a pipeline the
    caller sends further statements before it waits for this one (`agent_hub.attention.store.read_inputs_all`)."""
    sent = connection.execute(
        "SELECT session_id FROM hub.urgency_hold WHERE session_id = ANY(%s) AND released_at IS NULL", (list(sessions),)
    )
    return lambda: {UUID(str(row[0])) for row in sent.fetchall()}


def open_holds(connection: Connection, sessions: Sequence[UUID]) -> dict[UUID, OpenHold]:
    """The open holds of `sessions` by session: one statement for all of them on the partial unique index of the open
    hold (`Holds`)."""
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.urgency_hold WHERE session_id = ANY(%s) AND released_at IS NULL", (list(sessions),)
    ).fetchall()
    return {UUID(str(row[1])): _hold(row) for row in rows}


class Holds:
    """The open holds of the sessions of one pass of decisions (`agent_hub.models.access.Pass`, ADR-1148 section 4
    point 1): the sessions a pass will decide for are named first (`expect`, no statement), and the first ask reads
    the open holds of all of them in one statement (`open_holds`), however many sessions the pass decides for; a
    session the pass did not name is read with the next ask. Naming a session again drops what was read of it, so a
    decision made under the task's row lock reads its hold again after the lock (`access.decide_again`). Nothing is
    read while no decision asks - the switch off (section 9 point 2). A `rule.Held` (`judge`'s `held`)."""

    def __init__(self) -> None:
        self._found: dict[UUID, OpenHold | None] = {}
        self._pending: list[UUID] = []

    def expect(self, sessions: Sequence[UUID | str]) -> None:
        """Name the sessions the pass will decide for; what was read of them before is read again at the next ask."""
        named = [UUID(str(session)) for session in sessions]
        for session in named:
            self._found.pop(session, None)
        self._pending = [*self._pending, *named]

    def __call__(self, connection: Connection, session: UUID | str) -> OpenHold | None:
        key = UUID(str(session))
        if key not in self._found:
            wanted = sorted({key, *(named for named in self._pending if named not in self._found)})
            found = open_holds(connection, wanted)
            self._found.update({named: found.get(named) for named in wanted})
            self._pending = []
        return self._found[key]


def percent_text(value: float) -> str:
    """A figure in percent as the audit holds it: two decimals, cut off (module docstring)."""
    return f"{math.floor(value * 100) / 100:.2f}"


def _held_seconds(opened: OpenHold, now: datetime) -> int:
    return max(0, int((now - opened.held_at).total_seconds()))


def _end(
    connection: Connection, task: TaskRow, opened: OpenHold, *, cause: str, free: float | None, now: datetime
) -> bool:
    """End the open hold with `cause` and the figure `free` at its end, audited and logged; whether it ended here. A
    hold another transaction ended meanwhile (the periodic review released it between the sweep's read and its lock of
    the task) changes no row and is neither audited nor logged a second time. The end is never before the start
    (`released_at >= held_at` of the table): a caller may carry a time read before it took the task's lock (a request
    that waited for the row while the periodic review began the hold later, a report decided with the time it was
    received, a clock stepped back), so the row takes the later of `now` and its `held_at`, as `_held_seconds` counts
    such a hold 0 seconds."""
    ended = connection.execute(
        "UPDATE hub.urgency_hold SET released_at = GREATEST(%s, held_at), release_cause = %s, release_percent = %s"
        " WHERE id = %s AND released_at IS NULL RETURNING id",
        (now, cause, free, opened.id),
    ).fetchone()
    if ended is None:
        return False
    held = _held_seconds(opened, now)
    detail = {"cause": cause, "free_percent": None if free is None else percent_text(free), "held_seconds": held}
    target = ("session", opened.session_id)
    audit(connection, HUB, RELEASED, task, now, detail=detail, session_id=opened.session_id, target=target)
    LOG.info(
        "urgency.released session=%s task=%s cause=%s free=%s held_s=%d",
        opened.session_id,
        task.id,
        cause,
        "-" if free is None else percent_text(free),
        held,
    )
    return True


def record(connection: Connection, task: TaskRow, subject: rule.Subject, verdict: rule.Verdict) -> None:
    """Write what `verdict` changes for the session of `subject` (module docstring); nothing when it changes nothing
    (`Verdict.differs`). It writes only rows of this session - its hold, under the task's row lock the caller holds,
    and the audit - and never a row shared across tasks: the stored figure of the organization (`hub.urgency_figure`)
    is written by the job alone (`keep_figures`), so a decision takes no shared row's lock on either side of the lock
    of the audit chain (ADR-1148 section 6 point 5)."""
    if not verdict.differs:
        return
    if verdict.opened is not None:
        assert verdict.cause is not None  # an open hold that ends names its cause
        _end(connection, task, verdict.opened, cause=verdict.cause, free=verdict.free_percent, now=subject.now)
        return
    # a hold begins: only a figure below a threshold holds (`rule.judge`)
    assert verdict.threshold is not None
    assert verdict.free_percent is not None
    assert verdict.measured_at is not None
    connection.execute(
        f"INSERT INTO hub.urgency_hold ({COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            uuid7(int(subject.now.timestamp() * 1000)),
            subject.session,
            subject.task,
            subject.org,
            verdict.urgency,
            verdict.threshold,
            verdict.variant,
            verdict.free_percent,
            verdict.measured_at,
            subject.now,
        ),
    )
    detail = {
        "urgency": verdict.urgency,
        "threshold": round(verdict.threshold),
        "variant": verdict.variant,
        "free_percent": percent_text(verdict.free_percent),
    }
    target = ("session", subject.session)
    audit(connection, HUB, HELD, task, subject.now, detail=detail, session_id=subject.session, target=target)
    LOG.info(
        "urgency.held session=%s task=%s urgency=%s threshold=%s variant=%s free=%s",
        subject.session,
        task.id,
        verdict.urgency,
        format(verdict.threshold, "g"),
        verdict.variant,
        percent_text(verdict.free_percent),
    )


ENDED = (
    f"SELECT {', '.join(f'h.{name.strip()}' for name in COLUMNS.split(','))} FROM hub.urgency_hold h"
    " JOIN hub.session s ON s.id = h.session_id WHERE h.released_at IS NULL AND s.state = ANY(%s)"
    " ORDER BY h.task_id, h.id"
)


LIVE_HELD = (
    f"SELECT {', '.join(f'h.{name.strip()}' for name in COLUMNS.split(','))} FROM hub.urgency_hold h"
    " JOIN hub.session s ON s.id = h.session_id WHERE h.released_at IS NULL AND s.state <> ALL(%s)"
    " ORDER BY h.task_id, h.id"
)
"""The open holds of live sessions (the partial index of the open holds), in the order of their tasks and IDs."""


def holds_by_task(connection: Connection, *, live: bool) -> list[list[OpenHold]]:
    """The open holds of the sessions that ended (`ENDED`), or with `live` of the live ones (`LIVE_HELD`), grouped by
    task in the order of the tasks' and the holds' IDs; read in a short transaction of its own that locks nothing."""
    with connection.transaction():
        rows = connection.execute(LIVE_HELD if live else ENDED, (list(ENDED_STATES),)).fetchall()
    return [list(found) for _task, found in groupby((_hold(row) for row in rows), key=lambda opened: opened.task_id)]


def end_task(connection: Connection, found: Sequence[OpenHold], *, cause: str, now: datetime) -> list[OpenHold]:
    """End the open holds `found` of one task with `cause` and no figure; the ones ended here. The task row is locked
    once, before the first audit row takes the lock of the audit chain; a hold another transaction ended in between
    (`_end`) is left out. The caller holds the transaction: one per task (`end_ended`, `agent_hub.urgency.jobs`)."""
    task = lock_task(connection, found[0].task_id)
    assert task is not None  # the hub never deletes a task
    return [opened for opened in found if _end(connection, task, opened, cause=cause, free=None, now=now)]


def end_ended(connection: Connection, now: datetime) -> int:
    """End the open holds of the sessions that ended (cause `ended`, no figure); how many ended here. The holds are
    read without a lock (`holds_by_task`), then each task's holds end in a short transaction of their own
    (`end_task`), so the job holds a task row and the lock of the audit chain only for the holds of one task at a time
    (ADR-1191 section 3); a task that fails is logged and stops no other. A hold the periodic review released in
    between (`_end`) is not counted."""
    ended = 0
    for found in holds_by_task(connection, live=False):
        try:
            with connection.transaction():
                ended += len(end_task(connection, found, cause=rule.ENDED, now=now))
        except Exception as error:
            LOG.warning(
                "urgency.end_failed task=%s cause=%s error=%s", found[0].task_id, rule.ENDED, type(error).__name__
            )
    return ended


LIVE_OPEN = (
    "SELECT h.urgency, count(*) FROM hub.urgency_hold h JOIN hub.session s ON s.id = h.session_id"
    " WHERE h.released_at IS NULL AND s.state <> ALL(%s) GROUP BY h.urgency"
)


def _per_urgency(rows: Sequence[Sequence[Any]]) -> dict[str, int]:
    counted = dict.fromkeys(HELD_URGENCIES, 0)
    counted.update({str(urgency): int(count) for urgency, count in rows})
    return counted


def open_counts(connection: Connection) -> dict[str, int]:
    """The open holds of live sessions per urgency (every urgency a hold can have, 0 without one)."""
    return _per_urgency(connection.execute(LIVE_OPEN, (list(ENDED_STATES),)).fetchall())


def totals(connection: Connection) -> dict[str, int]:
    """Every hold so far per urgency (every urgency a hold can have, 0 without one)."""
    rows = connection.execute("SELECT urgency, count(*) FROM hub.urgency_hold GROUP BY urgency").fetchall()
    return _per_urgency(rows)


def _pair(found: OrgFigure | None) -> tuple[float, datetime] | None:
    return None if found is None else (found.free_percent, found.measured_at)


LIVE_ORGS = (
    "SELECT s.org_id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.state <> ALL(%(ended)s) AND s.depth = 0 AND a.source = ANY(%(pooled)s)"
    " UNION SELECT h.org_id FROM hub.urgency_hold h JOIN hub.session y ON y.id = h.session_id"
    " WHERE h.released_at IS NULL AND y.state <> ALL(%(ended)s) ORDER BY 1"
)
"""The organizations with a live main session whose current order is on the organization's subscriptions (`shared`,
`file`) - the sessions the rule may hold (ADR-1148 section 2) - and those with an open hold of a live session: bounded
by the sessions the devices run, as the due query of the periodic review (`agent_hub.models.occasions._DUE`)."""


Computed = list[tuple[UUID, OrgFigure | None, OrgFigure | None]]
"""Per organization its figures `(org, general, fable)` as a pass computed them."""


def live_figures(
    connection: Connection, now: datetime, platform: PlatformState | None, *, admin: bool = False
) -> Computed:
    """The figures of both variants of every organization with a live main session on its subscriptions (`LIVE_ORGS`),
    with the one computation of `agent_hub.subscriptions.summary` (`rule.Figures`: `rule.org_figures`, the rows read
    once per organization), in the order of the organizations' IDs. It reads only and locks nothing: the job computes
    in a transaction of its own and stores the result afterwards (`keep_figures`), so no request waits for a lock of
    the job while it computes (ADR-1191 section 3)."""
    figures = rule.Figures(admin=admin)
    params = {"ended": list(ENDED_STATES), "pooled": sorted(rule.POOLED)}
    orgs = [UUID(str(row[0])) for row in connection.execute(LIVE_ORGS, params)]
    # an admin's private organization among them is judged by the figures of the organizations it is served for
    # (ADR-1907, `agent_hub.models.access.figure_org`): theirs are kept too, while the switch is on
    served = admin_orgs_of(connection, [str(org) for org in orgs], on=admin)
    if served:
        orgs = sorted({*orgs, *(UUID(org) for org in served)}, key=str)
    return [(org, *figures.both(connection, org, now, platform)) for org in orgs]


KEEP_FIGURES = (
    "INSERT INTO hub.urgency_figure (org_id, variant, free_percent, measured_at, computed_at)"
    " SELECT k.org_id, k.variant, k.free_percent, k.measured_at, %s FROM unnest(%s::uuid[], %s::text[], %s::real[],"
    " %s::timestamptz[]) AS k(org_id, variant, free_percent, measured_at)"
    " ON CONFLICT (org_id, variant) DO UPDATE SET free_percent = EXCLUDED.free_percent,"
    " measured_at = EXCLUDED.measured_at, computed_at = EXCLUDED.computed_at"
    " WHERE hub.urgency_figure.computed_at <= EXCLUDED.computed_at"
)
"""Store figures of several organizations in one statement (`hub.urgency_figure`, migration
`20261215092422_urgency_figure`), rows in the order given; a computation older than the stored one changes nothing."""


def keep_figures(connection: Connection, computed: Computed, now: datetime) -> int:
    """Store what `live_figures` computed at `now` - both variants of each organization, in the order of the IDs and
    `general` before `fable` (the order of `record`) - in one short statement; how many organizations."""
    rows = [
        (org, variant, *(_pair(found) or (None, None)))
        for org, general, fable in computed
        for variant, found in ((rule.GENERAL, general), (rule.FABLE, fable))
    ]
    if rows:
        orgs, variants, frees, measured = (list(column) for column in zip(*rows, strict=True))
        connection.execute(KEEP_FIGURES, (now, orgs, variants, frees, measured))
    return len(computed)


TASK_OPEN = (
    f"SELECT {', '.join(f'h.{name.strip()}' for name in COLUMNS.split(','))}, t.urgency, f.free_percent,"
    " f.measured_at FROM hub.urgency_hold h JOIN hub.session s ON s.id = h.session_id"
    " JOIN hub.task t ON t.id = h.task_id"
    " LEFT JOIN hub.urgency_figure f ON f.org_id = h.org_id AND f.variant = h.variant AND f.computed_at > %(fresh)s"
    " WHERE h.task_id = %(task)s AND h.released_at IS NULL AND s.state <> ALL(%(ended)s)"
    " ORDER BY h.held_at DESC, h.id DESC LIMIT 1"
)
"""The newest open hold of a live session of a task (the index `urgency_hold_task`) with the kept figure of its
organization in the hold's variant (the primary key of `hub.urgency_figure`), computed within `rule.STALE`."""


def task_hold(connection: Connection, task: UUID | str, now: datetime) -> dict[str, Any] | None:
    """The open hold of a live session of the task (`urgency_hold` of `GET /v1/tasks/{task}`, section 7 point 2):
    `{session_id, urgency, threshold, variant, held_since, figure}`, `figure` the kept figure of the organization in
    the hold's variant (`{free_percent, measured_at}`, as the job `urgency.sweep` stored it with its last pass, at most
    about a minute old; null when the organization has none, before the job's first pass for it, and when the kept one
    is older than `rule.STALE` - the figure the rule then has neither); None without an open hold. One statement;
    nothing is computed at the request (ADR-1191 section 4).

    `urgency` and `threshold` are those of the task's current urgency, the threshold that decides the release
    (`rule.judge`, section 3 points 2 and 4); the urgency and the threshold the session was held at stay in the row and
    the audit. A task whose urgency is `urgent` now is held by nothing (the next decision ends the row, cause `urgency`
    or `switch_off`), so it names no hold."""
    params = {"task": task, "ended": list(ENDED_STATES), "fresh": now - rule.STALE}
    row = connection.execute(TASK_OPEN, params).fetchone()
    if row is None:
        return None
    opened, urgency, free, measured = _hold(row[:-3]), str(row[-3]), row[-2], row[-1]
    threshold = rule.THRESHOLDS.get(urgency)
    if threshold is None:
        return None
    return {
        "session_id": str(opened.session_id),
        "urgency": urgency,
        "threshold": threshold,
        "variant": opened.variant,
        "held_since": format_time(opened.held_at),
        "figure": None if free is None else {"free_percent": float(free), "measured_at": format_time(measured)},
    }


ORGS_OPEN = "SELECT DISTINCT org_id FROM hub.urgency_hold WHERE org_id = ANY(%s) AND released_at IS NULL"
"""Which of the given organizations have an open hold at all (the partial index `urgency_hold_org`)."""
ORGS_HELD = (
    "WITH held AS (SELECT h.org_id, count(DISTINCT h.task_id) AS n FROM hub.urgency_hold h"
    " JOIN hub.session s ON s.id = h.session_id"
    " WHERE h.org_id = ANY(%(orgs)s) AND h.released_at IS NULL AND s.state <> ALL(%(ended)s)"
    " AND s.wg_id = ANY(%(wgs)s) GROUP BY h.org_id)"
    " SELECT held.org_id, held.n, g.free_percent, f.free_percent FROM held"
    " LEFT JOIN hub.urgency_figure g ON g.org_id = held.org_id AND g.variant = 'general' AND g.computed_at > %(fresh)s"
    " LEFT JOIN hub.urgency_figure f ON f.org_id = held.org_id AND f.variant = 'fable' AND f.computed_at > %(fresh)s"
)
"""Per organization of the given ones the held tasks in the given workgroups (live sessions with an open hold; the
workgroup of the session, its task's) and its kept figure of each variant computed within `rule.STALE`: one statement
for all of them, over the partial index of the open holds per organization and the session's primary key."""


def summary_holds(connection: Connection, user: UUID | str, now: datetime) -> dict[str, Any]:
    """The holds of "My subscriptions" (`urgency_holds` of `GET /v1/me/subscriptions/summary`, section 7 point 3):
    the thresholds and, per organization the user is an active member of (by ID) that holds at least one task now in
    the workgroups the user reads, how many of those tasks are held (`held`) and its kept figure of each variant
    (`general`, `fable`: percent, as the job `urgency.sweep` stored it with its last pass, at most about a minute old;
    null without one, before the job's first pass for the organization, and when older than `rule.STALE`); the most
    held first, then by ID. The workgroups are those of every task count of the start page
    (`agent_hub.attention.read.readable_workgroups`, the rule of `wg:read`; an organization admin reads only the
    workgroups granted to them), so the count matches the list it links to and names nothing of a workgroup the user
    cannot read. An organization without such a held task is left out, so the line stays short (calm pages). The
    workgroups are read only for the organizations with an open hold (`ORGS_OPEN`), the counts and the figures of all
    of them in one statement (`ORGS_HELD`); nothing is computed at the request (ADR-1191 section 4)."""
    from agent_hub.attention.read import readable_workgroups  # noqa: PLC0415 - the attention area reads the holds

    members = [org.id for org in member_orgs(connection, user)]
    holding = [row[0] for row in connection.execute(ORGS_OPEN, (members,)).fetchall()] if members else []
    readable = [wg for org in holding for wg in readable_workgroups(connection, org, UUID(str(user)))]
    found = (
        connection.execute(
            ORGS_HELD,
            {"wgs": readable, "orgs": holding, "ended": list(ENDED_STATES), "fresh": now - rule.STALE},
        ).fetchall()
        if readable
        else []
    )
    orgs = [
        {
            "org_id": str(org_id),
            "held": int(held),
            "general": None if general is None else float(general),
            "fable": None if fable is None else float(fable),
        }
        for org_id, held, general, fable in sorted(found, key=lambda row: (-int(row[1]), str(row[0])))
    ]
    return {"thresholds": dict(rule.THRESHOLDS), "orgs": orgs}
