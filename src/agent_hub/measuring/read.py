"""The measuring runs of an organization as its members read them (ADR-2852), and the nights without one, the newest
first; the nights also the oldest first."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.measuring import store

PAGE = 10
"""The runs of one answer, and its nights."""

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
    "stands_since",
    "stands_at",
    "stands_why",
    "stands_failed",
    "stands_failed_at",
    "lacks",
    "lacks_repo",
    "lacks_alias",
)
_RUNS = (
    "SELECT m.id, r.full_name, r.alias, m.head, m.night, m.started_by, m.state, m.reason, m.stopped_by, m.number,"
    " m.created_at, m.ended_at, m.stands_since, m.stands_at, m.stands_why, m.stands_failed, m.stands_failed_at,"
    " m.lacks_why, b.full_name, b.alias, j.waiting, j.placed, j.done, j.unfinished, w.total, w.passed, w.failed"
    " FROM (SELECT * FROM hub.measuring_run WHERE org_id = %(org)s AND (%(before)s::uuid IS NULL OR (created_at, id) <"
    " (SELECT created_at, id FROM hub.measuring_run WHERE org_id = %(org)s AND id = %(before)s))"
    " ORDER BY created_at DESC, id DESC LIMIT %(limit)s) m JOIN hub.core_repo r ON r.id = m.repo_id"
    " LEFT JOIN hub.core_repo b ON b.id = m.lacks,"
    " LATERAL (SELECT count(*) FILTER (WHERE state = 'waiting') AS waiting,"
    " count(*) FILTER (WHERE state = 'placed') AS placed, count(*) FILTER (WHERE state = 'done') AS done,"
    " count(*) FILTER (WHERE state = 'unfinished') AS unfinished FROM hub.measuring_job WHERE run_id = m.id) j,"
    " LATERAL (SELECT count(*) AS total, count(*) FILTER (WHERE verdict = 'pass') AS passed,"
    " count(*) FILTER (WHERE verdict = 'fail') AS failed FROM hub.measuring_row WHERE run_id = m.id) w"
    " ORDER BY m.created_at DESC, m.id DESC"
)
"""One page of runs with the counts of their VMs and rows; `before` is the last run of the page before."""
_NIGHTS, _OLDEST_NIGHTS = (
    "SELECT n.id, r.full_name, r.alias, n.night, n.reason FROM (SELECT * FROM hub.measuring_night"
    f" WHERE org_id = %(org)s AND reason IS NOT NULL AND (%(before)s::uuid IS NULL OR (night, id) {behind}"
    " (SELECT night, id FROM hub.measuring_night WHERE org_id = %(org)s AND id = %(before)s))"
    f" ORDER BY night {way}, id {way} LIMIT %(limit)s) n JOIN hub.core_repo r ON r.id = n.repo_id"
    f" ORDER BY n.night {way}, n.id {way}"
    for behind, way in (("<", "DESC"), (">", "ASC"))
)
"""One page of the nights without a run (`agent_hub.measuring.nights`), the newest or the oldest first; `before` as for
the runs. The index `measuring_night_silent` gives both orders, the second one read backwards."""


def runs(connection: store.Connection, org_id: UUID, before: UUID | None) -> tuple[list[dict[str, Any]], str | None]:
    """One page of runs, and the `before` of the next one, None on the last."""
    rows = connection.execute(_RUNS, {"org": org_id, "before": before, "limit": PAGE + 1}).fetchall()
    found = [_described(row) for row in rows[:PAGE]]
    return found, found[-1]["id"] if len(rows) > PAGE else None


def nights(
    connection: store.Connection, org_id: UUID, before: UUID | None, *, oldest: bool = False
) -> tuple[list[dict[str, Any]], str | None]:
    """One page of the nights without a run, and the `nights_before` of the next one in the same order, None on the
    last."""
    statement = _OLDEST_NIGHTS if oldest else _NIGHTS
    rows = connection.execute(statement, {"org": org_id, "before": before, "limit": PAGE + 1}).fetchall()
    found = [
        {"id": str(ident), "repo": repo, "alias": alias, "night": night.isoformat(), "reason": reason}
        for ident, repo, alias, night, reason in rows[:PAGE]
    ]
    return found, found[-1]["id"] if len(rows) > PAGE else None


def _described(row: Any) -> dict[str, Any]:
    run = dict(zip(_COLUMNS, row, strict=False))
    counts = row[len(_COLUMNS) :]
    since, at, why = run.pop("stands_since"), run.pop("stands_at"), run.pop("stands_why")
    error, failing = run.pop("stands_failed"), run.pop("stands_failed_at")
    lacks, repo, alias = run.pop("lacks"), run.pop("lacks_repo"), run.pop("lacks_alias")
    # an ended run stands still no more, and the hub judges it no more; its row keeps both
    stands = since is not None and run["ended_at"] is None
    fails = error is not None and run["ended_at"] is None
    return {
        **run,
        "id": str(run["id"]),
        "night": None if run["night"] is None else run["night"].isoformat(),
        "started_by": None if run["started_by"] is None else str(run["started_by"]),
        "stopped_by": None if run["stopped_by"] is None else str(run["stopped_by"]),
        "created_at": format_time(run["created_at"]),
        "ended_at": None if run["ended_at"] is None else format_time(run["ended_at"]),
        "stands": {"since": format_time(since), "at": format_time(at), "reason": why} if stands else None,
        "stands_failed": {"since": format_time(failing), "reason": error} if fails else None,
        "lacks": None if lacks is None else {"repo": repo, "alias": alias, "reason": lacks},
        "vms": dict(zip(("waiting", "placed", "done", "unfinished"), counts[:4], strict=True)),
        "rows": dict(zip(("total", "passed", "failed"), counts[4:], strict=True)),
    }
