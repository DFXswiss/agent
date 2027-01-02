"""Routes of the person's step confirmations (ADR-1750 gap G1; feature `step_confirmation`; `person`):

- `GET /v1/me/step-confirmations` (`user`): the user's open confirmations, for the web client and the user's agents;
  with `before` or `limit` one page of them with `next_before` and `total`; `sort` chooses the order
  (`agent_hub.events.views`) and asks for a page as well.
- `POST /v1/me/step-confirmations/search` (`user`): one page of those that hold a text, without a `total`; it reads
  only, and the text goes in the body so that no log holds it.
- `POST /v1/me/step-confirmations/{confirmation_id}/confirm` (`user`): the person's confirmation with a fresh passkey
  assertion (a browser session only), or `proof`, the own proof of the agent with full access whose request it is, for
  a step of `agents.scope.AGENT_PROVEN_STEPS` (`agent_hub.stepconfirm.agent`, ADR-5003).
- `POST /v1/agent/step-confirmations/{confirmation_id}/proof` (`agent`): the challenge of that proof.
- `POST /v1/me/step-confirmations/{confirmation_id}/decline` (`user`): the person's or an agent's decline.

Off, none of them exists. The gate that stores and consumes the confirmations is in the request pipeline
(`agent_hub.stepconfirm.gate`, `agent_hub.http.pipeline`), never in a handler.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.fields import B64u64, Empty, Strict, Uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.features import STEP_CONFIRMATION
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.me.recovery_code import RecoveryAssertion
from agent_hub.stepconfirm import agent, person
from agent_hub.workgroups.routes import path_id

router = HubRouter()
PATH = "/v1/me/step-confirmations"
AGENT_PATH = "/v1/agent/step-confirmations/{confirmation_id}/proof"


class AgentProof(Strict):
    """The agent's signature over the statement of its challenge (`agent_hub.agents.proof`)."""

    proof_id: Uuid7
    signature: B64u64


class ConfirmRequest(Strict):
    """`{proof}` of an agent, or `{assertion, request?}` of the person: a passkey assertion over the challenge of a
    `POST /v1/me/recovery/begin` ceremony, and for an act of the person on GitHub the device request the person's
    browser sealed for it (`gate.ACT`)."""

    assertion: RecoveryAssertion | None = None
    request: dict[str, Any] | None = None
    proof: AgentProof | None = None


def _open(context: HubContext, user: UUID, window: paging.Window, asked: views.View) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return person.open_confirmations(connection, user, context.clock(), window, asked)


@router.get(PATH, auth="browser", right="user", read_resource="me.step_confirmations", feature=STEP_CONFIRMATION)
async def get_step_confirmations(
    context: Context,
    principal: CurrentPrincipal,
    *,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    asked = views.view(sort)
    window = views.window(asked, before, limit, person.LIST_LIMIT, UUID)
    return await asyncio.to_thread(_open, context, cast(UUID, principal.principal_id), window, asked)


@router.post(PATH + "/search", auth="browser", right="user", feature=STEP_CONFIRMATION)
async def post_step_confirmations_search(
    context: Context, principal: CurrentPrincipal, body: views.Search
) -> dict[str, Any]:
    asked = views.view(body.sort, body.q)
    window = views.window(asked, body.before, str(body.limit), person.LIST_LIMIT, UUID)
    return await asyncio.to_thread(_open, context, cast(UUID, principal.principal_id), window, asked)


@router.post(PATH + "/{confirmation_id}/confirm", auth="browser", right="user", feature=STEP_CONFIRMATION)
async def post_step_confirmation_confirm(
    context: Context, principal: CurrentPrincipal, confirmation_id: str, body: ConfirmRequest
) -> dict[str, Any]:
    user, ident = cast(UUID, principal.principal_id), path_id(confirmation_id)
    if (body.assertion is None) == (body.proof is None) or (body.proof is not None and body.request is not None):
        raise HubError("request_invalid")
    if (principal.kind == "agent") != (body.proof is not None):
        # an assertion is the person's gesture, which no agent hands in; a proof is an agent's
        raise HubError("forbidden")
    if body.proof is not None:
        proof_id = UUID(body.proof.proof_id)
        return await asyncio.to_thread(person.confirm_proven, context, principal, ident, proof_id, body.proof.signature)
    assertion = cast(RecoveryAssertion, body.assertion)
    return await asyncio.to_thread(person.confirm, context, user, ident, assertion, body.request)


@router.post(AGENT_PATH, auth="agent", right="agent", feature=STEP_CONFIRMATION)
async def post_step_confirmation_proof(
    context: Context, principal: CurrentPrincipal, confirmation_id: str, _body: Empty
) -> dict[str, Any]:
    ident = path_id(confirmation_id)

    def issue() -> dict[str, Any]:
        with transaction(context.pool) as connection:
            return agent.issue(connection, principal, ident, context.clock())

    return await asyncio.to_thread(issue)


@router.post(PATH + "/{confirmation_id}/decline", auth="browser", right="user", feature=STEP_CONFIRMATION)
async def post_step_confirmation_decline(
    context: Context, principal: CurrentPrincipal, confirmation_id: str, _body: Empty
) -> dict[str, Any]:
    user, ident = cast(UUID, principal.principal_id), path_id(confirmation_id)
    return await asyncio.to_thread(person.decline, context, user, ident)
