"""The prepared course of "net free" (ADR-1191 section 4, migration `20261222130258_subscription_course`): what the
request of `GET /v1/me/subscriptions/summary` reads instead of computing the course itself.

At 200 subscriptions over 90 days the course took 2.5 to 3.5 s per request on one core (the read of its 72,200
samples alone about 1 s, and even their keys and times alone 95 to 129 ms), so no request that reads the samples holds
100 ms. The job `subscriptions.prepare_courses` (`agent_hub.subscriptions.prepared`) computes each user's course with
the code the request used (`agent_hub.subscriptions.summary.course_for`) and stores it here; the request reads one
row.

**The steps** (`STEPS`): the four steps of the ranges of the web (`HISTORY_RANGES` of
`web/src/core/subscriptions/summary.ts`, the same in `agent_platform.subsummary.RANGES`): 300 s for 1, 5 and 24 hours,
1800 s for 7 days, 7200 s for 30 days and 21600 s for 90 days. Per step one course over the longest range of that step
and its lead step (`leadRange` of the web), on the grid that ends with the step holding the job's now (`window`, as
`historyWindow` of the web): every range of the web and of the agent tool lies within it.

**What a request gets** (`read`): the steps of its span on the grid of the prepared course - each step that starts in
`[since, until)` of the request and lies in the prepared course - with the course's own `since`, `until` and `step` for
them and `prepared_at`, the time the job computed it: its figures are those of then (the step that held that time ends
there, a later step has no value yet). A span whose step is none of `STEPS` is `400 request_invalid` (`/step`): the hub
prepares no course for it. While no course of the user and step is prepared yet (a new user, right after the release)
the course is null.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import history

Connection = psycopg.Connection[Any]

STEPS: dict[int, int] = {300: 86_400, 1800: 604_800, 7200: 2_592_000, 21_600: 7_776_000}
"""Per step of the web the length in seconds of its longest range (`HISTORY_RANGES` of the web)."""
VARIANTS = {False: "general", True: "fable"}
"""The key of each variant of the switch "Fable" in the stored `charts`."""

READ = "SELECT since, until, prepared_at, charts FROM hub.subscription_course WHERE user_id = %s AND step = %s"
STORE = (
    "INSERT INTO hub.subscription_course (user_id, step, since, until, prepared_at, charts)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (user_id, step) DO UPDATE SET since = EXCLUDED.since,"
    " until = EXCLUDED.until, prepared_at = EXCLUDED.prepared_at, charts = EXCLUDED.charts"
    " WHERE hub.subscription_course.prepared_at <= EXCLUDED.prepared_at"
)
"""One user's course of one step, replaced by a newer one only (a pass that took longer never overwrites a later
one)."""


def window(step: int, now: datetime) -> history.Query:
    """The span of the prepared course of `step` at `now`: the longest range of the step and its lead step, ending with
    the step that holds `now` (module docstring)."""
    seconds = int(now.timestamp())
    until = datetime.fromtimestamp((seconds // step + 1) * step, UTC)
    return history.Query(until - timedelta(seconds=STEPS[step] + step), until, step)


def store(
    connection: Connection, user: UUID, span: history.Query, prepared_at: datetime, charts: dict[bool, Any]
) -> None:
    """Keep the course of both variants (`agent_hub.subscriptions.summary.course_for`) of `user` for `span`."""
    value = {VARIANTS[fable]: charts[fable] for fable in VARIANTS}
    connection.execute(STORE, (user, span.step, span.since, span.until, prepared_at, Jsonb(value)))


def read(connection: Connection, user: UUID, span: history.Query) -> dict[bool, dict[str, Any] | None]:
    """The course of `span` per variant from the prepared one (module docstring), None while none is prepared."""
    if span.step not in STEPS:
        raise HubError("request_invalid", detail={"pointers": ["/step"]})
    row = connection.execute(READ, (user, span.step)).fetchone()
    if row is None:
        return dict.fromkeys(VARIANTS)
    since, until, prepared_at, charts = row
    return {fable: cut(charts[key], since, until, prepared_at, span) for fable, key in VARIANTS.items()}


def cut(
    chart: dict[str, Any], since: datetime, until: datetime, prepared_at: datetime, span: history.Query
) -> dict[str, Any]:
    """The steps of `span` of a prepared chart (`since` to `until` in steps of `span.step`): those that start in
    `[span.since, span.until)`, with their `since`, `until` and `prepared_at`."""
    step = timedelta(seconds=span.step)
    count = len(chart["x"])
    first = max(0, -(-(span.since - since) // step))
    end = min(count, max(first, -(-(span.until - since) // step)))
    return {
        "since": format_time(since + first * step),
        "until": format_time(since + end * step),
        "step": span.step,
        "x": chart["x"][first:end],
        "lines": [{**line, "values": line["values"][first:end]} for line in chart["lines"]],
        "prepared_at": format_time(prepared_at),
    }
