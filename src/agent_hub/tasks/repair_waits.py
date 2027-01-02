"""Since when a task waits for its place to repair a row (ADR-5456, KONZEPT E-106): the beginning of the newest unbroken
stretch in which at least one row that the task may repair waited.

What is stored decides, never that two looks both found a wait:

- an assignment waits for a day from a capture, and otherwise from its hour on while its row is ignored and did not pass
  (`agent_hub.tasks.repair_due`);
- the row says when that ended: `ignored_until`, `gone_at`, and the versions of the row in `hub.row_history`, each with
  the time another one took its place;
- the record of the task says since when the task waits, or since when it did not (`hub.task_attention.since`): a right
  or a coordination that was lost ended the wait there.

An assignment counts as it may start the task now: nothing stores when that changed. No version tells when a row was
first stored either: one whose run is newer than the recorded wait came after that run, any other one counts as stored
before that wait.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.derive import REPAIR_PLACE
from agent_hub.tasks.repair_due import CAPTURED, UNSTARTED, refusals

Connection = psycopg.Connection[Any]
NEAR = timedelta(minutes=1)
"""A version is stored a moment after the time its list names, so a wait that begins this close to the recorded
beginning is that wait."""
_EVER, _OPEN = datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)
_TIMES = ("at", "ignored_until", "gone_at")
RECORDS = "SELECT task_id, category, reason, since FROM hub.task_attention WHERE task_id = ANY(%b::uuid[])"
_ASSIGNED = (
    "SELECT r.operation_id, r.repo_id::text, r.list, r.entry, r.assigned_at, k.request_operation_id = r.operation_id,"
    " f.written_at, l.at, l.result, l.ignored_until, l.gone_at FROM hub.entry_repair r"
    " JOIN hub.core_repo c ON c.id = r.repo_id AND c.unlisted_at IS NULL AND c.coordinated"
    " JOIN hub.task k ON k.id = r.task_id"
    " LEFT JOIN hub.core_list f ON f.repo_id = r.repo_id AND f.branch = 'develop' AND f.list = r.list"
    " LEFT JOIN hub.core_list_row l ON l.repo_id = r.repo_id AND l.branch = 'develop' AND l.list = r.list"
    " AND l.entry = r.entry WHERE r.task_id = %s"
)
"""Every assignment of the task, also one that no longer waits, with its row as it is now."""
_VERSIONS = (
    "SELECT h.row_key ->> 'repo_id', h.row_key ->> 'list', h.row_key ->> 'entry', h.changed_at, h.old_values"
    " FROM hub.row_history h WHERE h.table_name = 'core_list_row' AND h.changed_at > %s AND h.changed_at <= %s"
    " AND h.row_key ->> 'branch' = 'develop' AND h.row_key ->> 'entry' = ANY(%s) ORDER BY h.changed_at DESC"
)
"""What the rows were before each change since the recorded beginning, the newest first (`row_history_table`)."""


@dataclass(frozen=True)
class Span:
    """A time in which one assignment waited: from `since` at the earliest to `until`; `dated` is the beginning to name,
    later than `since` only where the time the row was stored is not known exactly."""

    since: datetime
    until: datetime
    dated: datetime


def began(
    connection: Connection,
    task_id: UUID,
    record: tuple[str, str, datetime] | None,
    first: datetime,
    now: datetime,
) -> datetime:
    """The beginning of the wait of a task that waits now. `first`: the earliest beginning its stored lists tell of an
    assignment that is due and lets the hub start it (`repair_due.waits_sql`); `record`: category, reason and `since` of
    the task's record. The versions are read only for a recorded wait that no due assignment covers by itself."""
    if record is None:
        return first
    category, reason, recorded = record
    if (category, reason) != REPAIR_PLACE:
        return max(first, recorded)
    if first <= recorded:
        return recorded
    begins = _newest(_spans(connection, task_id, recorded, now), now) or first
    return recorded if begins <= recorded + NEAR else begins


def _newest(spans: Sequence[Span], now: datetime) -> datetime | None:
    """The beginning of the unbroken stretch of `spans` that goes on `now`."""
    reached = min((span.since for span in spans if span.until > now), default=None)
    if reached is None:
        return None
    while earlier := [span.since for span in spans if span.since < reached <= span.until]:
        reached = min(earlier)
    return min(span.dated for span in spans if span.since >= reached)


def _spans(connection: Connection, task_id: UUID, recorded: datetime, now: datetime) -> list[Span]:
    """When each assignment that lets the hub start the task waited since `recorded`."""
    rows = connection.execute(_ASSIGNED, (task_id,)).fetchall()
    refused = refusals(connection, task_id, [row[0] for row in rows])
    rows = [row for row in rows if row[0] not in refused]
    versions: dict[tuple[str, str, str], list[tuple[datetime, dict[str, Any]]]] = {}
    entries = sorted({row[3] for row in rows})
    for repo, name, entry, changed_at, old in connection.execute(_VERSIONS, (recorded, now, entries)).fetchall():
        versions.setdefault((repo, name, entry), []).append((changed_at, old))
    found: list[Span] = []
    for _operation, repo, name, entry, assigned, captured, written, at, result, ignored_until, gone_at in rows:
        if captured:
            found.append(Span(assigned, assigned + CAPTURED, assigned))
        values = {"at": at, "result": result, "ignored_until": ignored_until, "gone_at": gone_at}
        changes = versions.get((repo, name, entry), [])
        found += _ignored(values, changes, assigned + UNSTARTED, recorded, written)
    return found


def _ignored(
    values: dict[str, Any],
    changes: Sequence[tuple[datetime, dict[str, Any]]],
    hour: datetime,
    recorded: datetime,
    written: datetime | None,
) -> list[Span]:
    """When a row with the current `values` was ignored and had not passed, after the `hour` of its assignment: one span
    per version, from the newest back through `changes`."""
    found: list[Span] = []
    ends = _OPEN
    for changed_at, old in changes:
        found += _version(values, hour, changed_at, changed_at, ends)
        ends = changed_at
        values = values | {key: _time(old[key]) if key in _TIMES else old[key] for key in values if key in old}
    stored = latest = _EVER
    if values["at"] is not None and values["at"] > recorded:
        stored = latest = values["at"]
        if not changes and written is not None:
            latest = max(stored, written)
    return found + _version(values, hour, stored, latest, ends)


def _version(
    values: Mapping[str, Any], hour: datetime, stored: datetime, latest: datetime, ends: datetime
) -> list[Span]:
    """The span of one version of a row, stored between `stored` and `latest` and replaced at `ends`; none for one that
    asked for no repair."""
    if values["ignored_until"] is None or values["result"] == "pass":
        return []
    since, until = max(stored, hour), min(ends, values["ignored_until"], values["gone_at"] or _OPEN)
    return [Span(since, until, max(latest, hour))] if since < until else []


def _time(value: str | None) -> datetime | None:
    """A time as `hub.row_history` keeps it."""
    return None if value is None else datetime.fromisoformat(value)
