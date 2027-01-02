"""The person's side of the step confirmations (ADR-1750 gap G1; `gate` stores and consumes them).

- `open_confirmations` (`GET /v1/me/step-confirmations`): the user's open confirmations - undecided and unexpired -
  newest first, at most `LIST_LIMIT` (`cut` says whether more exist), or with `before` or `limit` one page of them
  (`agent_hub.events.paging`) with `next_before` and `total`, counted in the statement of the page (`tally`); a page
  takes the order and a search in the method, the route and the target, which names no total (`agent_hub.events.views`).
  For the web client and for the user's agents alike, each with the agent whose request it is, the step (method and
  route template), its concrete target, the decisive fields of its body (`gate.decisive`: what the person decides, for
  example `allow` or `confirm`) and its times.
- `confirm` (`POST /v1/me/step-confirmations/{id}/confirm {assertion}`, a browser session only; an agent confirms with
  its own proof, `confirm_proven`): the fresh passkey assertion of a `recovery_rotate` ceremony, checked exactly as
  before a further passkey is added (`agent_hub.auth.passkeys_manage.begin_add`: `recovery_code.take` consumes the
  caller's open ceremony in a commit of its own, one attempt per challenge, then `recovery_code.verify_assertion` checks
  it like a sign-in against an active passkey of the caller and keeps its counter); then the open, unexpired
  confirmation of the caller becomes `confirmed` with the confirming passkey (`proven_by`). A confirmation of another
  user or an unknown one is `404 not_found`, a decided or expired one `409 conflict`.
  For an act of the person on GitHub (`gate.ACT`) the body also carries `request`, the device request the person's
  browser sealed for exactly the shown act; without it, or with one for any other step, it is `400 request_invalid`
  before the ceremony is consumed. The pull request of the act is read anew, so the act meets fresh facts.
- `decline` (`POST /v1/me/step-confirmations/{id}/decline {}`, the person or an agent of the user: declining takes no
  capability): the open, unexpired confirmation becomes `declined`; the gate then refuses the request until it expires.

Both decisions are audited as `auth.step_confirmation` (`gate.audit`); the rows stay (rule E-66).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.auth.keys import Principal
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.http.context import HubContext
from agent_hub.me import recovery_code
from agent_hub.me.recovery_code import RecoveryAssertion
from agent_hub.orgs.routes import parse_id
from agent_hub.personacts import outside
from agent_hub.requests.store import envelope_too_large
from agent_hub.stepconfirm import agent
from agent_hub.stepconfirm.gate import audit

Connection = psycopg.Connection[Any]
LIST_LIMIT = 50
"""The open confirmations an answer without `before` and `limit` lists at most (there are rarely more than one or
two)."""
_COLUMNS = "id, agent_id, method, route, target, created_at, expires_at, fields, act"
_SOURCE = views.Source(
    table="hub.step_confirmation",
    columns=_COLUMNS,
    where="user_id = %(user)s AND outcome IS NULL AND expires_at > %(now)s",
    at="expires_at",
    keys=("id",),
    searched=("method", "route", "target"),
)
"""The open confirmations and their order: the range of the partial index `step_confirmation_open`, which holds nothing
else, so the page and the total read only what they answer. The person sees every column of the own ones."""
_ROW = f"SELECT {_COLUMNS}, outcome FROM hub.step_confirmation WHERE id = %s AND user_id = %s FOR UPDATE"


def _view(row: tuple[Any, ...]) -> dict[str, Any]:
    ident, agent, method, route, target, created, expires, fields, act = row[:9]
    return {
        "confirmation_id": str(ident),
        "agent_id": str(agent),
        "method": method,
        "route": route,
        "target": target,
        "created_at": format_time(created),
        "expires_at": format_time(expires),
        "fields": dict(fields or {}),
        "act": act,
    }


def open_confirmations(
    connection: Connection, user: UUID, now: datetime, window: paging.Window, asked: views.View = views.PLAIN
) -> dict[str, Any]:
    """`GET /v1/me/step-confirmations` (module docstring) in the view `asked`, which made `window`."""
    page = views.read(connection, _SOURCE, {"user": user, "now": now}, window, asked)
    answer = {"confirmations": [_view(row) for row in page.rows], "cut": page.last is not None}
    if not window.paged:
        return answer
    return {**answer, **page.fields, **window.extra(page.last)}


def _open_row(connection: Connection, user: UUID, ident: UUID, now: datetime) -> tuple[Any, ...]:
    row = connection.execute(_ROW, (ident, user)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[9] is not None or row[6] <= now:
        raise HubError("conflict")
    return tuple(row)


def _decide(
    connection: Connection,
    user: UUID,
    row: tuple[Any, ...],
    *,
    outcome: str,
    proven_by: str | None,
    now: datetime,
    envelope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    connection.execute(
        "UPDATE hub.step_confirmation SET decided_at = %s, outcome = %s, proven_by = %s, envelope = %s WHERE id = %s",
        (now, outcome, proven_by, None if envelope is None else Jsonb(envelope), row[0]),
    )
    audit(
        connection,
        user=user,
        confirmation=row[0],
        step=outcome,
        method=row[2],
        route=row[3],
        agent=row[1],
        now=now,
        acting=False,
    )
    return {**_view(row), "outcome": outcome}


def _fits(context: HubContext, user: UUID, ident: UUID, envelope: dict[str, Any] | None, now: datetime) -> None:
    """The confirmation is open, and it carries a sealed request exactly when it is about an act (module docstring)."""
    with transaction(context.pool) as connection:
        act = _open_row(connection, user, ident, now)[8]
    if (act is None) != (envelope is None) or (envelope is not None and envelope_too_large(envelope)):
        raise HubError("request_invalid", detail={"pointers": ["/request"]})


def _read_anew(connection: Connection, user: UUID, row: tuple[Any, ...], now: datetime) -> None:
    act, org = row[8], parse_id(str(row[4]).split("/")[3])
    if act.get("number") is not None and org is not None:
        outside.moved(connection, user, org, act["repo"], act["number"], now=now)


def confirm(
    context: HubContext,
    user: UUID,
    ident: UUID,
    assertion: RecoveryAssertion,
    envelope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`POST /v1/me/step-confirmations/{id}/confirm` (module docstring): the consumed proof ceremony stays a commit of
    its own; the passkey's counter, the decision and its audit row share one."""
    now = context.clock()
    _fits(context, user, ident, envelope, now)
    proof = recovery_code.take(context, user, assertion, now)
    with transaction(context.pool) as connection:
        proven_by = recovery_code.verify_assertion(
            connection, context, user_id=user, assertion=assertion, ceremony=proof, now=now
        )
        row = _open_row(connection, user, ident, now)
        if envelope is not None:
            _read_anew(connection, user, row, now)
        return _decide(connection, user, row, outcome="confirmed", proven_by=proven_by, now=now, envelope=envelope)


def confirm_proven(
    context: HubContext, principal: Principal, ident: UUID, proof_id: UUID, signature: str
) -> dict[str, Any]:
    """`POST /v1/me/step-confirmations/{id}/confirm {proof}`: the agent with full access confirms its own request on a
    step of `agents.scope.AGENT_PROVEN_STEPS` (`agent_hub.stepconfirm.agent`)."""
    now, user = context.clock(), cast(UUID, principal.principal_id)
    agent_id = cast(UUID, principal.attributes["agent_id"])
    with transaction(context.pool) as connection:
        method, route = agent.decide(connection, principal, ident, proof_id, signature, now)
        audit(
            connection,
            user=user,
            confirmation=ident,
            step="confirmed",
            method=method,
            route=route,
            agent=agent_id,
            now=now,
            acting=True,
        )
        row = connection.execute(f"SELECT {_COLUMNS} FROM hub.step_confirmation WHERE id = %s", (ident,)).fetchone()
    return {**_view(tuple(row or ())), "outcome": "confirmed"}


def decline(context: HubContext, user: UUID, ident: UUID) -> dict[str, Any]:
    """`POST /v1/me/step-confirmations/{id}/decline` (module docstring)."""
    now = context.clock()
    with transaction(context.pool) as connection:
        row = _open_row(connection, user, ident, now)
        return _decide(connection, user, row, outcome="declined", proven_by=None, now=now)
