"""What a subagent between two turns waits for, from the hub's record, for its parent on another device (ADR-4686).

The parent's device knows neither the refused turn nor the access order of a child that runs elsewhere. So the hub names
the wait in `remote_children[].wait` of the device state (`agent_hub.operations.remote.listing`), by the rule the runner
answers a child of its own with (`agent_runner.subagents.retries.turn_refused`), and `get_subagent_result` answers
`idle` with the cause and the beginning. Without a wait the entry has no such field: the
parent's device then answers `unknown`, never `working` (KONZEPT E-106), as towards a hub that does not know the field
or for a child whose runner reports no refusal.

A child that is `stopping` because its job is done ends only once no job runs that its end would end
(`agent_hub.sessions.job_end`, ADR-088 amendment PR-5819): the same field names that wait, `running_job` since the hub
ordered the end.

`tell_parent` hints the parent's device to read its state when such a wait began or changed."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.sessions.derive import (
    ACCESS_UNAVAILABLE,
    IDLE,
    MODEL_STOP_REASONS,
    MODEL_STOPS,
    RETRY_STARTS_S,
    STOPPING,
    SUSPENDED,
    WORKING,
)
from agent_hub.sessions.work import RUNNING_JOB, served

RECONCILE_HINT = "reconcile"
RESTS = (IDLE, SUSPENDED)
"""The states of a child between two turns."""
LOGIN = MODEL_STOPS["authentication_failed"]
CONTINUED = MODEL_STOP_REASONS - {MODEL_STOPS["billing_error"]}
"""The refusals the platform continues after (`agent_hub.sessions.derive.continued_stop_sql`)."""
_STOPS = ", ".join(f"'{reason}'" for reason in sorted(MODEL_STOP_REASONS))
COLUMNS = "ws.reason, ws.received_at, c.retry_wait_until, wo.reason, wo.since, wo.until, c.meaning"
"""The columns `wait_of` takes, over a child `c` and `JOINS`."""
JOINS = (
    " LEFT JOIN LATERAL (SELECT x.reason, x.received_at FROM (SELECT n.state, n.reason, n.received_at"
    f" FROM hub.session_transition n WHERE c.state IN ('{IDLE}', '{SUSPENDED}') AND n.session_id = c.id"
    f" AND (n.state = '{WORKING}' OR (n.state = '{IDLE}' AND n.reason IN ({_STOPS})))"
    f" ORDER BY n.seq DESC LIMIT 1) x WHERE x.state = '{IDLE}') ws ON true"
    " LEFT JOIN LATERAL (SELECT q.cause ->> 'reason' AS reason,"
    " COALESCE((q.cause ->> 'since')::timestamptz, q.decided_at) AS since,"
    " (q.wait ->> 'until')::timestamptz AS until FROM hub.session_access q"
    f" WHERE c.state IN ('{IDLE}', '{SUSPENDED}') AND q.session_id = c.id AND q.kind IS NULL AND q.wait IS NOT NULL"
    " LIMIT 1) wo ON true"
)
"""SQL after the source of a child `c`: `ws`, the refusal that ended its last turn (the rule of
`agent_hub.sessions.derive.model_stop_sql`), and `wo`, its access order when that names no access and waits. Both are
probes of a primary key and only for a child between two turns."""


def wait_of(state: str, found: Sequence[Any], now: datetime) -> dict[str, str] | None:
    """`wait` of a child in `state` from the values of `COLUMNS`: `{reason, since, until?}`, None when the hub knows
    none. First a refused sign-in, then an access that does not exist, then the refused turn with the time of its
    continuation - left out once that passed longer ago than a turn takes to start (`RETRY_STARTS_S`) -, then an access
    that is used up. An order alone counts only for a suspended child: a resting one runs on the access it holds. A
    child whose end waits for a running job names that wait (`work.RUNNING_JOB`, `agent_hub.sessions.job_end`)."""
    stop, stopped_at, retry, reason, since, until, kept = found
    if state == STOPPING:
        ends = served(state, kept)
        return {"reason": RUNNING_JOB, "since": str(ends["since"])} if ends["cause"] == RUNNING_JOB else None
    if state not in RESTS:
        return None
    refused = stop in CONTINUED
    if stop == LOGIN:
        return _named(stop, stopped_at)
    ordered = reason is not None and (refused or state == SUSPENDED)
    if ordered and reason == ACCESS_UNAVAILABLE:
        return _named(reason, since)
    if refused:
        passed = retry is None or retry + timedelta(seconds=RETRY_STARTS_S) <= now
        return _named(stop, stopped_at, None if passed else retry)
    return _named(reason, since, until) if ordered else None


def _named(reason: str, since: datetime, until: datetime | None = None) -> dict[str, str]:
    found = {"reason": reason, "since": format_time(since)}
    return found if until is None else {**found, "until": format_time(until)}


PARENT_SQL = (
    "SELECT p.device_id FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
    " WHERE c.id = %s AND p.device_id IS NOT NULL AND c.device_id IS DISTINCT FROM p.device_id"
    " AND p.state NOT IN ('stopped', 'failed')"
)
"""The device of a live parent of a child that runs elsewhere, by two primary keys; no row for every other session."""


def tell_parent(connection: psycopg.Connection[Any], session_id: UUID | str, effects: Any) -> None:
    """The hint `reconcile` for the device of the parent of a child that runs elsewhere (module docstring)."""
    row = connection.execute(PARENT_SQL, (session_id,)).fetchone()
    if row is not None:
        effects.hint(row[0], RECONCILE_HINT, {})
