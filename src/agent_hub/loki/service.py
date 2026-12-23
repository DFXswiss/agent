"""The hub's side of a `loki.query` (ADR-775 sections 3 to 5; 03-api.md section 6.1 `POST /v1/device/loki/query`).

The runner registers the operation as usual (rights, profile, limits of the hub) and, when it executes it, asks the
hub with the operation, the session, the attempt and the parameters. **Admission** (`admit`, one transaction):

1. the operation exists, is a `loki.query` of that session and ran on the asking device - `404 not_found` otherwise
   (an unknown and a foreign operation look alike);
2. the operation is `accepted` or `executing`, its session has not ended and its task is not closed;
3. the workgroup is released for production logs (`hub.logs_release`, `release`);
4. **Anthropic only**: every session of the task that has not ended (`stopped`, `failed`) runs on an Anthropic model
   access (`subscription`, `api_key`; the hub's `session.model_access`) of the first agent program; a session without
   a known access, one that is `resuming`, one whose claim of a start outside that access no report has answered yet
   (`CLAIM_OPEN`, `claims`) and one of a task pinned to another program (`OTHER_PROGRAM`) counts as outside. When the
   only sessions against the query are ones whose access the hub does not know yet - no access reported, or
   `resuming`, whose new access is reported only once it runs again - the refusal is retryable (`NOT_KNOWN`): the
   session's reports reach the hub through the device's outbox, the query by its own request, so a query sent right
   after a start can arrive before the report that names the access, and the runner's next attempt checks this step
   again, passing it only when the reported access is a permitted one. The retryable refusal comes only after steps 5
   to 8 passed, since no report can change them. `GATE` reads step 3 with the old check; only after it found a
   session outside does `NOT_KNOWN_FACTS` tell them apart (`REALLY_OUTSIDE`), reading steps 7 and 8 with it: a
   session really outside keeps the refusal final (`NOT_ANTHROPIC`), also next to one whose access is not known;
5. the hub holds a login at the log store (`config.LokiLogin`);
6. the parameters pass the rules of `params`;
7. this attempt of the operation has not run yet;
8. the bounds (`MAX_OPEN`, `MAX_OPEN_OWNER`, `MAX_PER_MINUTE_OWNER`, `MAX_PER_MINUTE_TASK`), counted over
   `hub.log_query` under one transaction lock, so two admissions never both see room for one query; an attempt that
   did not finish within `STALE` (a hub restart under it) no longer counts as open. Not the bounds of `dfx.debug`
   (`agent_runner.dfxdebug.limits`): those are a pre-check of one runner device over its own operations, while the
   hub's one login serves every device (ADR-775 section 5 names this deviation).

A refused step 2 to 8 is `Refused` with the operation's error code and a sentence that names the remedy (E-05), and an
audit row `loki.read` with result `denied` and the code. An admitted attempt is stored in `hub.log_query` (who, which
workgroup, the time range, the query text, limit and direction) and audited `loki.read` (outcome `started`, the time
range, its length, the limit, the direction and the SHA-256 of the query text) in the same transaction, before the
store is asked: a query that ran always has its row in the audit chain, also when the hub stops before it ends.
`finish` records the outcome and the number of entries the store answered and writes the second row `loki.read`
(result `ok` or `failed`, the outcome and the entries) - never a log line or any other part of the result.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.agents import session_actor
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.errors import HubError
from agent_hub.loki import params as query_params
from agent_hub.loki.params import Query

Connection = psycopg.Connection[Any]
TYPE = "loki.query"
OPEN_STATES = ("accepted", "executing")
ENDED = ("stopped", "failed")
ANTHROPIC = ("api_key", "subscription")
RESUMING = "resuming"
MAX_OPEN = 4
"""Queries of the whole hub at the log store at once (the store's own query limits, ADR-775 section 5)."""
MAX_OPEN_OWNER = 2
MAX_PER_MINUTE_OWNER = 20
MAX_PER_MINUTE_TASK = 20
WINDOW = timedelta(seconds=60)
STALE = timedelta(seconds=120)
LOCK = "SELECT pg_advisory_xact_lock(hashtext('hub.loki.query'))"

NOT_OPEN = "The operation is no longer accepted; request the query again."
ENDED_TEXT = "The session has ended or its task is closed; nothing was read."
NOT_RELEASED = (
    "Production logs are not released to this workgroup. An admin of the organization switches them on in the"
    " workgroup's settings (Production logs) or with agent-platform wg logs --wg <workgroup id> --on."
)
NOT_ANTHROPIC = (
    "Production logs may only be read while every running session of this task runs on an Anthropic model"
    " (personal-data exception of the log store)."
)
NOT_KNOWN = (
    "The model access of a session of this task is not reported yet; the platform tries again. Nothing was read."
)
UNCONFIGURED = "The platform has no login at the log store configured; an operator sets it up. Nothing was read."
REPEATED = "This attempt of the operation ran already; the platform runs the query again as its next attempt."
RUNNING = (
    f"At most {MAX_OPEN_OWNER} log queries of the task owner run at once; wait for the open ones to finish, then ask"
    " again."
)
BUSY = f"At most {MAX_OPEN} log queries of the platform run at once; try again in a few seconds."
TOO_MANY = (
    f"At most {MAX_PER_MINUTE_OWNER} log queries of the task owner and {MAX_PER_MINUTE_TASK} of one task per minute;"
    " wait a minute, then ask again, and prefer fewer queries with a narrower selector or a larger limit."
)
INVALID = (
    "The query is LogQL of 1 to 2048 printable characters; the time range is either since_minutes (1-1440) or start"
    " and end (at most 24 h apart, end at most 60 s in the future, start at most 30 days ago); limit 1-1000, direction"
    " backward or forward, step 1-3600."
)


class Refused(Exception):
    """A query the hub does not run: the operation's error code, the sentence and whether a retry may help."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class Request:
    """What the device asks: the operation, its session, the attempt (1-4) and the parameters."""

    operation_id: UUID
    session_id: UUID
    attempt: int
    params: Any


@dataclass(frozen=True)
class Operation:
    """The registered operation behind a request, with its task and session."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    owner_id: UUID
    triggered_by: UUID | None
    state: str
    open: bool


@dataclass(frozen=True)
class Admission:
    """An admitted attempt: the operation and the checked query."""

    operation_id: UUID
    attempt: int
    operation: Operation
    query: Query


OPERATION = (
    "SELECT o.org_id, o.wg_id, o.task_id, o.session_id, t.owner_id, o.triggered_by, o.state,"
    " s.ended_at IS NULL AND s.state <> ALL(%(ended)s) AND t.state <> 'closed'"
    " FROM hub.operation o JOIN hub.task t ON t.id = o.task_id JOIN hub.session s ON s.id = o.session_id"
    " WHERE o.id = %(id)s AND o.session_id = %(session)s AND o.type = %(type)s AND o.device_id = %(device)s"
)
CLAIM_OPEN = "s.outside_claim_position IS NOT NULL"
"""A session's claim of a start or resume outside the permitted access (`claims`) that no report of the session has
answered yet: no transition that changed its state, other than `resuming`, the device wrote after the claim was applied
(`claims.answered`)."""
OTHER_PROGRAM = (
    "(EXISTS (SELECT 1 FROM hub.task_combination c WHERE c.task_id = s.task_id AND c.agent_program <> 'claude-code')"
    " OR EXISTS (SELECT 1 FROM hub.session_combination sc WHERE sc.session_id = s.id))"
)
"""The session's task is pinned to another agent program than the first (`hub.task_combination`, ADR-1027): its access
kinds `api_key` and `subscription` have the first program's names but are not Anthropic's (owner decision of
2026-12-14), so such a session counts as outside. A task without a row runs the first program."""
_OUTSIDE_ROW = (
    "SELECT 1 FROM hub.session s WHERE s.task_id = %(task)s AND s.state <> ALL(%(ended)s)"
    f" AND (s.state = %(resuming)s OR s.model_access IS NULL OR s.model_access <> ALL(%(anthropic)s) OR {CLAIM_OPEN}"
    f" OR {OTHER_PROGRAM})"
)
REALLY_OUTSIDE = (
    f"{_OUTSIDE_ROW} AND ((s.state <> %(resuming)s AND s.model_access IS NOT NULL) OR {CLAIM_OPEN} OR {OTHER_PROGRAM})"
    " LIMIT 1"
)
"""Whether a session of the task is outside in a way a later report cannot lift - a known access outside, an open claim
or another program; it stops at its first row."""
COUNTS = (
    "SELECT count(*) FILTER (WHERE finished_at IS NULL AND started_at > %(stale)s),"
    " count(*) FILTER (WHERE finished_at IS NULL AND started_at > %(stale)s AND owner_id = %(owner)s),"
    " count(*) FILTER (WHERE started_at > %(window)s AND owner_id = %(owner)s),"
    " count(*) FILTER (WHERE started_at > %(window)s AND task_id = %(task)s)"
    " FROM hub.log_query WHERE started_at > %(oldest)s"
)
RAN = "SELECT 1 FROM hub.log_query WHERE operation_id = %(operation)s AND attempt = %(attempt)s"
_RELEASED = "SELECT 1 FROM hub.logs_release WHERE wg_id = %(wg)s AND enabled"
GATE = f"SELECT EXISTS ({_RELEASED}), EXISTS ({_OUTSIDE_ROW} LIMIT 1)"
"""Steps 3 and 4 of the module docstring in one statement: the workgroup is released, and a session of the task that
has not ended is outside (`_OUTSIDE_ROW`, the scan of `outside_anthropic`, stopping at its first row)."""
NOT_KNOWN_FACTS = (
    f"SELECT r.*, a.*, c.* FROM (SELECT EXISTS ({REALLY_OUTSIDE})) r, (SELECT EXISTS ({RAN})) a, ({COUNTS}) c"
)
"""Read only after `GATE` found a session outside, in one statement: whether one is really outside (`REALLY_OUTSIDE`,
step 4), whether this attempt ran (step 7) and the counts of the bounds (step 8, under `LOCK`), so the refusal for an
access not reported yet costs no more statements than the base's final refusal."""
STORE = (
    "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, triggered_by,"
    " device_id, logql, range_start, range_end, row_limit, direction, started_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def _operation(connection: Connection, device: UUID, request: Request) -> Operation:
    """Step 1 of the module docstring."""
    row = connection.execute(
        OPERATION,
        {
            "ended": list(ENDED),
            "id": request.operation_id,
            "session": request.session_id,
            "type": TYPE,
            "device": device,
        },
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    org, wg, task, session, owner, triggered_by, state, running = row
    return Operation(org, wg, task, session, owner, triggered_by, state, bool(running))


def released(connection: Connection, wg_id: UUID) -> bool:
    """The workgroup is released for production logs (`hub.logs_release`)."""
    return (
        connection.execute("SELECT 1 FROM hub.logs_release WHERE wg_id = %s AND enabled", (wg_id,)).fetchone()
        is not None
    )


def outside_anthropic(connection: Connection, task_id: UUID) -> bool:
    """A session of the task that has not ended runs outside Anthropic, on no known access, is resuming or holds an
    open claim of a start outside (`CLAIM_OPEN`): the shared `_OUTSIDE_ROW` of the admission's `GATE`; it stops at its
    first row."""
    values = {"task": task_id, "ended": list(ENDED), "resuming": RESUMING, "anthropic": list(ANTHROPIC)}
    return connection.execute(f"{_OUTSIDE_ROW} LIMIT 1", values).fetchone() is not None


Counts = tuple[int, int, int, int]


def _values(operation: Operation, request: Request, now: datetime) -> dict[str, Any]:
    """The parameters of the admission's statements."""
    return {
        "wg": operation.wg_id,
        "task": operation.task_id,
        "owner": operation.owner_id,
        "ended": list(ENDED),
        "resuming": RESUMING,
        "anthropic": list(ANTHROPIC),
        "operation": request.operation_id,
        "attempt": request.attempt,
        "stale": now - STALE,
        "window": now - WINDOW,
        "oldest": now - max(STALE, WINDOW),
    }


def gate(connection: Connection, values: dict[str, Any]) -> tuple[bool, bool]:
    """`GATE`: whether the workgroup is released, and whether a session of the task is outside."""
    released_, outside = cast(tuple[bool, bool], connection.execute(GATE, values).fetchone())
    return bool(released_), bool(outside)


def _bounds(found: Counts) -> None:
    """Step 8 of the module docstring, on counts read under `LOCK`."""
    open_all, open_owner, owner_minute, task_minute = (int(value) for value in found)
    if open_all >= MAX_OPEN:
        raise Refused("limit_exceeded", BUSY, retryable=True)
    if open_owner >= MAX_OPEN_OWNER:
        raise Refused("limit_exceeded", RUNNING)
    if owner_minute >= MAX_PER_MINUTE_OWNER or task_minute >= MAX_PER_MINUTE_TASK:
        raise Refused("limit_exceeded", TOO_MANY)


def _checked(
    connection: Connection,
    operation: Operation,
    request: Request,
    now: datetime,
    *,
    values: dict[str, Any],
    configured: bool,
) -> tuple[Query, Counts | None]:
    """Steps 2 to 7 of the module docstring: the query, and, when the only sessions against it are ones whose access is
    not known yet, the counts of step 8 read with them (`NOT_KNOWN_FACTS`; the caller refuses that retryable once step
    8 passed too)."""
    if operation.state not in OPEN_STATES:
        raise Refused("rights_denied", NOT_OPEN)
    if not operation.open:
        raise Refused("rights_denied", ENDED_TEXT)
    is_released, outside = gate(connection, values)
    if not is_released:
        raise Refused("rights_denied", NOT_RELEASED)
    not_known: Counts | None = None
    ran = False
    if outside:
        really, ran, *found = cast(tuple[Any, ...], connection.execute(NOT_KNOWN_FACTS, values).fetchone())
        if really:
            raise Refused("rights_denied", NOT_ANTHROPIC)
        not_known = cast(Counts, tuple(int(value) for value in found))
    if not configured:
        raise Refused("upstream_error", UNCONFIGURED)
    try:
        query = query_params.parse(request.params, now)
    except query_params.Invalid:
        raise Refused("params_invalid", INVALID) from None
    if not outside:
        ran = connection.execute(RAN, values).fetchone() is not None
    if ran:
        # retryable: the device's client sends an identical body once more after a broken reused connection
        # (`agent_runner.sync.http`), so a repeat must leave the operation its next attempt (a new number)
        raise Refused("upstream_error", REPEATED, retryable=True)
    return query, not_known


def _audit(
    connection: Connection,
    operation: Operation,
    operation_id: UUID,
    now: datetime,
    *,
    result: str,
    detail: dict[str, Any],
) -> None:
    actor = session_actor(connection, operation.session_id)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor.kind,
            actor_id=actor.id,
            on_behalf_of=actor.on_behalf_of,
            action="loki.read",
            result=result,
            org_id=operation.org_id,
            wg_id=operation.wg_id,
            task_id=operation.task_id,
            session_id=operation.session_id,
            target_kind="operation",
            target_id=str(operation_id),
            detail={"operation_id": str(operation_id), "owner_id": str(operation.owner_id), **detail},
        ),
    )


def admit(connection: Connection, device: UUID, request: Request, now: datetime, *, configured: bool) -> Admission:
    """Admit one attempt (module docstring) inside the caller's transaction; `Refused` (audited) or `HubError`."""
    operation = _operation(connection, device, request)
    # ADR-1882: the global audit lock first, as the registration of an operation holds it while it decides a review
    # child of another provider (`agent_hub.agents.review_child.decide` reads whether the task read production logs):
    # the two wait for each other, so a log query and such a child never both pass; the audit row below takes the same
    # lock again (it is re-entrant); every holder of `LOCK` - this admission and a production-log claim
    # (`agent_hub.loki.claims.claim`) - takes the audit lock first, so no deadlock arises
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    connection.execute(LOCK)
    try:
        values = _values(operation, request, now)
        query, not_known = _checked(connection, operation, request, now, values=values, configured=configured)
        _bounds(not_known if not_known is not None else cast(Counts, connection.execute(COUNTS, values).fetchone()))
        if not_known is not None:
            # only an access not reported yet, and nothing a report cannot change: the runner's next attempt asks again
            # (module docstring, step 4)
            raise Refused("rights_denied", NOT_KNOWN, retryable=True)
    except Refused as refused:
        _audit(
            connection,
            operation,
            request.operation_id,
            now,
            result="denied",
            detail={"attempt": request.attempt, "outcome": refused.code},
        )
        raise
    connection.execute(
        STORE,
        (
            request.operation_id,
            request.attempt,
            operation.org_id,
            operation.wg_id,
            operation.task_id,
            operation.session_id,
            operation.owner_id,
            operation.triggered_by,
            device,
            query.logql,
            query.start,
            query.end,
            query.limit,
            query.direction,
            now,
        ),
    )
    _audit(
        connection,
        operation,
        request.operation_id,
        now,
        result="ok",
        detail={
            "attempt": request.attempt,
            "outcome": "started",
            "range_start": _time(query.start),
            "range_end": _time(query.end),
            "range_seconds": query.seconds(),
            "limit": query.limit,
            "direction": query.direction,
            "logql_sha256": query.digest(),
        },
    )
    return Admission(request.operation_id, request.attempt, operation, query)


def finish(connection: Connection, admission: Admission, outcome: str, entries: int, now: datetime) -> None:
    """Record the outcome of an admitted attempt and audit it (module docstring); never a part of the result."""
    connection.execute(
        "UPDATE hub.log_query SET outcome = %s, entries = %s, finished_at = %s"
        " WHERE operation_id = %s AND attempt = %s",
        (outcome, entries, now, admission.operation_id, admission.attempt),
    )
    _audit(
        connection,
        admission.operation,
        admission.operation_id,
        now,
        result="ok" if outcome == "ok" else "failed",
        detail={"attempt": admission.attempt, "outcome": outcome, "entries": entries},
    )


def _time(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
