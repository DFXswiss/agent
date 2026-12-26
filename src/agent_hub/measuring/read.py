"""The measuring runs of an organization as its members read them (ADR-2852), the newest first."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.measuring import store

PAGE = 10
"""The runs of one answer."""

_COLUMNS = (
    "id",
    "repo",
    "alias",
    "head",
    "night",
    "started_by",
    "state",
    "reason",
    "stopped_by",
    "number",
    "created_at",
    "ended_at",
)
_RUNS = (
    "SELECT m.id, r.full_name, r.alias, m.head, m.night, m.started_by, m.state, m.reason, m.stopped_by, m.number,"
    " m.created_at, m.ended_at, j.waiting, j.placed, j.done, j.unfinished, w.total, w.passed, w.failed"
    " FROM (SELECT * FROM hub.measuring_run WHERE org_id = %(org)s AND (%(before)s::uuid IS NULL OR (created_at, id) <"
    " (SELECT created_at, id FROM hub.measuring_run WHERE org_id = %(org)s AND id = %(before)s))"
    " ORDER BY created_at DESC, id DESC LIMIT %(limit)s) m JOIN hub.core_repo r ON r.id = m.repo_id,"
    " LATERAL (SELECT count(*) FILTER (WHERE state = 'waiting') AS waiting,"
    " count(*) FILTER (WHERE state = 'placed') AS placed, count(*) FILTER (WHERE state = 'done') AS done,"
    " count(*) FILTER (WHERE state = 'unfinished') AS unfinished FROM hub.measuring_job WHERE run_id = m.id) j,"
    " LATERAL (SELECT count(*) AS total, count(*) FILTER (WHERE verdict = 'pass') AS passed,"
    " count(*) FILTER (WHERE verdict = 'fail') AS failed FROM hub.measuring_row WHERE run_id = m.id) w"
    " ORDER BY m.created_at DESC, m.id DESC"
)
"""One page of runs with the counts of their VMs and rows; `before` is the last run of the page before."""


def runs(connection: store.Connection, org_id: UUID, before: UUID | None) -> tuple[list[dict[str, Any]], str | None]:
    """One page of runs, and the `before` of the next one, None on the last."""
    rows = connection.execute(_RUNS, {"org": org_id, "before": before, "limit": PAGE + 1}).fetchall()
    found = [_described(row) for row in rows[:PAGE]]
    return found, found[-1]["id"] if len(rows) > PAGE else None


def _described(row: Any) -> dict[str, Any]:
    run = dict(zip(_COLUMNS, row, strict=False))
    counts = row[len(_COLUMNS) :]
    return {
        **run,
        "id": str(run["id"]),
        "night": None if run["night"] is None else run["night"].isoformat(),
        "started_by": None if run["started_by"] is None else str(run["started_by"]),
        "stopped_by": None if run["stopped_by"] is None else str(run["stopped_by"]),
        "created_at": format_time(run["created_at"]),
        "ended_at": None if run["ended_at"] is None else format_time(run["ended_at"]),
        "vms": dict(zip(("waiting", "placed", "done", "unfinished"), counts[:4], strict=True)),
        "rows": dict(zip(("total", "passed", "failed"), counts[4:], strict=True)),
    }
