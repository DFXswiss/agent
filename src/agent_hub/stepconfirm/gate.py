"""The person's single-use confirmation of a step of the person (ADR-1750 gap G1, the decision of 2026-12-19).

One requirement for both kinds of agent of a user: while the feature `step_confirmation` is on, an active agent of an
account with at least one active passkey - a local agent of any program and the hosted orchestrator's agent alike
(`agents.scope.steps_confirmable`) - takes a step of `agents.scope.ORCHESTRATOR_EXCEPTIONS` only with a confirmation the
person gave with a fresh passkey assertion for exactly that request. The list only gets shorter: what a pull request
opens to the agent with full access leaves it (ADR-5003, `agents.scope.FULL_ACCESS_STEPS`). For the steps of
`agents.scope.AGENT_PROVEN_STEPS` that agent confirms its request with its own single-use proof instead, which the gate
uses together with the confirmation (`agent_hub.stepconfirm.agent`); every other step needs the person. The request
pipeline calls `admit` once the body is read and the agent is known, before the route runs (`agent_hub.http.pipeline`):

- a `confirmed`, unused, unexpired row of the same user and agent with the same method, concrete target (the path with
  its query) and SHA-256 of the exact body is consumed (`used_at`, one guarded `UPDATE ... WHERE used_at IS NULL`, so
  two parallel repetitions never both pass) and the request is admitted;
- a `declined`, unused, unexpired row of that request refuses it `403 forbidden` with the reason
  `confirmation_declined` until the row expires;
- otherwise the newest open row of that request is named again, or a new one is stored (`TTL`, with the decisive fields
  of the body the person sees before deciding, `decisive`: whether a held message is allowed or a confirmation
  switched off is in the body, not in the target), and the request is
  refused `403 confirmation_required` with `{confirmation_id, expires_at}`: the person confirms it in the web client
  (`POST /v1/me/step-confirmations/{id}/confirm`, a passkey assertion, `routes`) or declines it, and the agent repeats
  the identical request within the expiry.

A request the hub cannot decide yet, as a membership log of the user is still to be verified after a start
(`agent_hub.orgs.logs.LaterLogs`), is refused `503 unavailable` with `Retry-After: 1` before a confirmation is stored
or consumed, so none is spent on a request the route would then refuse.

An account without an active passkey has no person's authenticator: nobody could confirm, so the gate asks nothing and
admits the agent with full access, a local one and the hosted orchestrator alike (`Outcome.NO_PASSKEY`, ADR-5003). Such
an account has a hosted orchestrator too: its agent confirms the pairing (`agent_hub.agents.routes`). Any other agent
paired to a session never comes here, its refusal stands before (`agents.scope.steps_confirmable`).

One step carries more than the consent: an act of the person on GitHub (`ACT`, ADR-3819), whose request only the
person's own identity may sign. Its confirmation holds the act in plain words (`act`, `personacts.models.asked`), which
the person sees in place of the decisive fields. The person's browser seals and signs the device request for exactly
that act and sends it with the confirmation (`person.confirm`), and the route takes it from the used confirmation
(`envelope_of`). So the agent never holds a request it could send for another act, and the central executor's check of
the person's signature stays as it is. Without a confirmation there is no envelope, so the route refuses an agent of an
account without a passkey, and every agent while the feature is off.

Every stored, consumed, confirmed and declined confirmation is audited as `auth.step_confirmation` with its `step`, the
method and the route template, naming the agent; the hub never deletes a row (rule E-66, history of the migration
`20261219174500_step_confirmation`). Every statement reads the partial index of the request
(`step_confirmation_request`) or the primary key (ADR-1191).
"""

from __future__ import annotations

import enum
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.agents.scope import AGENT_PROVEN_STEPS
from agent_hub.agents.store import has_passkey
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.orgs.logs import LATER
from agent_hub.stepconfirm.agent import spend

Connection = psycopg.Connection[Any]
TTL = timedelta(minutes=5)
"""How long the person may confirm a stored request and the agent may repeat it once it is confirmed."""
AUDIT = "auth.step_confirmation"
TARGET_BYTES = 1024
"""The longest concrete target (path and query) the gate binds; a longer one is `400 request_invalid`."""
PRINTABLE = frozenset(range(0x21, 0x7F))
"""The bytes of a target: printable ASCII without the space, as the contract's `target` pattern names them."""
DECLINED = {"reason": "confirmation_declined"}
"""The detail of the refusal of a request the person declined, until its row expires."""
USED_KEY = "agent_hub.step_confirmation"
"""The scope key under which the pipeline keeps the confirmation this very request used (`admit`), for `ACT`."""
FIELDS_MAX = 16
"""The decisive fields of one body the person is shown at most (`decisive`); more than a gated body carries."""
SAFE_INTEGER = 2**53 - 1
"""The largest integer a decisive field keeps: the web client shows it exactly (a JavaScript number)."""
FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ACT = ("POST", "/v1/orgs/{org}/person-acts")
"""The step whose confirmation names an act and takes its sealed request (module docstring)."""
DEFAULTS: Mapping[tuple[str, str], Mapping[str, Any]] = {}
"""The decisive fields a gated route's handler fills in when the body leaves them out: the person sees what the
request decides, also what the agent did not send. No step has one since the confirmation of an agent is none any more
(ADR-5003); `tests/platform/hub/stepconfirm` holds it equal to every optional boolean or integer field of the request
contract of each step."""


def _decisive_value(value: object) -> bool:
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, int):
        return abs(value) <= SAFE_INTEGER
    return isinstance(value, str) and UUID_TEXT.fullmatch(value) is not None


def decisive(body: bytes, defaults: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The decisive fields of a request's body, which the person sees before confirming it (what a step
    decides may stand in its body, not in its target): every top-level field of a JSON object body whose value is a
    boolean, an integer, null or a UUID, then each of the route's `defaults` the body leaves out, as the handler fills
    it in, at most `FIELDS_MAX`. Text and
    nested values are left out, so no secret reaches the list; the confirmation stays bound to the SHA-256 of the
    exact body. A body that is no JSON object has none."""
    try:
        parsed = json.loads(body) if body else None
    except (ValueError, RecursionError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    found: dict[str, Any] = {}
    for name, value in parsed.items():
        if len(found) == FIELDS_MAX:
            break
        if FIELD_NAME.fullmatch(name) and _decisive_value(value):
            found[name] = value
    for name, value in (defaults or {}).items():
        if name not in parsed and len(found) < FIELDS_MAX:
            found[name] = value
    return found


_REQUEST = "user_id = %s AND agent_id = %s AND method = %s AND target = %s AND request_sha256 = %s AND used_at IS NULL"
_CONSUME = (
    "UPDATE hub.step_confirmation SET used_at = %s WHERE id = (SELECT id FROM hub.step_confirmation"
    f" WHERE {_REQUEST} AND outcome = 'confirmed' AND expires_at > %s ORDER BY created_at, id LIMIT 1 FOR UPDATE)"
    " AND used_at IS NULL AND EXISTS"
    " (SELECT 1 FROM hub.agent a WHERE a.id = step_confirmation.agent_id AND a.state = 'active')"
    " RETURNING id, proven_agent, proof_id"
)
"""Also bound to the agent being active now: a revocation ends the confirmations its agent has not used (ADR-4880)."""
_PENDING = (
    f"SELECT id, expires_at, outcome FROM hub.step_confirmation WHERE {_REQUEST}"
    " AND outcome IS DISTINCT FROM 'confirmed' AND expires_at > %s ORDER BY created_at DESC, id DESC LIMIT 1"
)
_INSERT = (
    "INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256, fields,"
    " created_at, expires_at, act) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_ENVELOPE = (
    "SELECT envelope FROM hub.step_confirmation WHERE id = %s AND user_id = %s AND envelope IS NOT NULL"
    " AND used_at IS NOT NULL"
)
"""The request the person's browser sealed with the confirmation this request used, by its primary key."""


class Outcome(enum.Enum):
    """What `admit` decided for a request it did not refuse."""

    ADMITTED = "admitted"
    """A confirmation of the person was consumed: the route runs."""
    NO_PASSKEY = "no_passkey"
    """The account has no active passkey, so nobody to ask: the route runs for its agent with full access."""


@dataclass(frozen=True)
class Step:
    """One request of an agent on a step of the person: what the person's confirmation is bound to."""

    method: str
    route: str
    target: str
    request_sha256: bytes
    fields: dict[str, Any] = field(default_factory=dict)
    """The decisive fields of the body the person sees (`decisive`)."""
    act: dict[str, Any] | None = None
    """The act of the person the request asks for (`ACT`); null for every other step."""

    @classmethod
    def of(cls, method: str, route: str, raw_path: bytes, query: bytes, body: bytes) -> Step:
        """The step of a request: its method, route template, concrete target (the path as the agent sent it, still
        percent-encoded, and `?query` when it has one) and the SHA-256 of its exact body. A target of other bytes than
        printable ASCII, or longer than `TARGET_BYTES`, is `400 request_invalid`: the person confirms exactly the
        target the agent sent, and the contract's `target` names only those bytes."""
        raw = raw_path + (b"?" + query if query else b"")
        if len(raw) > TARGET_BYTES or not set(raw) <= PRINTABLE:
            raise HubError("request_invalid")
        target = raw.decode("ascii")
        digest = hashlib.sha256(body).digest()
        if (method, route) == ACT:
            return cls(method=method, route=route, target=target, request_sha256=digest, act=_asked(body))
        fields = decisive(body, DEFAULTS.get((method, route)))
        return cls(method=method, route=route, target=target, request_sha256=digest, fields=fields)


def _asked(body: bytes) -> dict[str, Any]:
    """The act of the body in plain words; a body out of form is refused before the person is asked anything."""
    from agent_hub.personacts.models import asked  # noqa: PLC0415 - only for that one step

    return asked(body)


def envelope_of(connection: Connection, user: UUID, used: UUID | None) -> dict[str, Any] | None:
    """The person's sealed request of the confirmation this request of the agent used (`USED_KEY`), None without one: a
    confirmation an earlier request used gives nothing, also when the hub refused that request afterwards."""
    if used is None:
        return None
    row = connection.execute(_ENVELOPE, (used, user)).fetchone()
    return None if row is None else dict(row[0])


def raw_path(scope: Any) -> bytes:
    """The path of an ASGI request as it came, still percent-encoded (`raw_path`; the encoded `path` without it)."""
    found = scope.get("raw_path")
    if isinstance(found, bytes):
        return found.split(b"?", 1)[0]
    return str(scope.get("path", "")).encode("utf-8")


def audit(
    connection: Connection,
    *,
    user: UUID,
    confirmation: UUID,
    step: str,
    method: str,
    route: str,
    agent: UUID,
    now: datetime,
    acting: bool,
) -> None:
    """`auth.step_confirmation` of one confirmation: `step` `requested`, `used` (the agent acts, `acting`), or
    `confirmed`, `declined` (the person); the confirmation is the target, its agent named in the detail."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            target_kind="step_confirmation",
            target_id=str(confirmation),
            detail={"step": step, "method": method, "route": route, "agent": str(agent)},
            agent_id=agent if acting else None,
        ),
    )


def admit(
    context: HubContext, user: UUID, agent: UUID, step: Step, keep: Callable[[UUID], None] | None = None
) -> Outcome:
    """The gate for one request of an agent on a step of the person (module docstring): `Outcome.ADMITTED` after it
    consumed the person's confirmation, `Outcome.NO_PASSKEY` for an account without a passkey; else it refuses with
    `403 confirmation_required` (a stored or named open confirmation) or `403 forbidden` (a declined one). `keep`
    takes the confirmation this request used."""
    now = context.clock()
    notices: list[Notification] = []
    refusal = _admit(context, user, agent, step, now, keep, notices)
    if isinstance(refusal, Outcome):
        publish_rows(notices, context.pool)
        return refusal
    raise refusal


def _admit(  # noqa: PLR0917 - one request, its time and what its use leaves for after the commit
    context: HubContext,
    user: UUID,
    agent: UUID,
    step: Step,
    now: datetime,
    keep: Callable[[UUID], None] | None,
    notices: list[Notification],
) -> Outcome | HubError:
    """`admit` in its transaction: the outcome, or the refusal to raise once the stored confirmation is committed."""
    with transaction(context.pool) as connection:
        if not has_passkey(connection, user):
            return Outcome.NO_PASSKEY
        LATER.require_known(connection, user)
        request = (user, agent, step.method, step.target, step.request_sha256)
        used = connection.execute(_CONSUME, (now, *request, now)).fetchone()
        if used is not None:
            audit(
                connection,
                user=user,
                confirmation=used[0],
                step="used",
                method=step.method,
                route=step.route,
                agent=agent,
                now=now,
                acting=True,
            )
            if used[1] is not None:
                own = (step.method, step.target, step.request_sha256)
                notices += spend(connection, user, used[0], (used[1], used[2]), own, now)
            if keep is not None:
                keep(used[0])
            return Outcome.ADMITTED
        found = connection.execute(_PENDING, (*request, now)).fetchone()
        if found is not None and found[2] == "declined":
            return HubError("forbidden", detail=dict(DECLINED))
        if found is None:
            ident, expires = UUID(uuid7(int(now.timestamp() * 1000))), now + TTL
            connection.execute(
                _INSERT,
                (
                    ident,
                    *request[:3],
                    step.route,
                    step.target,
                    step.request_sha256,
                    Jsonb(step.fields),
                    now,
                    expires,
                    None if step.act is None else Jsonb(step.act),
                ),
            )
            audit(
                connection,
                user=user,
                confirmation=ident,
                step="requested",
                method=step.method,
                route=step.route,
                agent=agent,
                now=now,
                acting=True,
            )
        else:
            ident, expires = found[0], found[1]
        detail: dict[str, Any] = {"confirmation_id": str(ident), "expires_at": format_time(expires)}
        if (step.method, step.route) in AGENT_PROVEN_STEPS:
            detail["agent_proof"] = True
        return HubError("confirmation_required", detail=detail)
