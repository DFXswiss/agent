"""The main orchestrator on platform hardware (ADR-082 sections 6 and 9.6-9.9, 11-agent-access.md section 11).

A running main session of the user becomes one of the user's orchestrators (ADR-432: next to the user's other
agents, none is replaced). The flow at the hub:

1. **Request** (`request`, `POST /v1/sessions/{id}/orchestrator`): only the task owner, by their browser session or
   their agent with full access (ADR-5003: with an identity of its own; the agent of a session and a device are refused
   `403 forbidden`, and its request needs a device that reads its signature, `409 peer_outdated`; another reader of
   the session gets `403 forbidden`, a session the user cannot read `404 not_found`) for a session that
   `allowed` admits, else
   `409 orchestrator_unavailable` with `detail.reason`. The hub records the time on the session
   (`session.orchestrator_at`, audit `session.orchestrator`) and hints the session's device (`session.orchestrator`).
2. **Keys** (`register`, `POST /v1/device/orchestrator-pairings`): the runner of the session registers the keys the
   session drew in its VM as an ordinary open pairing (`hub.agent`) bound to the session, its device and - through
   the session - its task owner, with `device_sig`, the device's signature over the fingerprint
   (`orchestrator_key_text`), which the hub checks under the device's registered key. A new registration replaces an
   open pairing of the same session; a confirmed or active one is `409 id_conflict`.
3. **Approval**: the browser shows the pairing (`view`, `GET /v1/sessions/{id}/orchestrator`), checks `device_sig`
   and the keys against `fp`, runs the login ceremony tagged with the pairing and confirms with `POST /v1/me/agents`
   exactly like every pairing (`store.confirm` calls `check_confirm`: only the task owner, only while the session is
   still allowed; like every confirmation it revokes no other agent of the user). The owner's agent with full access
   does the same checks and confirms with its own key; the session's agent then ends with it (ADR-5003).
4. **Handover** (`store_handover`, `POST /v1/agent-pairings/{id}/orchestrator-handover`): who confirmed the pairing
   stores the handover sealed to the session's key with their signature over it (`orchestrator_handover_text`), checked
   here under the owner's registered identity, or under the key of the agent that confirmed (`confirmed_by`); the
   device is hinted and fetches it (`device_view`,
   `GET /v1/device/sessions/{id}/orchestrator`); the runner checks the signature under the key of
   the same signer from its verified log before it passes the handover into the VM. The tool in the VM claims as a
   remote agent does.
5. **End** (`end_session`, called by every session transition into `stopped`, `failed` or `suspended` - a suspended
   VM holds no keys -, in its transaction): every confirmed or active orchestrator of the session is revoked
   (`session_ended`), an open pairing of it is deleted - except the hosted orchestrator's main session that ended by
   itself, which parks its active orchestrator for the next main session of its task (step 7). `revoke_unfit`
   does the same when the session stops fitting while it runs: another user joins the private organization
   (`orgs.append`) or the device is decertified (`platform.log`).
6. **The claim in the VM** (`report_claim`, the outbox item `orchestrator_claim`, ADR-320 section 4): the session's
   device reports what it measured of the active orchestrator's claim in the session's VM. `claimed` and `missing`
   (the device keeps its state) are stored on the agent (`vm_claim`); while it is `missing` the hub orders the restore
   of the kept state into the session's VM (`pending`, step `restore`) and the hosted orchestrator's status is
   `connecting`, not `running` (`hosted.status`). Not claimed and nothing kept is `lost`: nothing can bring that claim
   back without the person, so the agent is revoked (`session_ended`) and the page "Orchestrator" connects the session
   anew (ADR-082 section 9.9). So is a claim still `missing` `RESTORE_BOUND_SECONDS` after its first report while the
   session runs: the hub bounds a restore that keeps failing (`report_claim`, `expire_restores`); a pause counts
   nothing, its resume starts the bound anew (`resumed`). The device view names the stored claim
   (`device_view`, `pairing.claim`).
7. **Takeover by the next main session** (the owner's decision of 2026-12-22, ADR-940 section 7 amendment): when the
   main session of a hosted orchestrator's task ends by itself (`stopped` or `failed`, not a person's stop, not a
   closed task: `hosted.parks`), its active orchestrator is not revoked but parked (`end_session(park=True)`,
   `_park`): it stays `active` with its claim `missing`, and the device keeps the state it sealed under the owner's
   credential key. The next main session of the same task and owner that runs on that device takes it over
   (`take_over`, at its first `working`/`idle`): the agent is rebound to it, and the restore of step 6 puts the state
   into its VM - without a new browser approval, as a VM switch does. Never another task or owner, never a revoked
   or replaced pairing, never one the owner paired anew (`drop_parked` at the registration of new keys), never on
   another device (its state is not there: the orchestrator stays parked for a later main session on its device),
   never after its task was closed or a person stopped a main session of it, also one on another device
   (`drop_parked_of_tasks_sent`); a parked one nobody takes over within `TAKEOVER_BOUND_SECONDS` is revoked
   (`expire_restores`). Every placement of the task's next main session prefers the device that keeps the state
   (`parked_device`, `agent_hub.scheduler.load.preference`). A pairing revoked in any way (by the owner, a person's
   stop, the task's close, a new pairing) is listed to its device once its session runs or has ended (`pending`, step
   `revoked`), so the device deletes the kept state at its next reconcile. Each step is audited `agent.takeover`
   (`parked`, `taken`, `dropped`).

`allowed` (ADR-082 section 9.6): a main session (`not_main`) of a task in the owner's private organization - private,
created by the owner and with no other active user member (`not_private`), of a task that is no analysis
(`analysis`, ADR-097 section 2: the orchestrator would hold the user's full agent access) and not pinned to the third
agent program (`program`, ADR-1027 section 13: the orchestrator's MCP server is wired for the first and the second
program, `combinations.FULL_PROGRAMS`; the second one by the owner's decision of 2026-12-14, its guest configuration
carries the server, `agent_guest.codex_runtime.config_text`) - on an active platform device
(`not_platform`), in a state in which its VM runs, `working` or `idle` (`not_running`). Registering keys also needs
a request the session has not answered yet (`not_requested`); the same keys registered again after their pairing
expired unconfirmed open it anew, a pairing confirmed but not claimed by its deadline no longer holds the session.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import psycopg.errors

from agent_hub.agents import combinations, store
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.db.kept import Read
from agent_hub.device.features import LOG_AGENT_CHAIN, announced
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions import taskstate
from agent_hub.stream.publish import hint as publish_hint

Connection = psycopg.Connection[Any]

RUNNING = frozenset({"working", "idle"})
"""Session states in which the session's VM runs and can draw the keys."""
UNAVAILABLE = "orchestrator_unavailable"
REASONS = ("not_main", "analysis", "program", "not_private", "not_platform", "not_running", "not_requested")
HINT = "session.orchestrator"
_SERVED = ", ".join(f"'{program}'" for program in sorted(combinations.FULL_PROGRAMS))
"""The programs whose sessions may become the main orchestrator, as an SQL list of the module's own constants."""
_FACT_COLUMNS = (
    "s.id, s.owner_id, s.org_id, s.wg_id, s.task_id, s.device_id, s.depth, s.state, s.orchestrator_at,"
    " o.private AND o.created_by = s.owner_id AND NOT EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = s.org_id AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id <> s.owner_id),"
    " COALESCE(d.kind = 'platform' AND d.state = 'active', false),"
    " EXISTS (SELECT 1 FROM hub.task t WHERE t.id = s.task_id AND t.analysis IS NOT NULL),"
    " EXISTS (SELECT 1 FROM hub.task_combination c WHERE c.task_id = s.task_id"
    f" AND c.agent_program NOT IN ({_SERVED}))"
)
_FACT_TABLES = "hub.session s JOIN hub.org o ON o.id = s.org_id LEFT JOIN hub.device d ON d.id = s.device_id"
_FACTS = f"SELECT {_FACT_COLUMNS} FROM {_FACT_TABLES} WHERE s.id = %s"
_FACTS_OF = f"SELECT {_FACT_COLUMNS} FROM {_FACT_TABLES} WHERE s.id = ANY(%s::uuid[])"
_PAIRING_COLUMNS = (
    "id, kem_pub, sig_pub, state, expires_at, device_sig, handover_ct, handover_sig, created_at, vm_claim"
)
_PAIRING = f"SELECT {_PAIRING_COLUMNS} FROM hub.agent WHERE session_id = %s ORDER BY created_at DESC, id DESC LIMIT 1"
_NEWEST_COLUMNS = ", ".join(f"a.{name}" for name in _PAIRING_COLUMNS.split(", "))
_FACTS_AND_NEWEST = (
    f"SELECT {_FACT_COLUMNS}, {_NEWEST_COLUMNS} FROM {_FACT_TABLES} LEFT JOIN LATERAL"
    f" (SELECT {_PAIRING_COLUMNS} FROM hub.agent WHERE session_id = s.id ORDER BY created_at DESC, id DESC LIMIT 1) a"
    " ON true WHERE s.id = ANY(%s::uuid[])"
)
"""`_FACTS` and `_PAIRING` of many sessions in one statement (`_facts_and_newest`)."""
CLAIMED = "claimed"
MISSING = "missing"
LOST = "lost"
"""`hub.agent.vm_claim` (ADR-320 section 4): what the session's device last measured of the claim in the session's VM -
`claimed` (the guest serves the orchestrator), `missing` (not claimed in the VM, and the device keeps its state for a
restore) or `lost` (not claimed, and no state to restore: the agent is revoked); NULL while nothing was reported."""
RESTORE_BOUND_SECONDS = 1800
"""How long the hub orders the restore of a claim that stays `missing` (ADR-320 section 4): counted only while the hub
orders it, that is while the session runs (`RUNNING`, as `pending`), from the later of the hub's time of the first
`missing` report without a `claimed` one between and the time the session last came back into `RUNNING` (both kept in
`vm_claim_missing_since`, `resumed`). A paused session (credit, quota, idle suspend) is never revoked by the bound,
since no restore is ordered and the device keeps the state; after its resume a further full bound applies. A restore
that has not
succeeded by then never will without the person (a guest that keeps refusing the state, a device that keeps failing
it): the claim becomes `lost` and the agent is revoked (`report_claim` at the next report, else the job
`agents.restore_bound`), so the page "Orchestrator" connects the session anew instead of waiting forever. The hub
decides this bound, never the device (KONZEPT E-76)."""


@dataclass(frozen=True)
class SessionFacts:
    """What decides whether a session may become the main orchestrator."""

    id: UUID
    owner: UUID
    org: UUID
    wg: UUID
    task: UUID
    device: UUID | None
    depth: int
    state: str
    requested_at: datetime | None
    private: bool
    platform: bool
    analysis: bool = False
    """The session belongs to an analysis task (ADR-097 section 2): it never becomes the main orchestrator."""
    program: bool = False
    """The session's task is pinned to the third agent program (ADR-1027 section 13, outside
    `combinations.FULL_PROGRAMS`): it never becomes the main orchestrator."""


def facts(connection: Connection, session_id: UUID, *, lock: bool = False) -> SessionFacts:
    """The facts of the session (`404 not_found` for an unknown one); `lock` holds the session `FOR SHARE`."""
    row = connection.execute(_FACTS + (" FOR SHARE OF s" if lock else ""), (session_id,)).fetchone()
    if row is None:
        raise HubError("not_found")
    return SessionFacts(*row)


def _facts_of(connection: Connection, sessions: list[UUID]) -> dict[UUID, SessionFacts]:
    """`facts` of many sessions in one statement (`revoke_unfit`); no statement without a session."""
    if not sessions:
        return {}
    rows = connection.execute(_FACTS_OF, (uuid_array(sessions),)).fetchall()
    return {row[0]: SessionFacts(*row) for row in rows}


def _facts_and_newest(
    connection: Connection, sessions: list[UUID]
) -> dict[UUID, tuple[SessionFacts, tuple[Any, ...] | None]]:
    """`facts` and `_newest` of many sessions in one statement (`pending`); none without a session."""
    if not sessions:
        return {}
    rows = connection.execute(_FACTS_AND_NEWEST, (uuid_array(sessions),)).fetchall()
    width = len(fields(SessionFacts))
    return {row[0]: (SessionFacts(*row[:width]), None if row[width] is None else tuple(row[width:])) for row in rows}


def reason(found: SessionFacts) -> str | None:
    """Why the session cannot become the main orchestrator (module docstring), None when it can."""
    checks = (
        ("not_main", found.depth != 0),
        ("analysis", found.analysis),
        ("program", found.program),
        ("not_private", not found.private),
        ("not_platform", not found.platform),
        ("not_running", found.state not in RUNNING),
    )
    return next((why for why, refused in checks if refused), None)


def _refuse(why: str) -> HubError:
    return HubError(UNAVAILABLE, detail={"reason": why})


def allowed(found: SessionFacts) -> None:
    """`409 orchestrator_unavailable` with `detail.reason` unless the session may become the main orchestrator."""
    why = reason(found)
    if why is not None:
        raise _refuse(why)


def _owned(connection: Connection, user: UUID, session_id: UUID, *, person: bool) -> SessionFacts:
    """The facts of a session the user reads (`404 not_found` otherwise) and owns, asked by a principal the caller
    takes for the user themselves (`person`; `403 forbidden` otherwise): the browser session for a request, for the read
    (`view`) also the user's agent with full access (`agents.routes`)."""
    found = facts(connection, session_id)
    rights.require(connection, user, rights.TASK_READ, wg_id=found.wg)
    if found.owner != user or not person:
        raise HubError("forbidden")
    return found


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _newest(connection: Connection, session_id: UUID) -> tuple[Any, ...] | None:
    """The newest pairing of the session in any state (None for none)."""
    row = connection.execute(_PAIRING, (session_id,)).fetchone()
    return None if row is None else tuple(row)


def _live(row: tuple[Any, ...] | None, now: datetime) -> tuple[Any, ...] | None:
    """The pairing while it is open, confirmed (both before their deadline) or active, else None."""
    if row is None or store.public_state(row[3], row[4], now) == "closed":
        return None
    return row


def _requested(found: SessionFacts, newest: tuple[Any, ...] | None) -> bool:
    """A request the runner still has to answer with keys: requested after the newest pairing of the session was
    registered, and the session still allowed."""
    return (
        found.requested_at is not None and (newest is None or newest[8] < found.requested_at) and reason(found) is None
    )


def view(connection: Connection, user: UUID, session_id: UUID, now: datetime, *, person: bool) -> dict[str, Any]:
    """The answer of `GET /v1/sessions/{id}/orchestrator` for the task owner and their agent with full access: the
    session's device, whether it may become the main orchestrator (`available`, `reason`), the time of the request and
    the current pairing with the device's signature over its fingerprint."""
    found = _owned(connection, user, session_id, person=person)
    return _view(connection, found, now)


def _view(connection: Connection, found: SessionFacts, now: datetime) -> dict[str, Any]:
    why = reason(found)
    row = _live(_newest(connection, found.id), now)
    pairing = None
    if row is not None:
        kem, sig = bytes(row[1]), bytes(row[2])
        pairing = {
            "pairing_id": str(row[0]),
            "pub": {"kem": b64u_encode(kem), "sig": b64u_encode(sig)},
            "fp": agent_format.fingerprint(kem, sig),
            "device_sig": b64u_encode(bytes(row[5])),
            "state": store.public_state(row[3], row[4], now),
            "expires_at": format_time(row[4]),
            "handover": row[6] is not None,
        }
    return {
        "session_id": str(found.id),
        "device_id": None if found.device is None else str(found.device),
        "available": why is None,
        "reason": why,
        "requested_at": _time(found.requested_at),
        "pairing": pairing,
    }


def _audit(
    connection: Connection, action: str, now: datetime, *, actor: tuple[str, UUID | None], **target: Any
) -> None:
    kind, actor_id = actor
    append_audit(
        connection,
        AuditRow(at=now, actor_kind=kind, actor_id=actor_id, action=action, result="ok", **target),
    )


def request(
    connection: Connection,
    user: UUID,
    session_id: UUID,
    now: datetime,
    *,
    person: bool,
    step: Callable[[], None] | None = None,
) -> tuple[dict[str, Any], UUID | None]:
    """Record the task owner's request (module docstring, step 1); the answer of `view` and the device to hint. While
    the session has a live pairing (open, confirmed or active) the request is answered unchanged and nobody is hinted:
    the browser continues with that pairing. `step` is given for the owner's agent with full access (ADR-5003): it
    decides in this transaction, once the rows are locked, whether the agent may still take the step, and the session's
    device must read an agent's signature (`409 peer_outdated`)."""
    found = _owned(connection, user, session_id, person=person)
    allowed(found)
    if step is not None and not announced(connection, found.device, LOG_AGENT_CHAIN):
        raise HubError("peer_outdated", detail={"devices": [str(found.device)]})
    if _live(_newest(connection, session_id), now) is not None:
        unchanged()
        return _view(connection, found, now), None
    # the session row after the global audit lock and its task's row, the one order of `agent_hub.sessions.taskstate`:
    # a session's transition holds the audit lock and waits for this row
    taskstate.lock_task(connection, found.task)
    if step is not None:
        step()
    connection.execute("UPDATE hub.session SET orchestrator_at = %s WHERE id = %s", (now, session_id))
    _audit(
        connection,
        "session.orchestrator",
        now,
        actor=("user", user),
        target_kind="session",
        target_id=str(session_id),
        org_id=found.org,
        wg_id=found.wg,
        task_id=found.task,
        session_id=session_id,
        device_id=found.device,
    )
    return _view(connection, facts(connection, session_id), now), found.device


@dataclass(frozen=True)
class Registration:
    """The body of `POST /v1/device/orchestrator-pairings`, decoded."""

    session_id: UUID
    pairing_id: UUID
    kem: bytes
    sig: bytes
    pop: str
    fp: str
    device_sig: str


def _device_key(connection: Connection, device: UUID) -> bytes:
    """The registered signing key of the requesting device (it exists: the request was signed with it)."""
    row = connection.execute("SELECT sig_pub FROM hub.device WHERE id = %s", (device,)).fetchone()
    return bytes(cast(tuple[bytes], row)[0])


def _on_device(connection: Connection, device: UUID, session_id: UUID, *, lock: bool = False) -> SessionFacts:
    """The facts of a session that runs on the device (`404 not_found` unknown, `403 forbidden` another device)."""
    found = facts(connection, session_id, lock=lock)
    if found.device != device:
        raise HubError("forbidden")
    return found


def register(connection: Connection, device: UUID, body: Registration, now: datetime) -> dict[str, Any]:
    """Store the session's keys as an open pairing (module docstring, step 2); `{pairing_id, expires_at}`."""
    found = _on_device(connection, device, body.session_id)
    allowed(found)
    try:
        agent_format.verify_pop(str(body.pairing_id), body.kem, body.sig, body.pop)
        if agent_format.fingerprint(body.kem, body.sig) != body.fp:
            raise HubError("request_invalid", detail={"pointers": ["/fp"]})
        signed = agent_format.orchestrator_key_text(body.fp, str(body.pairing_id), str(body.session_id))
        agent_format.verify_text(_device_key(connection, device), body.device_sig, signed)
    except CryptoError:
        raise HubError("signature_invalid") from None
    device_sig = b64u_decode(body.device_sig)
    store.lock_user(connection, found.owner)
    # the session held `FOR SHARE` only after the global audit lock, the one order of `agent_hub.sessions.taskstate`: a
    # session's transition holds the audit lock and waits for the row, so a share held before it closed a cycle; the
    # user's pairing lock comes first as in every confirmation, the agent rows after it as in a transition's
    # `end_session`. The facts are read again under the lock: the session may have ended meanwhile.
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    found = _on_device(connection, device, body.session_id, lock=True)
    allowed(found)
    stored = connection.execute(
        "SELECT kem_pub, sig_pub, session_id, device_sig, expires_at, state FROM hub.agent WHERE id = %s FOR UPDATE",
        (body.pairing_id,),
    ).fetchone()
    if stored is not None:
        same = (bytes(stored[0]), bytes(stored[1]), stored[2], bytes(stored[3] or b"")) == (
            body.kem,
            body.sig,
            body.session_id,
            device_sig,
        )
        if not same:
            raise HubError("id_conflict")
        if store.public_state(stored[5], stored[4], now) != "closed":
            unchanged()
            return {"pairing_id": str(body.pairing_id), "expires_at": format_time(stored[4])}
        if stored[5] != "open":
            # confirmed and past its claim deadline, or revoked: these keys are used up, the VM draws new ones
            raise HubError("id_conflict")
    # keys only for a request the session has not answered yet (ADR-082 section 9.9: a new orchestrator needs a new
    # gesture of the person)
    if not _requested(found, _newest(connection, body.session_id)):
        raise _refuse("not_requested")
    # the owner pairs this session anew: a parked orchestrator of the task is never taken over (step 7)
    drop_parked(connection, found.task, found.owner, body.session_id, now)
    expires_at = now + timedelta(seconds=store.PAIRING_SECONDS)
    if stored is not None:
        # the same keys again after their pairing expired unconfirmed: the pairing opens anew
        connection.execute(
            "UPDATE hub.agent SET created_at = %s, expires_at = %s WHERE id = %s", (now, expires_at, body.pairing_id)
        )
    else:
        _insert(connection, device, body, device_sig, now=now, expires_at=expires_at)
    _audit(
        connection,
        "agent.pairing",
        now,
        actor=("device", device),
        target_kind="agent",
        target_id=str(body.pairing_id),
        org_id=found.org,
        wg_id=found.wg,
        task_id=found.task,
        session_id=body.session_id,
        device_id=device,
    )
    return {"pairing_id": str(body.pairing_id), "expires_at": format_time(expires_at)}


def _insert(
    connection: Connection, device: UUID, body: Registration, device_sig: bytes, *, now: datetime, expires_at: datetime
) -> None:
    """A new open pairing of the session (module docstring, step 2), unless the session is taken."""
    taken = connection.execute(
        "SELECT state FROM hub.agent WHERE session_id = %s AND (state = 'active' OR (state = 'confirmed'"
        " AND expires_at > %s)) LIMIT 1",
        (body.session_id, now),
    ).fetchone()
    if taken is not None:
        raise HubError("id_conflict")
    # a new registration replaces an open pairing of the session (the VM drew new keys)
    connection.execute("DELETE FROM hub.agent WHERE session_id = %s AND state = 'open'", (body.session_id,))
    try:
        with connection.transaction():
            connection.execute(
                "INSERT INTO hub.agent (id, kem_pub, sig_pub, state, created_at, expires_at, session_id, device_id,"
                " device_sig) VALUES (%s, %s, %s, 'open', %s, %s, %s, %s, %s)",
                (body.pairing_id, body.kem, body.sig, now, expires_at, body.session_id, device, device_sig),
            )
    except psycopg.errors.UniqueViolation:
        # the keys of an agent that is not revoked (`agent_sig_pub`)
        raise HubError("id_conflict") from None


def device_view(connection: Connection, device: UUID, session_id: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/device/sessions/{id}/orchestrator` for the session's device: the task owner, whether a
    request waits for keys (`requested`: requested after the newest pairing of the session, the session allowed) and
    the current pairing with the stored handover `{ct, sig}` (null until the browser stored it) and `claim`, the hub's
    stored measurement of the claim in the session's VM (`vm_claim`: `claimed`, `missing` or null while nothing was
    reported; step 6). Only `claim` `missing` of an `active` pairing tells the device that the VM lost the claim the hub
    restores (the Telegram channel's `texts.RECONNECTING`, ADR-706)."""
    found = _on_device(connection, device, session_id)
    newest = _newest(connection, session_id)
    row = _live(newest, now)
    pairing = None
    if row is not None:
        handover = None
        if row[6] is not None:
            handover = {"ct": b64u_encode(bytes(row[6])), "sig": b64u_encode(bytes(row[7]))}
        pairing = {
            "pairing_id": str(row[0]),
            "state": store.public_state(row[3], row[4], now),
            "expires_at": format_time(row[4]),
            "handover": handover,
            "claim": row[9],
        }
    return {
        "session_id": str(session_id),
        "user_id": str(found.owner),
        "requested_at": _time(found.requested_at),
        "requested": _requested(found, newest),
        "pairing": pairing,
    }


def check_confirm(connection: Connection, user: UUID, session_id: UUID) -> None:
    """The confirmation of a session pairing: only by the task owner (`403 forbidden`), only while the session may
    become the main orchestrator (`409 orchestrator_unavailable`)."""
    found = facts(connection, session_id)
    if found.owner != user:
        raise HubError("forbidden")
    allowed(found)


def _user_key(connection: Connection, user: UUID) -> bytes:
    row = connection.execute("SELECT sig_pub FROM hub.user_identity WHERE user_id = %s", (user,)).fetchone()
    if row is None:
        raise HubError("signature_invalid")
    return bytes(row[0])


def _signer_key(connection: Connection, user: UUID, confirmed_by: UUID | None) -> bytes:
    """The key the handover is signed with: the user's, or that of the agent that confirmed the pairing (ADR-5003)."""
    if confirmed_by is None:
        return _user_key(connection, user)
    row = connection.execute(
        "SELECT sig_pub FROM hub.agent WHERE id = %s AND user_id = %s AND state = 'active'", (confirmed_by, user)
    ).fetchone()
    if row is None:
        raise HubError("signature_invalid")
    return bytes(row[0])


def store_handover(
    connection: Connection,
    user: UUID,
    pairing_id: UUID,
    *,
    ct: bytes,
    sig: str,
    now: datetime,
    person: bool,
    step: Callable[[], None] | None = None,
) -> tuple[dict[str, Any], UUID | None]:
    """Store the handover of a confirmed session pairing of the user (module docstring, step 4): `404
    pairing_unknown` for anything but a confirmed session pairing of the user before its claim deadline,
    `409 orchestrator_unavailable` once the session may no longer be the orchestrator, `401 signature_invalid` unless
    `sig` is the signature over `orchestrator_handover_text` by who confirmed the pairing (`_signer_key`); a repeat with
    the same values is unchanged, other values are `409 id_conflict`. `step` as in `request`. The answer and the device
    to hint (None for a repeat). The audit lock comes before the agent's row, as in every writer of one
    (`agents.fullaccess`, **Locks**)."""
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    row = connection.execute(
        "SELECT session_id, handover_ct, handover_sig, confirmed_by FROM hub.agent WHERE id = %s AND user_id = %s"
        " AND state = 'confirmed' AND session_id IS NOT NULL AND expires_at > %s FOR UPDATE",
        (pairing_id, user, now),
    ).fetchone()
    if row is None:
        raise HubError("pairing_unknown")
    if not person:
        raise HubError("forbidden")
    session_id: UUID = row[0]
    found = facts(connection, session_id)
    allowed(found)
    ct_text = b64u_encode(ct)
    try:
        signed = agent_format.orchestrator_handover_text(ct_text, str(pairing_id), str(session_id))
        agent_format.verify_text(_signer_key(connection, user, row[3]), sig, signed)
    except CryptoError:
        raise HubError("signature_invalid") from None
    answer = {"pairing_id": str(pairing_id), "session_id": str(session_id)}
    sig_raw = b64u_decode(sig)
    if row[1] is not None:
        if (bytes(row[1]), bytes(row[2])) != (ct, sig_raw):
            raise HubError("id_conflict")
        unchanged()
        return answer, None
    if step is not None:
        step()
    connection.execute(
        "UPDATE hub.agent SET handover_ct = %s, handover_sig = %s WHERE id = %s", (ct, sig_raw, pairing_id)
    )
    _audit(
        connection,
        "agent.handover",
        now,
        actor=("user", user),
        target_kind="agent",
        target_id=str(pairing_id),
        org_id=found.org,
        wg_id=found.wg,
        task_id=found.task,
        session_id=session_id,
        device_id=found.device,
        detail={"agent": str(pairing_id)},
    )
    return answer, found.device


WITHDRAWN_LISTED = 200
"""How many revoked pairings of a device `pending` lists at most, the newest: the list has no end in time, since a
device that was away longer than any bound still keeps their state, and the response stays bounded."""
_WORK = (
    "SELECT id, withdrawn FROM (SELECT id, NULL::uuid AS withdrawn, created_at AS since FROM hub.session"
    " WHERE device_id = %(device)s AND orchestrator_at IS NOT NULL AND depth = 0 AND state IN ('working', 'idle')"
    " UNION ALL SELECT a.session_id, a.id, a.revoked_at FROM (SELECT session_id, id, revoked_at FROM hub.agent"
    " WHERE device_id = %(device)s AND state = 'revoked' AND session_id IS NOT NULL"
    f" ORDER BY revoked_at DESC, id DESC LIMIT {WITHDRAWN_LISTED}) a JOIN hub.session s ON s.id = a.session_id"
    " WHERE s.state IN ('working', 'idle', 'stopped', 'failed')) w"
    " ORDER BY withdrawn IS NULL, since, id, withdrawn"
)
"""What `pending` looks at, in one statement: the device's revoked session pairings (`withdrawn`, partial index
`agent_revoked_device`) whose session runs or has ended, then its running main sessions with a request (`withdrawn`
NULL). The bound comes before the state of the session, so the cost never follows the device's history."""


def work_read(device: UUID) -> Read:
    """The read of what `pending` looks at (`_WORK`)."""
    return Read(_WORK, {"device": device})


def pending(connection: Connection, device: UUID, now: datetime) -> list[dict[str, Any]]:
    """The orchestrator work of the device's sessions for `GET /v1/device/state` (`orchestrators`, the reconcile of a
    missed hint). First the pairings the hub revoked on this device, oldest first, whose session runs or has ended
    (`step` `revoked`: the guest ends the orchestrator, and the device deletes the sealed state it keeps of it; of the
    newest `WITHDRAWN_LISTED`, a repeat changes nothing). One whose session is paused or starting waits for its next
    run: its guest could not be told, and would keep the claim and refuse new keys afterwards. The newest pairing of a
    running session is listed right before its other work when it is revoked and no longer among those. Then every
    running main session, oldest first, whose request waits for keys (`step` `keys`), whose confirmed pairing has a
    stored handover (`step` `handover`) or whose active orchestrator the device reported `missing` in the session's VM
    (`step` `restore`: the device puts the state it keeps into the VM; repeated until the device reports it `claimed`
    again, a repeat of a done restore changes nothing in the guest)."""
    work: list[dict[str, Any]] = []
    listed: set[UUID] = set()
    rows = kept.rows(connection, work_read(device))
    read = _facts_and_newest(connection, [session_id for session_id, withdrawn in rows if withdrawn is None])
    for session_id, withdrawn in rows:
        if withdrawn is not None:
            # listed also when the session has asked anew or a newer pairing: the device may not have read it before
            work.append({"session_id": str(session_id), "step": "revoked", "pairing_id": str(withdrawn)})
            listed.add(withdrawn)
            continue
        found, newest = read[session_id]
        live = _live(newest, now)
        if newest is not None and newest[3] == "revoked" and newest[0] not in listed:
            # pushed out of the newest `WITHDRAWN_LISTED` during a long pause: the guest has to be told all the same
            work.append({"session_id": str(session_id), "step": "revoked", "pairing_id": str(newest[0])})
        if _requested(found, newest):
            work.append({"session_id": str(session_id), "step": "keys", "pairing_id": None})
        elif live is not None and live[3] == "confirmed" and live[6] is not None:
            work.append({"session_id": str(session_id), "step": "handover", "pairing_id": str(live[0])})
        elif live is not None and live[3] == "active" and live[9] == MISSING:
            # the device measured the claim missing in the session's VM and keeps the state: it restores it
            work.append({"session_id": str(session_id), "step": "restore", "pairing_id": str(live[0])})
    return work


@dataclass(frozen=True)
class ClaimReport:
    """The body of the outbox item `orchestrator_claim`, decoded."""

    session_id: UUID
    pairing_id: UUID
    claim: str
    kept: bool
    outcome: str | None
    at: datetime


def _revoke(connection: Connection, user: UUID, agent_id: UUID, now: datetime) -> list[tuple[UUID, UUID]]:
    """End an orchestrator with its session, and the agents it confirmed with it (ADR-5003, `store.revoke_tree`); the
    `(user, agent)` pairs revoked now."""
    return [(user, ended) for ended in store.revoke_tree(connection, user, agent_id, now, reason="session_ended")]


def report_claim(connection: Connection, device: UUID, report: ClaimReport, now: datetime) -> list[tuple[UUID, UUID]]:
    """Store what the session's device measured of the claim of its active orchestrator (module docstring, step 6);
    the `(user, agent)` pairs revoked now, none unless the claim is `lost`. The session must run on the
    device (`404 not_found`, `403 forbidden`). A report of a pairing that is not the session's active orchestrator (an
    older one, one revoked meanwhile) or one older than the stored report changes nothing. A `missing` claim keeps the
    hub's time of its first report (`vm_claim_missing_since`, cleared by `claimed`, restarted by `resumed`); one still
    missing `RESTORE_BOUND_SECONDS` after it is `lost` as well, but only while the session runs (`RUNNING`): a paused
    session takes no restore, so its bound does not run out."""
    found = _on_device(connection, device, report.session_id)
    if found.state in ("stopped", "failed"):
        # a late report of an ended session (its outbox still held it): its orchestrator was revoked or parked at the
        # end, and a `claimed` must never take a parked one out of the takeover and its bound (step 7)
        return []
    # before the agent's row (`agents.fullaccess`, Locks): a `lost` claim revokes the agent under the audit lock, and an
    # act of the agent holds that lock when it asks for the row
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    row = connection.execute(
        "SELECT user_id, vm_claim_at, vm_claim, vm_claim_missing_since FROM hub.agent WHERE id = %s"
        " AND session_id = %s AND state = 'active' FOR UPDATE",
        (report.pairing_id, report.session_id),
    ).fetchone()
    if row is None or (row[1] is not None and row[1] > report.at):
        return []
    user = cast(UUID, row[0])
    value = CLAIMED if report.claim == CLAIMED else (MISSING if report.kept else LOST)
    since = row[3] if row[2] == MISSING else now  # a stored `missing` has its time (`agent_vm_claim_missing_check`)
    # the bound counts only while the hub orders the restore (`pending`): never while the session is paused
    if value == MISSING and found.state in RUNNING and now - since >= timedelta(seconds=RESTORE_BOUND_SECONDS):
        value = LOST
    connection.execute(
        "UPDATE hub.agent SET vm_claim = %s, vm_claim_at = %s, vm_claim_outcome = %s, vm_claim_missing_since = %s"
        " WHERE id = %s",
        (value, report.at, report.outcome, None if value == CLAIMED else since, report.pairing_id),
    )
    if value != LOST:
        return []
    return _revoke(connection, user, report.pairing_id, now)


def expire_restores(connection: Connection, now: datetime) -> list[tuple[UUID, UUID]]:
    """The bound of the restore (`RESTORE_BOUND_SECONDS`) without a new report (the device reports a claim only when it
    or its outcome changed, so a restore that keeps failing alike reports nothing more): every active agent whose claim
    is still `missing` the bound after its first report (or after its session last resumed, `resumed`) and whose
    session runs (`RUNNING`, the condition under which `pending` orders the restore) becomes `lost` and is revoked
    (`session_ended`), in the caller's transaction (the job `agents.restore_bound`); the `(user, agent)` pairs revoked
    now. A paused session keeps its agent: no restore was ordered meanwhile."""
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))  # before the agents' rows (`agents.fullaccess`, Locks)
    rows = connection.execute(
        "SELECT a.id, a.user_id FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
        " WHERE a.state = 'active' AND a.vm_claim = %s AND ((a.vm_claim_missing_since <= %s"
        " AND s.state = ANY(%s::text[])) OR (a.vm_claim_missing_since <= %s AND s.state IN ('stopped', 'failed')))"
        " ORDER BY a.id FOR UPDATE OF a",
        (
            MISSING,
            now - timedelta(seconds=RESTORE_BOUND_SECONDS),
            sorted(RUNNING),
            now - timedelta(seconds=TAKEOVER_BOUND_SECONDS),  # a parked orchestrator nobody took over (step 7)
        ),
    ).fetchall()
    revoked = []
    for agent_id, user in rows:
        connection.execute("UPDATE hub.agent SET vm_claim = %s WHERE id = %s", (LOST, agent_id))
        revoked += _revoke(connection, user, agent_id, now)
    return revoked


def resumed(connection: Connection, session_id: UUID, now: datetime) -> None:
    """A session that comes back into `RUNNING` from another state (a pause for credit, a quota, an idle suspend) in
    the transition's transaction: the hub orders the restore of its active orchestrator's `missing` claim again from
    now, so the bound (`RESTORE_BOUND_SECONDS`) starts anew (`vm_claim_missing_since`); the time of the pause is no
    time of a failing restore."""
    connection.execute(
        "UPDATE hub.agent SET vm_claim_missing_since = %s WHERE session_id = %s AND state = 'active' AND vm_claim = %s",
        (now, session_id, MISSING),
    )


def end_session(
    connection: Connection, session_id: UUID, now: datetime, *, park: bool = False
) -> list[tuple[UUID, UUID]]:
    """At the end of a session (in the transition's transaction): revoke its confirmed or active orchestrator
    (`session_ended`) and delete an open pairing of it; the `(user, agent)` pairs revoked now. With `park` (the hosted
    orchestrator's main session ended by itself, `hosted.parks`) an active orchestrator is parked instead (step 7 of
    the module docstring, `_park`); a confirmed one that never claimed is revoked as before."""
    rows = connection.execute(
        "SELECT id, state, user_id FROM hub.agent WHERE session_id = %s AND state <> 'revoked' ORDER BY id FOR UPDATE",
        (session_id,),
    ).fetchall()
    revoked = []
    for agent_id, state, user in rows:
        if state == "open":
            connection.execute("DELETE FROM hub.agent WHERE id = %s", (agent_id,))
        elif park and state == "active":
            _park(connection, agent_id, session_id, now)
        else:
            revoked += _revoke(connection, user, agent_id, now)
    return revoked


TAKEOVER_BOUND_SECONDS = 30 * 86400
"""How long a parked orchestrator waits for the next main session of its task (step 7 of the module docstring; the
runner keeps the sealed state of the ended session as long, `agent_runner.orchestrator.work.TAKEOVER_SECONDS`): after
it, it is revoked (`session_ended`, `expire_restores`) and the page "Orchestrator" connects the next session anew.
30 days, not one (ADR-940 section 7, amendment of 2026-12-24): with one day an outage of the model access of 40 hours
ended the connection the platform itself had interrupted, and the hosted orchestrator never ends by time (ADR-320)."""
TAKEOVER = "agent.takeover"
"""The audit action of the takeover (detail `agent`, `step` `parked`, `taken` or `dropped`, and the other session)."""
_PARKED_ROWS = (
    "SELECT a.id, a.user_id, a.device_id, a.session_id FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
    " WHERE s.task_id = %(task)s AND s.depth = 0 AND s.id <> %(session)s AND s.state IN ('stopped', 'failed')"
    " AND s.owner_id = %(owner)s AND a.user_id = %(owner)s AND a.state = 'active' AND a.vm_claim = 'missing'"
    " AND a.vm_claim_missing_since > %(after)s"
    f" AND EXISTS (SELECT 1 FROM {ROWS} h WHERE h.task_id = s.task_id AND h.user_id = %(owner)s)"
    " ORDER BY s.created_at DESC, s.id DESC"
)
"""The parked orchestrators of the hosted orchestrator task `task` of `owner` (step 7): active, of an ended main session
of that same task and owner, other than `session`, newest session first."""
_PARKED = f"{_PARKED_ROWS} FOR UPDATE OF a"
"""`_PARKED_ROWS`, locked: only after the audit lock (`agents.fullaccess`, **Locks**)."""


def _takeover_audit(
    connection: Connection, agent_id: UUID, step: str, session_id: UUID, *, other: UUID | None, now: datetime
) -> None:
    found = facts(connection, session_id)
    detail: dict[str, Any] = {"agent": str(agent_id), "step": step}
    if other is not None:
        detail["from_session" if step == "taken" else "session"] = str(other)
    _audit(
        connection,
        TAKEOVER,
        now,
        actor=("hub", None),
        target_kind="agent",
        target_id=str(agent_id),
        org_id=found.org,
        wg_id=found.wg,
        task_id=found.task,
        session_id=session_id,
        device_id=found.device,
        detail=detail,
    )


def _park(connection: Connection, agent_id: UUID, session_id: UUID, now: datetime) -> None:
    """Keep the active orchestrator of the ended session for the next main session of its task (step 7): it stays
    `active`, its claim is `missing` from now (the VM is gone; the device keeps the sealed state), so no session serves
    it until a takeover; audited `agent.takeover` `parked`."""
    connection.execute(
        "UPDATE hub.agent SET vm_claim = %s, vm_claim_at = COALESCE(vm_claim_at, claimed_at, %s),"
        " vm_claim_missing_since = %s WHERE id = %s",
        (MISSING, now, now, agent_id),
    )
    _takeover_audit(connection, agent_id, "parked", session_id, other=None, now=now)


def take_over(connection: Connection, session_id: UUID, now: datetime) -> tuple[bool, list[tuple[UUID, UUID]]]:
    """The new main session `session_id` of a hosted orchestrator's task enters `working` or `idle` (in the
    transition's transaction): it takes over the parked orchestrator of the same task and owner (step 7, the owner's
    decision of 2026-12-22) when it has no pairing of its own and runs on the device that keeps the parked state - the
    agent is rebound to it with its claim `missing`, so `pending` orders the device's restore into the new VM, and the
    session inherits the ended session's request (`orchestrator_at`, so no new keys are asked). On another device the
    state is not there: the orchestrator stays parked within its bound for a later main session on its device, and
    this session waits for the page "Orchestrator", whose new keys end the parked one (`drop_parked`). One beside the
    taken one is revoked (`dropped`). `(taken, (user, agent) pairs revoked now)`; the caller hints the device of a
    rebind."""
    found = facts(connection, session_id)
    if found.depth != 0 or found.device is None:
        return False, []
    if connection.execute("SELECT 1 FROM hub.agent WHERE session_id = %s LIMIT 1", (session_id,)).fetchone():
        return False, []  # a pairing of its own (or a takeover done already)
    parked = connection.execute(_PARKED, _parked_of(found.task, session_id, found.owner, now)).fetchall()
    here = next((agent_id for agent_id, _user, device, _ended in parked if device == found.device), None)
    if here is None:
        return False, []  # nothing of it on this device: what another device keeps stays parked there
    revoked: list[tuple[UUID, UUID]] = []
    for agent_id, user, _device, ended in parked:
        if agent_id == here:
            connection.execute(
                "UPDATE hub.agent SET session_id = %s, vm_claim_missing_since = %s WHERE id = %s",
                (session_id, now, agent_id),
            )
            connection.execute(
                "UPDATE hub.session SET orchestrator_at = (SELECT orchestrator_at FROM hub.session WHERE id = %s)"
                " WHERE id = %s",
                (ended, session_id),
            )
            _takeover_audit(connection, agent_id, "taken", session_id, other=ended, now=now)
            continue
        # another one beside the taken one: never served again
        revoked += _revoke(connection, user, agent_id, now)
        _takeover_audit(connection, agent_id, "dropped", session_id, other=ended, now=now)
    return True, revoked


def _parked_of(task: UUID, session_id: UUID, owner: UUID, now: datetime) -> dict[str, Any]:
    """The parameters of `_PARKED`: a parked orchestrator counts only within `TAKEOVER_BOUND_SECONDS` of its park, so a
    takeover never comes after the bound, whenever the job `agents.restore_bound` revokes it."""
    after = now - timedelta(seconds=TAKEOVER_BOUND_SECONDS)
    return {"task": task, "session": session_id, "owner": owner, "after": after}


def parked_device(connection: Connection, task: UUID, owner: UUID, now: datetime) -> UUID | None:
    """The device that keeps the state of the task's newest parked orchestrator (step 7), None without one: every
    placement of the task's next main session prefers it (`agent_hub.scheduler.load.preference`,
    `agent_hub.monitorops.orchestrator.place`), so the takeover finds the state there. Read without a lock
    (`_PARKED_ROWS`)."""
    row = connection.execute(f"{_PARKED_ROWS} LIMIT 1", _parked_of(task, task, owner, now)).fetchone()
    return None if row is None or row[2] is None else cast(UUID, row[2])


def drop_parked(connection: Connection, task: UUID, owner: UUID, session_id: UUID, now: datetime) -> list[UUID]:
    """A new pairing is registered for the main session `session_id` of the task (the owner pairs anew): the parked
    orchestrators of the task are never taken over (`replaced`, `dropped`); the agents revoked now."""
    parked = connection.execute(_PARKED, _parked_of(task, session_id, owner, now)).fetchall()
    for agent_id, user, _device, ended in parked:
        store.revoke(connection, user, agent_id, now, reason="replaced")
        _takeover_audit(connection, agent_id, "dropped", session_id, other=ended, now=now)
    return [row[0] for row in parked]


_PARKED_OF_TASKS = (
    "SELECT a.id, a.user_id, a.session_id FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
    " WHERE s.task_id = ANY(%s::uuid[]) AND s.depth = 0 AND s.state IN ('stopped', 'failed') AND a.state = 'active'"
    f" AND a.vm_claim = 'missing' AND EXISTS (SELECT 1 FROM {ROWS} h WHERE h.task_id = s.task_id)"
    " ORDER BY a.id FOR UPDATE OF a"
)


def drop_parked_of_tasks_sent(
    connection: Connection, task_ids: list[UUID], now: datetime
) -> Callable[[], list[tuple[UUID, UUID]]]:
    """The tasks (at least one) are closed (`agent_hub.sessions.taskstate.close_tasks`, in its transaction), or a person
    stops a main session of the task (`agent_hub.tasks.service.control`, at the order: also of a session without a
    device or already ended, and before an end is reported): the parked orchestrators of their ended main sessions are
    revoked (`session_ended`, audited `agent.takeover` `dropped`), so a reopen of a closed hosted orchestrator (ADR-763)
    or a start after the stop never takes one over (step 7). The read is sent now and the revocation made by the
    returned function,
    which answers the `(user, agent)` pairs revoked: in a pipeline the read then costs no wait of its own when
    the caller runs the function after a read it waits for anyway (ADR-1191: the closes of a completing page,
    `completion._close_all`); the read locks the agent rows when the server runs it, in the order it was sent."""
    sent = connection.execute(_PARKED_OF_TASKS, (task_ids,))

    def revoke() -> list[tuple[UUID, UUID]]:
        revoked = []
        for agent_id, user, ended in sent.fetchall():
            revoked += _revoke(connection, user, agent_id, now)
            _takeover_audit(connection, agent_id, "dropped", ended, other=None, now=now)
        return revoked

    return revoke


UNFIT = frozenset({"not_private", "not_platform"})
"""Reasons that end a session orchestrator while its session runs on: another user joined the private organization,
or the device stopped being an active platform device (ADR-082 section 9.6)."""


def revoke_unfit(
    connection: Connection, now: datetime, *, org: UUID | None = None, decertified: Iterable[UUID | str] | None = None
) -> list[tuple[UUID, UUID]]:
    """Revoke (`session_ended`) every confirmed or active session orchestrator of the organization `org` or on one of
    the devices `decertified` whose session no longer fits (`UNFIT`), in the caller's transaction (a log append,
    decertifications); the `(user, agent)` pairs revoked now. None fits on a device whose certification ended, also
    when a later entry of the same batch certified the device again. Its reads do not grow with the orchestrators: one
    statement locks them and the next reads the facts of their sessions (ADR-1191); each unfit one ends with the agents
    it confirmed (ADR-5003, `store.revoke_tree`). The audit lock comes before their rows (`agents.fullaccess`, Locks),
    so the caller locks the rows of an organization first."""
    on = None if decertified is None else uuid_array(decertified)
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    rows = connection.execute(
        "SELECT a.id, a.user_id, a.session_id FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
        " WHERE a.state IN ('confirmed', 'active') AND (%s::uuid IS NULL OR s.org_id = %s)"
        " AND (%s::uuid[] IS NULL OR s.device_id = ANY(%s::uuid[])) ORDER BY a.id FOR UPDATE OF a",
        (org, org, on, on),
    ).fetchall()
    found = _facts_of(connection, [session_id for _agent, _user, session_id in rows])
    if decertified is not None:
        found = {session_id: replace(each, platform=False) for session_id, each in found.items()}
    revoked = []
    for agent_id, user, session_id in rows:
        if reason(found[session_id]) in UNFIT:
            revoked += _revoke(connection, user, agent_id, now)
    return revoked


def session_hints(connection: Connection, agent_ids: list[UUID]) -> list[tuple[UUID, UUID]]:
    """`(device, session)` of the session orchestrators among `agent_ids` (read in the revoking transaction): their
    devices get the hint `session.orchestrator` after the commit (`publish_hints`)."""
    if not agent_ids:
        return []
    rows = connection.execute(
        "SELECT device_id, session_id FROM hub.agent WHERE id = ANY(%s::uuid[]) AND session_id IS NOT NULL ORDER BY id",
        (agent_ids,),
    ).fetchall()
    return [(UUID(str(device)), UUID(str(session))) for device, session in rows]


def publish_hints(hints: list[tuple[UUID, UUID]]) -> None:
    """The hint `session.orchestrator {session_id}` to each device (after the commit)."""
    for device, session in hints:
        publish_hint(device, HINT, {"session_id": str(session)})
