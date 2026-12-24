"""The five reports of ADR-906 section 7 (work package WM-12), each read from the projections of
`agent_hub.reports.projection`; no report reads the tasks, and of the audit only the oldest row after the job's
cursor, by key ("Freshness").

- **Burndown** of a sprint (`burndown`): per day of the sprint what is left - the estimate, in the unit of the sprint's
  board, of its tasks that are not done - and the ideal line from what the sprint held at its start to nothing at its
  last day.
- **Burnup** of a sprint (`burnup`): per day the estimate of all its tasks (`scope`) and of the done ones
  (`completed`), and in the unit `time` the work logged on its tasks (`logged`).
- **Velocity** of a board (`velocity`): per closed sprint, newest first, what it held at its start (`committed`) and the
  done tasks it held at its completion (`completed`), in the board's unit, and the average of `completed` over the
  sprints of the page.
- **Cumulative flow** of a topic (`cumulative_flow`): per day the number of its tasks per status (`bands`, one per
  category and own status, the default status of a category with `status_id` null). A page holds at most
  `BANDS_KEPT` statuses - the most live statuses of one workflow and the three default statuses -, the same on every
  day of the page; where more statuses have tasks on a day of the page (statuses archived, or the topic given another
  workflow, within the page), it keeps the `BANDS_KEPT` with the most tasks summed over the page's days - ties in the
  order of the bands - and folds the rest into one more band `other` (`category` `other`, `status_id` null), so a
  day holds at most `BANDS_MAX` bands. The sums count the reader's tasks alone, like every figure ("Who counts").
- **Created against resolved** of a topic (`created_resolved`): per day how many tasks entered the topic and how many
  reached the category `completed` in it, and both summed from the first day of the page.

**Days** (ADR-906 section 12, invariant 15): every day is a calendar day of the time zone the request names (`tz`, UTC
without one), and the value of a day is the state at its end - the newest stored quarter hour before the start of the
next day; a day that has not begun on the hub's clock has no value (null). A sprint's days are its stored days; a
topic's window is `from` to `to` (both included, at most `DAYS_PAGE` days, else `400 request_invalid` at `/to`), by
default the `WINDOW_DEFAULT` days up to the reader's day. An answer holds one page of them, from `from` on, and names
the first day of the next page in `next_from` (null at the last day of the sprint or the window).

**Who counts** (invariant 2): every figure counts only the tasks of the workgroups the reader reads - as sprint health
does (`agent_hub.workplan.health`), since the invariant names no exception for a report -, so a reader who cannot read
a task finds no trace of it in any figure, and the answers of a reader of every workgroup and of a reader of some are
alike in form. A report reads, per day, one row per workgroup the reader reads that has rows of the scope
(`hub.report_scope_wg`), or the one row of `ALL` when the reader reads every such workgroup.

**Cost**: a page is one statement of probes - an instant (each day's end, and the start of the first day or the state
now) times a workgroup -, whatever the number of tasks and the length of the history; the number of days of a page
(`page_days`) keeps it at `PROBES_MAX` probes at most, so a reader of many workgroups of the scope gets shorter pages
(92 days up to 43 workgroups, 39 at 100, 9 at 400, 3 at 1,000, 1 at 2,000). A reader of more than `WORKGROUPS_MAX`
(2,000) workgroups of the scope - where even a page of one day would probe more - is answered `413 quota_exceeded`
(`quota.scope` `topic` or `sprint`, `used` the reader's workgroups of the scope). Page size and refusal depend on the
workgroups of the scope the reader reads alone, so they tell nothing of one the reader cannot read; the workgroups
are read by the reader's list, and whether the scope has rows of any other workgroup by one probe. `PROBES_MAX` bounds
the probes of the series alone: beside them a page reads by key one row of `hub.report_scope_wg` per workgroup the
reader reads in the organization, and a sprint's page one row of `hub.report_sprint` per such workgroup (`_committed`),
so those reads grow with the reader's workgroups, never with the days, the tasks or the history. The velocity
probes the figures of a sprint per workgroup the reader reads in the organization: a page holds `limit` sprints, but
at most `PROBES_MAX` divided by those workgroups (one at least, `next_before` names the rest), and a reader of more
than `PROBES_MAX` workgroups is answered `413 quota_exceeded` (`quota.scope` `board`).

**Freshness**: every answer names `projected_at`, the time of the job's last step (null before it first stood at the
head of the audit chain, and after `agent-hub reports-reset` until it stands there again), and `current`, whether the
oldest audit row the job has not applied is younger than `CURRENT_LAG` (60 s; true when there is none): false while
the job catches up - after the switch went on again, after a reset, after a stop of the hub - so a client shows such
figures as incomplete. Both are the same for every reader, and neither moves with the activity of a workgroup: the job
steps every `CHECK_SECONDS` whatever it finds, and a backlog of rows older than a minute is one of the whole hub. An
answer may lack a change younger than that minute while `current` is true.

**Rebuilding**: while the projection is being built - before the job first stood at the head of the audit chain, and
from the first transaction of `agent-hub reports-reset` (the marker `reset_at`) until the job stands there again
(`reached_at` null) - a report reads none of the six tables of the projection and answers at once `rebuilding` true,
`projected_at` null, `current` false and no figures: no days, `figures` null, no sprints of a velocity, no page
(`rebuilding_answer`). The deleted rows of a reset stay in the tables' indexes until a vacuum, and a probe of the newest
row before an instant would step over every one of them between that instant and the nearest live row - over 100 ms
for a page of many days; the job re-projects the rows in order, so until it stands at the head the days of a page may
be partly projected, which no answer presents. Once it stands there every probed row has been written again, so the
nearest index entry of each probe is a live row and its dead predecessor of the same key is the only one it steps
over. The answer of the rebuild depends on the cursor alone, so it is the same for every reader of the scope (invariant
2), whichever workgroups of it the reader reads; the checks before it - the right, the scope's existence, a malformed
parameter - stay as they are. `rebuilding` is false in every other answer.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.read import readable_workgroups
from agent_hub.boards import store as boards
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.reports import projection
from agent_hub.reports.projection import ALL, CATEGORIES, CREATED, RESOLVED, SPRINT_SERIES, TOPIC_SERIES, Vector
from agent_hub.tasks import days
from agent_hub.tasks.fields import topic_known
from agent_hub.workflows import store as workflows
from agent_hub.workplan import store as sprints

Connection = psycopg.Connection[Any]
DAYS_PAGE = 92
"""The most days one page of a report holds (a quarter of a year)."""
PROBES_MAX = 4000
"""The most probes of a stored row one page reads: an instant times a workgroup (module docstring, "Cost")."""
WORKGROUPS_MAX = PROBES_MAX // 2
"""The most workgroups of a scope a reader may read for a report: a page of one day probes two instants (module
docstring, "Cost")."""
WINDOW_DEFAULT = 30
"""The days of a topic's page without `from` and `to`: the reader's day and the 29 before it."""
CURRENT_LAG = timedelta(seconds=60)
"""An answer is `current` while the oldest audit row the job has not applied is younger than this (module docstring,
"Freshness"): twelve times the job's interval, so only a backlog of the whole hub turns it false."""
BANDS_KEPT = workflows.LIVE_STATUSES + len(CATEGORIES)
"""The most statuses of a page of the cumulative flow (module docstring): every live status of one workflow and the
default status of each category, so a topic that keeps one workflow through the page never folds a status."""
BANDS_MAX = BANDS_KEPT + 1
"""The most bands of a day of the cumulative flow: the statuses kept and the band `other` of the rest."""
OTHER = "other"
"""The `category` of the band that folds the statuses a page of the cumulative flow does not keep."""
VELOCITY_DEFAULT, VELOCITY_MAX = 7, 20
"""The closed sprints of a page of the velocity, by default and at most."""
_UNIT_COLUMNS = {sprints.POINTS: "points", sprints.TIME: "seconds", sprints.TASKS: "tasks"}


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def _scope_wgs(connection: Connection, scope: UUID, readable: Sequence[UUID], kind: str) -> tuple[list[UUID], int]:
    """The workgroups whose rows a report of `scope` (`kind` `topic` or `sprint`) reads for this reader (module
    docstring), and the number of the workgroups of the scope the reader reads, which sizes a page (`page_days`); over
    `WORKGROUPS_MAX` of them `413 quota_exceeded` (module docstring, "Cost")."""
    held = {
        row[0]
        for row in connection.execute(
            "SELECT wg_id FROM hub.report_scope_wg WHERE scope_id = %s AND wg_id = ANY(%s::uuid[])",
            (scope, list(readable)),
        ).fetchall()
    }
    if len(held) > WORKGROUPS_MAX:
        raise HubError("quota_exceeded", detail={"quota": {"scope": kind, "limit": WORKGROUPS_MAX, "used": len(held)}})
    if not held:
        return [], 0
    unseen = connection.execute(
        "SELECT 1 FROM hub.report_scope_wg WHERE scope_id = %s AND NOT (wg_id = ANY(%s::uuid[])) LIMIT 1",
        (scope, list(held)),
    ).fetchone()
    return ([ALL] if unseen is None else sorted(held)), len(held)


def page_days(readable_in_scope: int) -> int:
    """The days of a page for a reader of `readable_in_scope` workgroups of the scope (module docstring, "Cost"): at
    most `PROBES_MAX` probes of a row per page - its days and one more instant, times the workgroups -, `DAYS_PAGE`
    days at most. It depends on the workgroups the reader reads alone - never on whether the scope has rows of a
    workgroup the reader cannot read -, so its size tells nothing of such a workgroup (invariant 2)."""
    return max(1, min(DAYS_PAGE, PROBES_MAX // max(1, readable_in_scope) - 1))


def states_at(
    connection: Connection, series: projection._Series, scope: UUID, wgs: Sequence[UUID], instants: Sequence[datetime]
) -> list[Vector]:
    """The state of `scope` at each instant summed over `wgs`: per instant and workgroup the newest row before it."""
    found: list[Vector] = [{} for _ in instants]
    if not wgs or not instants:
        return found
    rows = connection.execute(
        f"SELECT k.i, {', '.join('r.' + c for c in series.columns)} FROM unnest(%s::timestamptz[]) WITH ORDINALITY"
        " k(e, i) CROSS JOIN unnest(%s::uuid[]) w(wg) CROSS JOIN LATERAL"
        f" (SELECT {', '.join(series.columns)} FROM hub.{series.table} t WHERE t.{series.scope} = %s"
        " AND t.wg_id = w.wg AND t.bucket < k.e ORDER BY t.bucket DESC LIMIT 1) r",
        (list(instants), list(wgs), scope),
    ).fetchall()
    for row in rows:
        index = int(row[0]) - 1
        found[index] = projection._plus(found[index], series.decode(row[1:]))
    return found


REBUILDING: dict[str, Any] = {"projected_at": None, "current": False, "rebuilding": True}
"""The freshness of an answer while the projection is being built (module docstring, "Rebuilding")."""


def projection_state(connection: Connection, now: datetime) -> dict[str, Any]:
    """`projected_at`, `current` and `rebuilding` of an answer (module docstring, "Freshness" and "Rebuilding"): one
    probe of the cursor and of the oldest audit row after it; `REBUILDING` before the job's first step and while
    `reached_at` is null - also while the marker `reset_at` is set, since the reset's first transaction clears
    `reached_at` with it (`agent_hub.reports.projection._begin`) and the job sets it again only at the head."""
    found = connection.execute(
        "SELECT c.stepped_at, c.reached_at, (SELECT a.at FROM hub.audit a WHERE a.seq > c.seq ORDER BY a.seq LIMIT 1)"
        " FROM hub.report_cursor c WHERE c.id = 1"
    ).fetchone()
    if found is None or found[1] is None:
        return dict(REBUILDING)
    current = found[2] is None or found[2] > now - CURRENT_LAG
    return {"projected_at": format_time(found[0]), "current": current, "rebuilding": False}


def rebuilding_answer(kind: str, head: dict[str, Any]) -> dict[str, Any]:
    """The answer of a report while the projection is being built (module docstring, "Rebuilding"): `head` - the
    report's fields that are no figure, from the scope's own row - with no figures and `REBUILDING`; `kind` `sprint`,
    `velocity` or `topic`."""
    empty: dict[str, Any] = {
        "sprint": {"days": [], "figures": None, "from": None, "to": None, "next_from": None},
        "velocity": {"sprints": [], "average": None, "next_before": None},
        "topic": {"days": [], "from": None, "to": None, "next_from": None, "figures": None},
    }[kind]
    return {"report": {**head, **empty, **REBUILDING}}


def _day(text: str | None, pointer: str) -> date | None:
    if text is None:
        return None
    found = days.parse_day(text) if len(text) <= len("YYYY-MM-DD") else None
    if found is None:
        raise _invalid(pointer)
    return found


def _ends(first: date, last: date, zone: tzinfo) -> list[datetime]:
    """The first instant after each day from `first` to `last`."""
    return [days.day_start(first + timedelta(days=offset + 1), zone) for offset in range((last - first).days + 1)]


def _begun(day: date, zone: tzinfo, now: datetime) -> bool:
    return days.day_start(day, zone) <= now


# --- sprints -----------------------------------------------------------------------------------------------------


def _sprint_window(held: sprints.Sprint, given: str | None, size: int) -> tuple[date, date, date | None] | None:
    """`(first, last, next_from)` of a sprint's page of at most `size` days, None for a sprint without days."""
    if held.start_date is None or held.end_date is None:
        if given is not None:
            raise _invalid("/from")
        return None
    first = _day(given, "/from") or held.start_date
    if not held.start_date <= first <= held.end_date:
        raise _invalid("/from")
    last = min(held.end_date, first + timedelta(days=size - 1))
    return first, last, (last + timedelta(days=1)) if last < held.end_date else None


def _committed(connection: Connection, sprint: UUID, readable: Sequence[UUID]) -> tuple[Vector, Vector]:
    """What the sprint held at its start and the done tasks at its completion (zero before), over `readable`."""
    rows = connection.execute(
        "SELECT committed_tasks, committed_points, committed_seconds, completed_tasks, completed_points,"
        " completed_seconds FROM hub.report_sprint WHERE sprint_id = %s AND wg_id = ANY(%s::uuid[])",
        (sprint, list(readable)),
    ).fetchall()
    committed: Vector = {"tasks": 0, "points": 0, "seconds": 0}
    completed: Vector = {"tasks": 0, "points": 0, "seconds": 0}
    for row in rows:
        for index, name in enumerate(("tasks", "points", "seconds")):
            committed[name] += int(row[index] or 0)
            completed[name] += int(row[index + 3] or 0)
    return committed, completed


def _sprint_base(connection: Connection, user: UUID, org: UUID, sprint: UUID) -> tuple[sprints.Sprint, str, list[UUID]]:
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    held = sprints.of_org(connection, org, sprint)
    unit = cast(tuple[Any, ...], sprints.board_row(connection, held.board_id))[4]
    return held, str(unit), readable_workgroups(connection, org, user)


def _ideal(start: date, end: date, committed: int, day: date) -> float:
    """The ideal line at the end of `day` of a started sprint of the days `start` to `end`: the committed estimate,
    falling evenly to nothing at the last day."""
    total = (end - start).days + 1
    left = (end - day).days
    return round(committed * left / total, 3)


def sprint_report(
    connection: Connection,
    user: UUID,
    org: UUID,
    sprint: UUID,
    *,
    kind: str,
    given_from: str | None,
    now: datetime,
    zone: tzinfo,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/sprints/{sprint}/reports/burndown` and `.../burnup` (module docstring)."""
    held, unit, readable = _sprint_base(connection, user, org, sprint)
    _sprint_window(held, given_from, 1)  # a malformed or foreign `from` is refused also while the projection is built
    state = projection_state(connection, now)
    if state["rebuilding"]:
        return rebuilding_answer("sprint", {"sprint_id": str(sprint), "state": held.state, "unit": unit})
    wgs, counted = _scope_wgs(connection, sprint, readable, "sprint")
    window = _sprint_window(held, given_from, page_days(counted))
    column = _UNIT_COLUMNS[unit]
    committed_all, completed_all = _committed(connection, sprint, readable)
    started = held.state != sprints.PLANNED
    committed = committed_all[column] if started else None
    rows: list[dict[str, Any]] = []
    first = last = None
    if window is not None:
        first, last, _ = window
    # the days' ends and the state now in one statement (module docstring, "Cost")
    ends = [] if first is None or last is None else _ends(first, last, zone)
    found = states_at(connection, SPRINT_SERIES, sprint, wgs, [*ends, now + projection.QUARTER])
    current = found[-1]
    if first is not None:
        for offset, vector in enumerate(found[:-1]):
            day = first + timedelta(days=offset)
            begun = _begun(day, zone, now)
            scope, done = vector.get(column, 0), vector.get(f"done_{column}", 0)
            entry: dict[str, Any] = {"day": day.isoformat()}
            if kind == "burndown":
                entry["remaining"] = scope - done if begun else None
                # a started sprint has its days (the CHECK `sprint_state_times`); a planned one has no ideal line
                entry["ideal"] = (
                    None
                    if committed is None
                    else _ideal(cast(date, held.start_date), cast(date, held.end_date), committed, day)
                )
            else:
                entry["scope"] = scope if begun else None
                entry["completed"] = done if begun else None
                if unit == sprints.TIME:
                    entry["logged"] = vector.get("logged_seconds", 0) if begun else None
            rows.append(entry)
    scope_now, done_now = current.get(column, 0), current.get(f"done_{column}", 0)
    figures: dict[str, Any]
    if kind == "burndown":
        figures = {
            "committed": committed,
            "completed": completed_all[column] if held.state == sprints.CLOSED else done_now,
            "remaining": scope_now - done_now,
        }
    else:
        figures = {"scope": scope_now, "completed": done_now}
        if unit == sprints.TIME:
            figures["logged"] = current.get("logged_seconds", 0)
    return {
        "report": {
            "sprint_id": str(sprint),
            "state": held.state,
            "unit": unit,
            "days": rows,
            "figures": figures,
            "from": None if window is None else window[0].isoformat(),
            "to": None if window is None else window[1].isoformat(),
            "next_from": None if window is None or window[2] is None else window[2].isoformat(),
            **state,
        }
    }


def velocity(
    connection: Connection, user: UUID, org: UUID, board: UUID, *, before: int | None, limit: int, now: datetime
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}/reports/velocity` (module docstring): the closed sprints of the board, newest
    number first, `limit` per page before the number `before`."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    row = sprints.board_row(connection, board)
    if row is None or row[0] != org:
        raise HubError("not_found")
    unit = str(row[4])
    state = projection_state(connection, now)
    if state["rebuilding"]:
        return rebuilding_answer("velocity", {"board_id": str(board), "unit": unit})
    column = _UNIT_COLUMNS[unit]
    readable = readable_workgroups(connection, org, user)
    if len(readable) > PROBES_MAX:
        quota = {"scope": "board", "limit": PROBES_MAX, "used": len(readable)}
        raise HubError("quota_exceeded", detail={"quota": quota})
    # a probe of the figures per sprint and readable workgroup (module docstring, "Cost")
    size = min(limit, max(1, PROBES_MAX // max(1, len(readable))))
    page = " AND number < %s" if before is not None else ""
    found = connection.execute(
        "SELECT id, number, started_at, completed_at FROM hub.sprint WHERE board_id = %s AND state = 'closed'"
        f"{page} ORDER BY number DESC LIMIT %s",
        (board, *(() if before is None else (before,)), size + 1),
    ).fetchall()
    shown = found[:size]
    figures = {
        row[0]: row[1:]
        for row in connection.execute(
            f"SELECT sprint_id, sum(committed_{column}), sum(COALESCE(completed_{column}, 0)) FROM hub.report_sprint"
            " WHERE sprint_id = ANY(%s::uuid[]) AND wg_id = ANY(%s::uuid[]) GROUP BY sprint_id",
            ([item[0] for item in shown], list(readable)),
        ).fetchall()
    }
    items: list[dict[str, Any]] = []
    for sprint, number, started_at, completed_at in shown:
        committed, completed = figures.get(sprint, (0, 0))
        items.append(
            {
                "sprint_id": str(sprint),
                "number": int(number),
                "started_at": None if started_at is None else format_time(started_at),
                "completed_at": None if completed_at is None else format_time(completed_at),
                "committed": int(committed),
                "completed": int(completed),
            }
        )
    average = None if not items else round(sum(item["completed"] for item in items) / len(items), 3)
    return {
        "report": {
            "board_id": str(board),
            "unit": unit,
            "sprints": items,
            "average": average,
            "next_before": items[-1]["number"] if len(found) > size else None,
            **state,
        }
    }


# --- topics ------------------------------------------------------------------------------------------------------


def topic_window(given_from: str | None, given_to: str | None, today: date) -> tuple[date, date]:
    """The days of a topic's page (module docstring); `400 request_invalid` at `/from` or `/to`."""
    if given_from is None and given_to is None:
        return today - timedelta(days=WINDOW_DEFAULT - 1), today
    first = _day(given_from, "/from")
    if first is None:
        raise _invalid("/from")
    last = _day(given_to, "/to")
    if last is None or last < first or (last - first).days + 1 > DAYS_PAGE:
        raise _invalid("/to")
    return first, last


def _topic_page(
    connection: Connection, user: UUID, org: UUID, topic: UUID, window: tuple[date, date], *, now: datetime
) -> tuple[list[UUID], date, date, date | None, dict[str, Any]] | None:
    """`(workgroups, first, last, next_from, freshness)` of a topic's page: the asked window, cut to `page_days` days;
    None while the projection is being built (module docstring, "Rebuilding")."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    state = projection_state(connection, now)
    if state["rebuilding"]:
        return None
    wgs, counted = _scope_wgs(connection, topic, readable_workgroups(connection, org, user), "topic")
    first, asked = window
    last = min(asked, first + timedelta(days=page_days(counted) - 1))
    return wgs, first, last, (last + timedelta(days=1)) if last < asked else None, state


def _band(key: str) -> tuple[int, str]:
    category, _, status = key.partition("/")
    return CATEGORIES.index(category), status


def page_bands(found: Sequence[Vector]) -> tuple[list[str], list[str]]:
    """`(kept, folded)`: the status keys of a page of the cumulative flow (module docstring), `kept` in the order of the
    bands, at most `BANDS_KEPT` - those with the most tasks summed over the page's days, ties in the order of the
    bands -, and `folded` the rest, which the band `other` sums. `found` holds the reader's tasks alone."""
    totals: dict[str, int] = {}
    for vector in found:
        for key, count in vector.items():
            if not key.startswith("+") and count:
                totals[key] = totals.get(key, 0) + count
    ranked = sorted(totals, key=lambda key: (-totals[key], _band(key)))
    return sorted(ranked[:BANDS_KEPT], key=_band), ranked[BANDS_KEPT:]


def cumulative_flow(
    connection: Connection,
    user: UUID,
    org: UUID,
    topic: UUID,
    *,
    window: tuple[date, date],
    now: datetime,
    zone: tzinfo,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/reports/cumulative-flow` (module docstring)."""
    page = _topic_page(connection, user, org, topic, window, now=now)
    if page is None:
        return rebuilding_answer("topic", {"topic_id": str(topic)})
    wgs, first, last, following, state = page
    found = states_at(connection, TOPIC_SERIES, topic, wgs, _ends(first, last, zone))
    keys, folded = page_bands(found)
    rows = []
    for offset, vector in enumerate(found):
        day = first + timedelta(days=offset)
        begun = _begun(day, zone, now)
        bands = None
        if begun:
            bands = [
                {
                    "category": key.partition("/")[0],
                    "status_id": key.partition("/")[2] or None,
                    "count": vector.get(key, 0),
                }
                for key in keys
            ]
            if folded:
                bands.append({"category": OTHER, "status_id": None, "count": sum(vector.get(key, 0) for key in folded)})
        rows.append({"day": day.isoformat(), "bands": bands})
    # the key figure: the tasks in no status of the category `completed` at the end of the page's last begun day
    open_count = None
    for vector, row in zip(found, rows, strict=True):
        if row["bands"] is not None:
            open_count = sum(count for key, count in vector.items() if key.split("/")[0] in CATEGORIES[:2])
    answer = _topic_answer(topic, (first, last, following), rows, state)
    answer["figures"] = {"open": open_count}
    return {"report": answer}


def created_resolved(
    connection: Connection,
    user: UUID,
    org: UUID,
    topic: UUID,
    *,
    window: tuple[date, date],
    now: datetime,
    zone: tzinfo,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/reports/created-resolved` (module docstring)."""
    page = _topic_page(connection, user, org, topic, window, now=now)
    if page is None:
        return rebuilding_answer("topic", {"topic_id": str(topic)})
    wgs, first, last, following, state = page
    instants = [days.day_start(first, zone), *_ends(first, last, zone)]
    found = states_at(connection, TOPIC_SERIES, topic, wgs, instants)
    rows: list[dict[str, Any]] = []
    created_sum = resolved_sum = 0
    for offset in range(len(instants) - 1):
        day = first + timedelta(days=offset)
        if not _begun(day, zone, now):
            rows.append(
                {"day": day.isoformat(), "created": None, "resolved": None, "created_sum": None, "resolved_sum": None}
            )
            continue
        before, after = found[offset], found[offset + 1]
        created = after.get(CREATED, 0) - before.get(CREATED, 0)
        resolved = after.get(RESOLVED, 0) - before.get(RESOLVED, 0)
        created_sum += created
        resolved_sum += resolved
        rows.append(
            {
                "day": day.isoformat(),
                "created": created,
                "resolved": resolved,
                "created_sum": created_sum,
                "resolved_sum": resolved_sum,
            }
        )
    answer = _topic_answer(topic, (first, last, following), rows, state)
    answer["figures"] = {"created": created_sum, "resolved": resolved_sum, "net": created_sum - resolved_sum}
    return {"report": answer}


def _topic_answer(
    topic: UUID,
    page: tuple[date, date, date | None],
    rows: list[dict[str, Any]],
    state: dict[str, Any],
) -> dict[str, Any]:
    first, last, following = page
    return {
        "topic_id": str(topic),
        "days": rows,
        "from": first.isoformat(),
        "to": last.isoformat(),
        "next_from": None if following is None else following.isoformat(),
        **state,
    }


def board_id(text: str) -> UUID:
    """The board of a velocity's path: a stored board (a UUIDv7); the computed default board has no sprints, so its
    path is `404 not_found` like an unknown board."""
    found = boards.parse_board(text)
    if found.board is None:
        raise HubError("not_found")
    return found.board
