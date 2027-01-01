"""The runs of the platform's own CI of one task, newest first or, with `sort=oldest`, oldest first
(`GET /v1/tasks/{task}/ci-runs`, contracts/changes/LISTS-CI-RUNS.md and LISTS-VIEWS-TIMES.md).

A run is one head as the CI controller follows it (ADR-691); its `ci.check` events carry its ID as their `ref`, and the
hub binds a run to one task and to one device, one it orders itself to those that carry its checks
(`agent_hub.events.store.ci_run_binding`). The hub reads no body: it knows
neither the pull request nor the names or states of the checks of a run. So the answer names what it does know:

- `runs`: at most `limit` runs, newest first by their ID (a UUIDv7, so the order of their begin), behind `before`, the
  ID of the last run of the page before (`next_before`; oldest first a cursor of that order alone,
  `agent_hub.events.views.View.id_cursor`). A run that gets a new event keeps its place.
- `total`: every run of the task, also one a later run of the same head replaced, which only a client can tell. It is
  exact up to `RUNS_COUNTED`; one more means more than that. The pages go on behind it.
- Of each run the device of its newest event, the times of its first and its last event, its newest `events` events
  exactly as stored, newest first, and `events_total`: the number of its events (exact up to `EVENTS_COUNTED`, one more
  means more). An event is one state of one check, so `events_total` is no number of checks. A client that holds all
  events of a run (`events_next_before` null) knows its checks; the older ones it reads with
  `GET /v1/scopes/{scope_id}/events?ref=<run>&before=<events_next_before>`.
- The events of one page have at most `PAGE_BYTES` stored bytes beyond the first; the events behind that are left out
  and `events_next_before` says so for each run they belong to.
- `waiting` and `waiting_next_before`, a list of its own beside the runs: the checks of the hub's own queue that wait
  for a device, with the reason of each device (`agent_hub.cicontrol.waits`), of one run alone or behind the page
  before as asked. No event tells of them before a device has them, so a run whose checks all wait
  stands only here.

Every read goes through the partial index `event_ci_run (task_id, scope_id, ref, scope_seq)` of the kind `ci.check`:
one probe per run, whatever the number of events of the task or of the platform.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.cicontrol import waits
from agent_hub.crypto.encoding import format_time
from agent_hub.events.read import stored_json

Connection = psycopg.Connection[Any]
PAGE_DEFAULT = 10
PAGE_MAX = 20
EVENTS_DEFAULT = 10
EVENTS_MAX = 20
RUNS_COUNTED = 1000
EVENTS_COUNTED = 200
PAGE_BYTES = 1024 * 1024

_OF_TASK = "e.task_id = %(task)s AND e.scope_id = %(scope)s AND e.kind = 'ci.check'"
_WALK = (
    "WITH RECURSIVE run AS ("
    f"(SELECT e.ref FROM hub.event e WHERE {_OF_TASK} AND e.ref {{side}} %(before)s ORDER BY e.ref {{way}} LIMIT 1)"
    f" UNION ALL SELECT n.ref FROM run CROSS JOIN LATERAL (SELECT e.ref FROM hub.event e WHERE {_OF_TASK}"
    " AND e.ref {side} run.ref ORDER BY e.ref {way} LIMIT 1) n) SELECT ref FROM run LIMIT %(count)s"
)
_RUNS = _WALK.format(side="<", way="DESC")
"""The next `count` runs below `before`, one probe of `event_ci_run` each."""
_OLDEST_RUNS = _WALK.format(side=">", way="ASC")
"""The next `count` runs above `before`, the same probes the other way round."""
_FIRST = "g"
"""A text above every UUID in lower case: the `before` of the first page."""
_FIRST_OLDEST = ""
"""A text below every UUID: the `before` of the first page the oldest first."""
_EDGES = (
    "SELECT r.ref, f.received_at, l.received_at, l.author_id, l.scope_seq,"
    f" (SELECT count(*) FROM (SELECT 1 FROM hub.event e WHERE {_OF_TASK} AND e.ref = r.ref LIMIT %(counted)s) c)"
    " FROM unnest(%(runs)s::text[]) AS r(ref)"
    f" CROSS JOIN LATERAL (SELECT e.received_at FROM hub.event e WHERE {_OF_TASK} AND e.ref = r.ref"
    " ORDER BY e.scope_seq LIMIT 1) f"
    " CROSS JOIN LATERAL (SELECT e.received_at, e.author_id, e.scope_seq FROM hub.event e"
    f" WHERE {_OF_TASK} AND e.ref = r.ref ORDER BY e.scope_seq DESC LIMIT 1) l"
)
_EVENTS = (
    "SELECT ref, scope_seq, received_at, header_text, ct, sig FROM (SELECT found.*, sum(bytes) OVER down"
    " - first_value(bytes) OVER down AS beyond"
    " FROM (SELECT e.* FROM unnest(%(runs)s::text[]) AS r(ref) CROSS JOIN LATERAL (SELECT e.ref, e.scope_seq,"
    " e.received_at, e.header_text, e.ct, e.sig, e.size + octet_length(e.header_text) + 64 AS bytes FROM hub.event e"
    f" WHERE {_OF_TASK} AND e.ref = r.ref ORDER BY e.scope_seq DESC LIMIT %(events)s) e) found"
    " WINDOW down AS (ORDER BY ref DESC, scope_seq DESC ROWS UNBOUNDED PRECEDING)) listed"
    " WHERE beyond <= %(max_bytes)s ORDER BY ref DESC, scope_seq DESC"
)
"""The newest events of each run of the page, the first and as many behind it as `PAGE_BYTES` holds with their own
bytes."""


def task_runs(
    connection: Connection,
    task: UUID,
    scope: UUID,
    *,
    before: UUID | None,
    limit: int,
    events: int,
    oldest: bool = False,
    waiting: waits.Asked,
) -> dict[str, Any]:
    """The answer of the route for a task of the workgroup `scope` (module docstring), with `oldest` the runs in the
    other order; the events of a run stay newest first. `next_before` is the ID of the page's last run."""
    of_task = {"task": task, "scope": scope}
    statement = f"SELECT count(*) FROM ({_RUNS}) counted"
    counting = {**of_task, "before": _FIRST, "count": RUNS_COUNTED + 1}
    counted = cast(tuple[int], connection.execute(statement, counting).fetchone())  # an aggregate always answers a row
    walk, start = (_OLDEST_RUNS, _FIRST_OLDEST) if oldest else (_RUNS, _FIRST)
    place = start if before is None else str(before)
    found = [
        str(row[0]) for row in connection.execute(walk, {**of_task, "before": place, "count": limit + 1}).fetchall()
    ]
    runs = sorted(found, reverse=not oldest)[:limit]
    listed: dict[str, list[dict[str, Any]]] = {run: [] for run in runs}
    edges: dict[str, tuple[Any, ...]] = {}
    if runs:
        for row in connection.execute(_EDGES, {**of_task, "runs": runs, "counted": EVENTS_COUNTED + 1}).fetchall():
            edges[row[0]] = row
        for row in connection.execute(
            _EVENTS, {**of_task, "runs": runs, "events": events, "max_bytes": PAGE_BYTES}
        ).fetchall():
            listed[row[0]].append(stored_json(row[1:]))
    return {
        "runs": [_run(edges[run], listed[run]) for run in runs],
        "next_before": runs[-1] if len(found) > limit else None,
        "total": int(counted[0]),
        **waits.of_task(connection, task, scope, waiting),
    }


def _run(row: tuple[Any, ...], events: list[dict[str, Any]]) -> dict[str, Any]:
    run, first_at, last_at, device, last_seq, count = row
    # without an event of the run on the page the older ones begin at its newest
    older = None if len(events) >= count else events[-1]["scope_seq"] if events else int(last_seq) + 1
    return {
        "run": run,
        "device_id": str(device),
        "first_at": format_time(first_at),
        "last_at": format_time(last_at),
        "events": events,
        "events_total": int(count),
        "events_next_before": older,
    }
