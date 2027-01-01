"""The hub's side of the laptop bridge (ADR-904 section 4, stages S4a and S4b; 03-api.md sections 4.1, 4.5 and 6.1).

The session's runner registers a host operation (`TYPES`) as usual (rights, profile, the class `run`) and, when it
executes it, asks the hub with the operation, its session, the attempt and the session's `wait_seconds`, and with its
first ask the whole parameters sealed by the device (kind `host.params`). The hub stores no content (owner decision
of 2026-12-12): the sealed `operation.params` event holds the parameters' stored form only (sizes and SHA-256 of a
standard input or a content, the command's program name), and the sealed parameters and the bridge's sealed answer pass
through the hub's memory only (`relay`), never a table. **Admission** (`admit`, one transaction) - the hub decides
every use, the device decides nothing (rule E-76):

1. the operation exists, is a host operation of that session and ran on the asking device - `404 not_found` otherwise;
2. a host operation runs at most once: a second attempt of an operation with a request is refused (`REPEATED`);
3. the operation is `accepted` or `executing`, its session has not ended and its task is not closed;
4. the task owner released the bridge to the task's workgroup (`hub.host_release`, `release`) - the bridge is a
   personal connection like the owner's own GitHub account (rule E-72 point 1B, ADR-904 decision 13);
5. the workgroup belongs to the owner's private organization and the owner is its only writer
   (`agent_hub.vault.store.owner_only`, decision 13; checked again whenever the bridge takes the request);
6. the session runs on an own device of that organization (decision 5: before package P7 of ADR-538 the runner of a
   platform device would see every command and output in plaintext);
7. the bridge is connected (`hub.host_bridge`: switched on, last poll at most `ONLINE` ago) - else `host_offline` at
   once with the time the bridge was last seen, unless the session asked to wait (`wait_seconds` 1-300): then the
   request waits that long for the bridge to come back, and no longer, and the owner gets the notification
   `host.waiting` - in the app and as a push notification, without any content (stage S4b);
8. at most `MAX_OPEN_OWNER` requests of the owner are open at once (`limit_exceeded`);
9. the device sent the sealed parameters of this operation (`PARAMS_KIND`, `_envelope_fits`) - else `upstream_error`
   (`NO_PARAMS`: a runner older than this rule).

A refused step 2 to 9 is `Refused` with the operation's error code and a sentence that names the remedy (E-05), audited
`host.use` with result `denied`. An admitted attempt is stored in `hub.host_request` without content, its sealed
parameters are held in `relay`, and it is audited `host.use` (outcome `started`). The bridge takes it with its next
poll (`poll`, which also marks the bridge seen; audited `host.use` with the outcome `taken`), which hands the sealed
parameters over with the request - only to a bridge that reads them (`relayed`; an older bridge, which would read the
stored form from the event, gets nothing and the request fails `outdated`; parameters the hub no longer holds after a
restart fail it `params_lost`) - and answers (`answer`): the sealed envelope of its result, held in `relay` until the
device's next ask takes it (`answer_lost` when a restart lost it; a row answered before the owner decision of
2026-12-12 still holds its answer in `sealed`, which `settle` delivers), or one of the reasons of `REASONS`, a closed
list that carries no content. A
request the bridge does not take by `take_by` fails `host_offline`, one it does not answer within `ANSWER` after it took
it fails `timeout` - when the device asks again (`settle`) and, also for a request the device abandoned, at every poll
of the bridge and every admission of the owner (`expire`), so an abandoned request never blocks the bridge or the
owner's limit: a command is never queued for later. The bridge takes a request only while its operation is open, its
session running and its task open (else `closed`) and its workgroup still passes steps 4 and 5 (else `released`).
Every end is audited `host.use` with the outcome and the duration - never a command, a path or an output.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import fullaccess
from agent_hub.audit.agents import session_actor
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto import event
from agent_hub.crypto.agent import ACCESS_FULL
from agent_hub.crypto.encoding import b64u_decode, format_time, require_keys
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.hostbridge.relay import RELAY
from agent_hub.notifications import rules
from agent_hub.notifications.rules import Notification
from agent_hub.vault.store import owner_only

Connection = psycopg.Connection[Any]
BROWSER_TYPES = (
    "host.browser.navigate",
    "host.browser.snapshot",
    "host.browser.click",
    "host.browser.type",
    "host.browser.evaluate",
    "host.browser.screenshot",
)
TYPES = ("host.exec", "host.file", "host.applescript", *BROWSER_TYPES)
"""The operations of the laptop bridge: S4a's `host.exec` and `host.file`, S4b's `host.applescript` and the owner's
Chrome (`host.browser.*`); the hub decides each the same way."""
OPEN_STATES = ("accepted", "executing")
ENDED = ("stopped", "failed")
ANSWER_KIND = "host.answer"
"""The kind in the header of the bridge's sealed answer (the event format of 04-crypto.md section 4.3; never stored)."""
PARAMS_KIND = "host.params"
"""The kind in the header of the device's sealed parameters (the same format; never stored)."""
NO_PARAMS = (
    "The session's device sent no sealed parameters for the laptop bridge (a runner older than the platform's rule"
    " that the hub stores no file contents); nothing ran."
)
ENVELOPE_KEYS = frozenset({"header", "ct", "sig"})
AEAD_TAG = 16
"""Bytes of the AES-GCM tag: the shortest ciphertext of a sealed answer."""
ONLINE = timedelta(seconds=60)
"""A switched-on bridge counts as connected this long after its last poll (it polls again within `routes.HOLD`)."""
TAKE = timedelta(seconds=30)
"""A request the connected bridge has not taken by then fails `host_offline` (never queued, ADR-904 section 4)."""
ANSWER = timedelta(seconds=900)
"""The longest a taken request waits for its answer, the hub's decision: the owner's question on the laptop (at most
185 s, `agent_platform.hostgate.CONFIRM_SECONDS` and its grace), the longest timeout of a command (600 s) and a margin
of 115 s for reading the parameters, sealing the result and the transport."""
MAX_WAIT_SECONDS = 300
"""The longest a session may wait for a bridge that is not connected (`wait_seconds`, ADR-904 section 4)."""
MAX_OPEN_OWNER = 4
"""Requests of one owner open at once (the bridge carries them out one after another)."""

NOT_OPEN = "The operation is no longer accepted, its session has ended or its task is closed; nothing ran."
REPEATED = (
    "A host operation runs at most once; this operation was already handed to the laptop bridge. Check its effect and"
    " request a new operation."
)
NOT_RELEASED = (
    "The task owner has not released the laptop bridge to this workgroup. The owner releases it with agent-platform"
    " host release --wg <workgroup id>; nothing ran."
)
NOT_OWNER_ONLY = (
    "The laptop bridge serves only workgroups of the owner's private organization in which the owner is the only"
    " writer (ADR-904 decision 13); nothing ran."
)
NOT_OWN_DEVICE = (
    "The laptop bridge serves only tasks that run on an own device of the owner's private organization (ADR-904"
    " decision 5: until the session content is sealed, a platform device would see every command); nothing ran."
)
OFFLINE = (
    "The owner's laptop bridge is not connected (last seen {seen}): the laptop is off, asleep or logged out, or the"
    " bridge is switched off. Nothing ran and nothing is queued; carry on with other work, or ask again with"
    " wait_seconds (at most 300) to wait for the laptop."
)
BUSY = (
    f"At most {MAX_OPEN_OWNER} operations of the owner's laptop bridge are open at once; wait for the open ones, then"
    " ask again."
)
REFUSED_TOOL = (
    "The laptop bridge refuses the credential tools of the laptop (the GitHub CLI, git push, the model's own CLI, ssh,"
    " security and the like, a best-effort list) and AppleScript that reaches the keychain or a hardware key: GitHub,"
    " model access and SSH to company hosts use the platform's operations; nothing ran."
)
NO_BROWSER = (
    "The owner's Chrome has no developer connection open for the laptop bridge on the laptop (a one-time setup of the"
    " owner, the agent tool's guide); nothing ran."
)
REASONS: Mapping[str, tuple[str, str]] = {
    "host_offline": (
        "host_offline",
        "The laptop bridge did not take the operation in time (the laptop went off, asleep or the bridge stopped);"
        " nothing ran and nothing is queued.",
    ),
    "timeout": (
        "timeout",
        "The laptop bridge took the operation but sent no answer in time; it may have run in part. Check its effect"
        " before asking again.",
    ),
    "off": (
        "host_offline",
        "The owner switched the laptop bridge off; an operation that had started on the laptop was stopped.",
    ),
    "released": ("rights_denied", NOT_RELEASED),
    "closed": ("rights_denied", NOT_OPEN),
    "denied": ("rights_denied", "The owner denied the operation on the laptop; nothing ran."),
    "refused_tool": ("rights_denied", REFUSED_TOOL),
    "unverified": (
        "rights_denied",
        "The laptop bridge could not verify the operation's parameters as this session's; nothing ran.",
    ),
    "invalid": (
        "params_invalid",
        "The laptop bridge refused the parameters: a working directory or path is absolute or starts with ~/, and"
        " the sizes stay within the limits of the operation; nothing ran.",
    ),
    "not_found": ("not_found", "The file or working directory does not exist on the laptop."),
    "no_permission": ("rights_denied", "The owner's account may not read or write that path on the laptop."),
    "too_large": ("size_exceeded", "The file is larger than host.file reads or writes at once."),
    "failed": (
        "upstream_error",
        "The laptop bridge could not carry out the operation (the program or the file could not be opened).",
    ),
    "hub_error": (
        "upstream_error",
        "The laptop bridge could not read the operation's parameters from the hub (no connection, a server error, the"
        " rate limit or a refused answer); nothing ran. Ask again.",
    ),
    "no_browser": ("upstream_error", NO_BROWSER),
    "params_lost": (
        "upstream_error",
        "The hub restarted before the laptop bridge took the operation; it holds the parameters only in memory and"
        " lost them. Nothing ran; ask again.",
    ),
    "answer_lost": (
        "upstream_error",
        "The laptop bridge answered, but the hub restarted before the answer reached this device; it holds an answer"
        " only in memory. The operation ran: check its effect before asking again.",
    ),
    "outdated": (
        "upstream_error",
        "The owner's laptop bridge is older than the platform's rule that the hub stores no file contents and cannot"
        " take the operation's parameters; the owner updates the agent tool. Nothing ran.",
    ),
}
"""The bridge's and the hub's reasons of a request that ended without a result: the operation's code and sentence. The
bridge names only the reason (`BRIDGE_REASONS`), so no text of the laptop passes the hub."""
BRIDGE_REASONS = frozenset(
    {
        "denied",
        "refused_tool",
        "unverified",
        "invalid",
        "not_found",
        "no_permission",
        "too_large",
        "failed",
        "hub_error",
        "no_browser",
    }
)
LOCK = "SELECT pg_advisory_xact_lock(hashtext('hub.host.' || %s::text))"


class Refused(Exception):
    """An admission the hub refuses: the operation's error code and the sentence."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Request:
    """What the device asks: the operation, its session, the attempt (1-4), the session's `wait_seconds` and, with
    the first ask, the sealed parameters (`PARAMS_KIND`; held in `relay` only)."""

    operation_id: UUID
    session_id: UUID
    attempt: int
    wait_seconds: int
    params: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Operation:
    """The registered host operation behind a request, with its task, session and device."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    owner_id: UUID
    type: str
    state: str
    open: bool
    own_device: bool


@dataclass(frozen=True)
class Bridge:
    """The owner's switch and presence (`hub.host_bridge`)."""

    agent_id: UUID
    enabled: bool
    seen_at: datetime | None

    def online(self, now: datetime) -> bool:
        return self.enabled and self.seen_at is not None and now - self.seen_at <= ONLINE


@dataclass(frozen=True)
class Stored:
    """One row of `hub.host_request`."""

    operation_id: UUID
    attempt: int
    type: str
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    device_id: UUID
    owner_id: UUID
    agent_id: UUID | None
    state: str
    outcome: str | None
    answer: dict[str, Any] | None
    """`sealed`: the answer of a row answered before the owner decision of 2026-12-12 (E-66 keeps it); NULL since."""
    created_at: datetime
    take_by: datetime
    taken_at: datetime | None


OPERATION = (
    "SELECT o.org_id, o.wg_id, o.task_id, o.session_id, t.owner_id, o.type, o.state,"
    " s.ended_at IS NULL AND s.state <> ALL(%(ended)s) AND t.state <> 'closed',"
    " d.kind = 'org' AND d.owner_org = o.org_id"
    " FROM hub.operation o JOIN hub.task t ON t.id = o.task_id JOIN hub.session s ON s.id = o.session_id"
    " JOIN hub.device d ON d.id = o.device_id"
    " WHERE o.id = %(id)s AND o.session_id = %(session)s AND o.type = ANY(%(types)s) AND o.device_id = %(device)s"
)
COLUMNS = (
    "operation_id, attempt, type, org_id, wg_id, task_id, session_id, device_id, owner_id, agent_id, state, outcome,"
    " sealed, created_at, take_by, taken_at"
)
STORE = (
    "INSERT INTO hub.host_request (operation_id, attempt, type, org_id, wg_id, task_id, session_id, device_id,"
    " owner_id, state, created_at, take_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'waiting', %s, %s)"
)


def failed(code: str, message: str) -> dict[str, Any]:
    """The answer of a request that ended without a result."""
    return {"outcome": "failed", "code": code, "message": message}


def _operation(connection: Connection, device: UUID, request: Request) -> Operation:
    """Step 1 of the module docstring."""
    row = connection.execute(
        OPERATION,
        {
            "ended": list(ENDED),
            "id": request.operation_id,
            "session": request.session_id,
            "types": list(TYPES),
            "device": device,
        },
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    org, wg, task, session, owner, op_type, state, running, own = row
    return Operation(org, wg, task, session, owner, op_type, state, bool(running), bool(own))


def bridge(connection: Connection, user: UUID, *, lock: bool = False) -> Bridge | None:
    """The user's bridge row, or None when the user never switched it on."""
    row = connection.execute(
        "SELECT agent_id, enabled, seen_at FROM hub.host_bridge WHERE user_id = %s" + (" FOR UPDATE" if lock else ""),
        (user,),
    ).fetchone()
    return None if row is None else Bridge(row[0], bool(row[1]), row[2])


def released(connection: Connection, user: UUID, wg: UUID) -> bool:
    """The user released the bridge to the workgroup (`hub.host_release`)."""
    found = connection.execute(
        "SELECT 1 FROM hub.host_release WHERE user_id = %s AND wg_id = %s AND enabled", (user, wg)
    ).fetchone()
    return found is not None


def serves(connection: Connection, user: UUID, wg: UUID) -> bool:
    """Steps 4 and 5 of the module docstring: released, and the owner alone writes the private workgroup."""
    return released(connection, user, wg) and owner_only(connection, wg, user)


PERSONAL_ONLY = {"reason": "personal_agent_only"}


def personal(connection: Connection, user: UUID, agent: UUID) -> bool | None:
    """Whether the agent is the user's personal agent tool - an agent paired to no platform session
    (`hub.agent.session_id` null); None for an agent that is not the user's."""
    row = connection.execute(
        "SELECT session_id IS NULL FROM hub.agent WHERE id = %s AND user_id = %s", (agent, user)
    ).fetchone()
    return None if row is None else row[0] is True


def require_personal(connection: Connection, user: UUID, agent: UUID) -> None:
    """The agent is the user's personal agent tool, else `403 forbidden` with `personal_agent_only` (`routes` module
    docstring)."""
    if personal(connection, user, agent) is not True:
        raise HubError("forbidden", detail=PERSONAL_ONLY)


def require_owners(connection: Connection, user: UUID, agent: UUID) -> bool:
    """The agent may set the user's bridge: the user's personal agent tool (True), or the user's hosted orchestrator,
    which has full access (False: the caller completes the act with `agent_hub.agents.ownact.acted` after its writes,
    ADR-5429). Every other agent paired to a session is `403 forbidden` with `personal_agent_only`, before anything is
    written."""
    found = personal(connection, user, agent)
    if found is None or (not found and fullaccess.kind_of(connection, agent) != ACCESS_FULL):
        raise HubError("forbidden", detail=PERSONAL_ONLY)
    return found


def _seen(found: Bridge | None) -> str:
    return "never" if found is None or found.seen_at is None else format_time(found.seen_at)


def _audit(
    connection: Connection,
    *,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    operation_id: UUID,
    now: datetime,
    result: str,
    detail: dict[str, Any],
    agent: tuple[UUID, UUID] | None = None,
) -> None:
    """One `host.use` row: as the session's actor, or as the owner's agent (`agent` = (user, agent)) for what the
    bridge did."""
    if agent is None:
        actor = session_actor(connection, session)
        who: dict[str, Any] = {"actor_kind": actor.kind, "actor_id": actor.id, "on_behalf_of": actor.on_behalf_of}
    else:
        who = {"actor_kind": "user", "actor_id": agent[0], "agent_id": agent[1]}
    append_audit(
        connection,
        AuditRow(
            at=now,
            action="host.use",
            result=result,
            org_id=org,
            wg_id=wg,
            task_id=task,
            session_id=session,
            target_kind="operation",
            target_id=str(operation_id),
            detail={"operation_id": str(operation_id), **detail},
            **who,
        ),
    )


def _checked(connection: Connection, operation: Operation, request: Request, now: datetime) -> None:
    """Steps 3 to 8 of the module docstring (the caller holds the owner's lock)."""
    if operation.state not in OPEN_STATES or not operation.open:
        raise Refused("rights_denied", NOT_OPEN)
    if not released(connection, operation.owner_id, operation.wg_id):
        raise Refused("rights_denied", NOT_RELEASED)
    if not owner_only(connection, operation.wg_id, operation.owner_id):
        raise Refused("rights_denied", NOT_OWNER_ONLY)
    if not operation.own_device:
        raise Refused("rights_denied", NOT_OWN_DEVICE)
    found = bridge(connection, operation.owner_id)
    if request.wait_seconds == 0 and (found is None or not found.online(now)):
        raise Refused("host_offline", OFFLINE.format(seen=_seen(found)))
    expire(connection, operation.owner_id, now)
    [(open_now,)] = connection.execute(
        "SELECT count(*) FROM hub.host_request WHERE owner_id = %s AND finished_at IS NULL", (operation.owner_id,)
    ).fetchall()
    if int(open_now) >= MAX_OPEN_OWNER:
        raise Refused("limit_exceeded", BUSY)
    if request.params is None or not _envelope_fits(operation, request.operation_id, request.params, PARAMS_KIND):
        raise Refused("upstream_error", NO_PARAMS)


def admit(connection: Connection, device: UUID, request: Request, now: datetime) -> list[Notification]:
    """Admit one attempt (module docstring) inside the caller's transaction; a repeat of an admitted attempt changes
    nothing. `Refused` (audited) or `HubError`. An admitted attempt that waits for a bridge that is not connected
    (`wait_seconds`) notifies the owner - "a session wants your laptop" (`rules.host_waiting_rule`, ADR-904 section 4):
    the rows to send after the commit."""
    operation = _operation(connection, device, request)
    connection.execute(LOCK, (operation.owner_id,))
    attempts = [
        int(row[0])
        for row in connection.execute(
            "SELECT attempt FROM hub.host_request WHERE operation_id = %s", (request.operation_id,)
        ).fetchall()
    ]
    if request.attempt in attempts:
        return []
    try:
        if attempts:
            raise Refused("rights_denied", REPEATED)
        _checked(connection, operation, request, now)
    except Refused as refused:
        _audit(
            connection,
            org=operation.org_id,
            wg=operation.wg_id,
            task=operation.task_id,
            session=operation.session_id,
            operation_id=request.operation_id,
            now=now,
            result="denied",
            detail={"attempt": request.attempt, "type": operation.type, "outcome": refused.code},
        )
        raise
    take_by = now + max(TAKE, timedelta(seconds=request.wait_seconds))
    connection.execute(
        STORE,
        (
            request.operation_id,
            request.attempt,
            operation.type,
            operation.org_id,
            operation.wg_id,
            operation.task_id,
            operation.session_id,
            device,
            operation.owner_id,
            now,
            take_by,
        ),
    )
    RELAY.put_params((request.operation_id, request.attempt), cast(Mapping[str, Any], request.params), now)
    _audit(
        connection,
        org=operation.org_id,
        wg=operation.wg_id,
        task=operation.task_id,
        session=operation.session_id,
        operation_id=request.operation_id,
        now=now,
        result="ok",
        detail={"attempt": request.attempt, "type": operation.type, "outcome": "started"},
    )
    found = bridge(connection, operation.owner_id)
    if found is not None and found.online(now):
        return []
    return rules.host_waiting_rule(
        connection,
        operation.owner_id,
        org=operation.org_id,
        wg=operation.wg_id,
        task=operation.task_id,
        operation=request.operation_id,
        now=now,
    )


def _stored(row: Any) -> Stored:
    return Stored(*row)


def _row(connection: Connection, operation_id: UUID, attempt: int, *, owner: UUID | None = None) -> Stored | None:
    where = "operation_id = %s AND attempt = %s" + ("" if owner is None else " AND owner_id = %s")
    values: tuple[Any, ...] = (operation_id, attempt) if owner is None else (operation_id, attempt, owner)
    row = connection.execute(f"SELECT {COLUMNS} FROM hub.host_request WHERE {where} FOR UPDATE", values).fetchone()
    return None if row is None else _stored(row)


def finish(
    connection: Connection,
    found: Stored,
    outcome: str,
    now: datetime,
    *,
    agent: tuple[UUID, UUID] | None = None,
) -> None:
    """End a request with `outcome` (`ok`, its answer then in `relay`, or a key of `REASONS`, which drops what `relay`
    held of it) and audit it with its duration. The row keeps no content: `sealed` is no longer written (the hub
    stores no file contents, owner decision of 2026-12-12; rows written before keep theirs, E-66)."""
    connection.execute(
        "UPDATE hub.host_request SET state = %s, outcome = %s, finished_at = %s"
        " WHERE operation_id = %s AND attempt = %s",
        ("answered" if outcome == "ok" else "failed", outcome, now, found.operation_id, found.attempt),
    )
    if outcome != "ok":
        RELAY.drop((found.operation_id, found.attempt))
    duration = max(0, int((now - found.created_at).total_seconds() * 1000))
    _audit(
        connection,
        org=found.org_id,
        wg=found.wg_id,
        task=found.task_id,
        session=found.session_id,
        operation_id=found.operation_id,
        now=now,
        result="ok" if outcome == "ok" else "failed",
        detail={"attempt": found.attempt, "type": found.type, "outcome": outcome, "duration_ms": duration},
        agent=agent,
    )


def expire(connection: Connection, owner: UUID, now: datetime, *, agent: tuple[UUID, UUID] | None = None) -> int:
    """End every open request of the owner whose time ran out, also one the asking device abandoned: not taken by
    `take_by` (`host_offline`), taken and not answered within `ANSWER` (`timeout`); each audited. How many ended."""
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.host_request WHERE owner_id = %s AND finished_at IS NULL"
        " AND ((state = 'waiting' AND take_by < %s) OR (state = 'taken' AND taken_at < %s))"
        " ORDER BY created_at, operation_id FOR UPDATE SKIP LOCKED",
        (owner, now, now - ANSWER),
    ).fetchall()
    for row in rows:
        found = _stored(row)
        finish(connection, found, "host_offline" if found.state == "waiting" else "timeout", now, agent=agent)
    return len(rows)


def _still_open(connection: Connection, found: Stored) -> bool:
    """Step 3 of the module docstring again, when the bridge would take the request: the operation is still open, its
    session running and its task open."""
    row = connection.execute(
        "SELECT 1 FROM hub.operation o JOIN hub.session s ON s.id = o.session_id JOIN hub.task t ON t.id = o.task_id"
        " WHERE o.id = %s AND o.state = ANY(%s) AND s.ended_at IS NULL AND s.state <> ALL(%s) AND t.state <> 'closed'",
        (found.operation_id, list(OPEN_STATES), list(ENDED)),
    ).fetchone()
    return row is not None


def settle(connection: Connection, request: Request, now: datetime) -> dict[str, Any] | None:
    """The answer of an admitted request when it ended - its sealed answer or its failure; a request past `take_by`
    or past `ANSWER` is ended here first - else None (still waiting or taken). The sealed answer comes from `relay`;
    a row answered before the owner decision of 2026-12-12 holds it in `sealed` (`Stored.answer`, kept by E-66 and
    only read, never written for a new row), so a request answered before the change and asked after gets it."""
    found = cast(Stored, _row(connection, request.operation_id, request.attempt))  # `admit` ran: the row exists
    if found.state == "waiting" and now > found.take_by:
        finish(connection, found, "host_offline", now)
        return failed(*REASONS["host_offline"])
    if found.state == "taken" and now > cast(datetime, found.taken_at) + ANSWER:
        finish(connection, found, "timeout", now)
        return failed(*REASONS["timeout"])
    if found.state == "answered":
        sealed = RELAY.take_answer((found.operation_id, found.attempt)) or found.answer
        return failed(*REASONS["answer_lost"]) if sealed is None else {"outcome": "ok", "answer": sealed}
    if found.state == "failed":
        return failed(*REASONS[cast(str, found.outcome)])
    return None


def _described(found: Stored) -> dict[str, Any]:
    return {
        "operation_id": str(found.operation_id),
        "attempt": found.attempt,
        "type": found.type,
        "org_id": str(found.org_id),
        "wg_id": str(found.wg_id),
        "task_id": str(found.task_id),
        "session_id": str(found.session_id),
        "device_id": str(found.device_id),
        "created_at": format_time(found.created_at),
    }


def poll(connection: Connection, user: UUID, agent: UUID, now: datetime, *, relayed: bool = True) -> dict[str, Any]:
    """One look of the bridge: marks it seen, ends the user's requests whose time ran out (`expire`) and takes the
    oldest waiting request of its user, if any, with its sealed parameters (`params`, taken from `relay`). A request
    whose operation is no longer open, whose session ended or whose task closed fails `closed`, one whose workgroup no
    longer passes steps 4 and 5 fails `released`, one the bridge cannot take the parameters for (`relayed` false: an
    older bridge) fails `outdated`, one whose parameters the hub no longer holds fails `params_lost` - each audited,
    none handed over. `enabled` false: the bridge is switched off (the agent tool stops). The parameters stay in `relay`
    until the caller's transaction committed and it calls `handed`: a poll whose writes roll back leaves them for the
    next poll, which takes the still waiting request."""
    found = bridge(connection, user, lock=True)
    if found is None or not found.enabled:
        return {"enabled": False, "request": None}
    connection.execute("UPDATE hub.host_bridge SET seen_at = %s, agent_id = %s WHERE user_id = %s", (now, agent, user))
    expire(connection, user, now, agent=(user, agent))
    while True:
        row = connection.execute(
            f"SELECT {COLUMNS} FROM hub.host_request WHERE owner_id = %s AND state = 'waiting'"
            " ORDER BY created_at, operation_id LIMIT 1 FOR UPDATE SKIP LOCKED",
            (user,),
        ).fetchone()
        if row is None:
            return {"enabled": True, "request": None}
        waiting = _stored(row)
        params = None
        if not _still_open(connection, waiting):
            finish(connection, waiting, "closed", now, agent=(user, agent))
        elif not serves(connection, user, waiting.wg_id):
            finish(connection, waiting, "released", now, agent=(user, agent))
        elif not relayed:
            finish(connection, waiting, "outdated", now, agent=(user, agent))
        else:
            # only looked at: taken from `relay` once this transaction committed (`handed`)
            params = RELAY.peek_params((waiting.operation_id, waiting.attempt))
            if params is not None:
                break
            finish(connection, waiting, "params_lost", now, agent=(user, agent))
    connection.execute(
        "UPDATE hub.host_request SET state = 'taken', taken_at = %s, agent_id = %s"
        " WHERE operation_id = %s AND attempt = %s",
        (now, agent, waiting.operation_id, waiting.attempt),
    )
    _audit(
        connection,
        org=waiting.org_id,
        wg=waiting.wg_id,
        task=waiting.task_id,
        session=waiting.session_id,
        operation_id=waiting.operation_id,
        now=now,
        result="ok",
        detail={"attempt": waiting.attempt, "type": waiting.type, "outcome": "taken"},
        agent=(user, agent),
    )
    return {"enabled": True, "request": {**_described(waiting), "params": params}}


def handed(found: Mapping[str, Any]) -> None:
    """After the transaction of `poll` committed: the request it took leaves `relay` with its parameters."""
    request = found.get("request")
    if request is not None:
        RELAY.take_params((UUID(request["operation_id"]), int(request["attempt"])))


def _envelope_fits(
    found: Stored | Operation, operation_id: UUID, sealed: Mapping[str, Any], kind: str = ANSWER_KIND
) -> bool:
    """`sealed` is a sealed envelope of `kind` for this request, as `contracts/api/me-host-answer.request.json` (the
    bridge's answer) and `contracts/api/device-host-request.request.json` (the device's parameters) describe it (Review
    2 of #998, defect 9): exactly `header`, `ct` and `sig`; an event header (E1, E2); `ct` strict base64url of 16 bytes
    to 256 KiB (E8); `sig` strict base64url of 64 bytes; and the header names this request. Content-free: the receiver
    verifies the signature and opens it."""
    try:
        envelope = require_keys(dict(sealed), ENVELOPE_KEYS)
        header = event.check_header(envelope["header"])
        ct = b64u_decode(envelope["ct"])
        b64u_decode(envelope["sig"], 64)
    except CryptoError:
        return False
    if not AEAD_TAG <= len(ct) <= event.MAX_CT_BYTES:
        return False
    expected = {
        "kind": kind,
        "scope": "wg",
        "scope_id": str(found.wg_id),
        "org": str(found.org_id),
        "task": str(found.task_id),
        "session": str(found.session_id),
        "ref": str(operation_id),
    }
    return all(header.get(name) == value for name, value in expected.items())


def answer(
    connection: Connection,
    user: UUID,
    agent: UUID,
    operation_id: UUID,
    attempt: int,
    *,
    sealed: Mapping[str, Any] | None,
    reason: str | None,
    now: datetime,
) -> dict[str, Any]:
    """The bridge's answer to a request it took: the sealed envelope (`sealed`) or a reason of `BRIDGE_REASONS`.
    `recorded` false for a request that ended meanwhile or that another agent took; `404 not_found` for an unknown one;
    `400 request_invalid` for an envelope of another request."""
    found = _row(connection, operation_id, attempt, owner=user)
    if found is None:
        raise HubError("not_found")
    if found.state != "taken" or found.agent_id != agent:
        return {"recorded": False}
    if sealed is not None:
        if not _envelope_fits(found, found.operation_id, sealed):
            raise HubError("request_invalid", detail={"pointers": ["/answer/header"]})
        # the answer is content: held in memory until the device takes it, never in the row (`relay`)
        finish(connection, found, "ok", now, agent=(user, agent))
        RELAY.put_answer((found.operation_id, found.attempt), sealed, now)
    else:
        finish(connection, found, cast(str, reason), now, agent=(user, agent))
    return {"recorded": True}


def switch(connection: Connection, user: UUID, agent: UUID, enabled: bool, now: datetime) -> dict[str, Any]:
    """`agent-platform host on|off`: switch the user's bridge; off ends every open request of the user at once
    (`off`). Audited `host.switch`."""
    connection.execute(
        "INSERT INTO hub.host_bridge (user_id, agent_id, enabled, switched_at, seen_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET agent_id = EXCLUDED.agent_id, enabled = EXCLUDED.enabled,"
        " switched_at = EXCLUDED.switched_at, seen_at = COALESCE(EXCLUDED.seen_at, hub.host_bridge.seen_at)",
        (user, agent, enabled, now, now if enabled else None),
    )
    if not enabled:
        rows = connection.execute(
            f"SELECT {COLUMNS} FROM hub.host_request WHERE owner_id = %s AND finished_at IS NULL"
            " ORDER BY created_at FOR UPDATE",
            (user,),
        ).fetchall()
        for row in rows:
            finish(connection, _stored(row), "off", now, agent=(user, agent))
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            agent_id=agent,
            action="host.switch",
            result="ok",
            target_kind="user",
            target_id=str(user),
            detail={"enabled": enabled},
        ),
    )
    return view(connection, user, now)


def set_release(connection: Connection, user: UUID, wg: UUID, enabled: bool, now: datetime) -> dict[str, Any]:
    """The owner releases the bridge to a workgroup or takes it back (step 4; decision 13 at the release:
    `403 forbidden` with reason `not_owner_only`). Audited `host.release`; the row stays (E-66)."""
    if enabled and not owner_only(connection, wg, user):
        raise HubError("forbidden", detail={"reason": "not_owner_only"})
    [(org,)] = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg,)).fetchall()
    connection.execute(
        "INSERT INTO hub.host_release (user_id, wg_id, org_id, enabled, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (user_id, wg_id) DO UPDATE SET enabled = EXCLUDED.enabled, set_at = EXCLUDED.set_at",
        (user, wg, org, enabled, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="host.release",
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="workgroup",
            target_id=str(wg),
            detail={"enabled": enabled},
        ),
    )
    return {"wg_id": str(wg), "enabled": enabled, "set_at": format_time(now)}


def view(connection: Connection, user: UUID, now: datetime) -> dict[str, Any]:
    """The user's bridge as the hub holds it: the switch, the last poll, whether it counts as connected and the
    releases, newest first."""
    found = bridge(connection, user)
    releases = connection.execute(
        "SELECT wg_id, org_id, enabled, set_at FROM hub.host_release WHERE user_id = %s ORDER BY set_at DESC, wg_id",
        (user,),
    ).fetchall()
    return {
        "enabled": found is not None and found.enabled,
        "seen_at": None if found is None or found.seen_at is None else format_time(found.seen_at),
        "online": found is not None and found.online(now),
        "releases": [
            {"wg_id": str(wg), "org_id": str(org), "enabled": bool(on), "set_at": format_time(at)}
            for wg, org, on, at in releases
        ],
    }
