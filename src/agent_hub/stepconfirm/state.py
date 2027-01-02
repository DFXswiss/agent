"""The state of one step confirmation (ADR-1750 gap G1; feature `step_confirmation`; `gate` stores and consumes them).

`GET /v1/me/step-confirmations/{confirmation_id}` (`user`, like the list `GET /v1/me/step-confirmations`: the person's
browser session and every agent of the user) answers `{confirmation_id, state, expires_at}`. The list names the open
confirmations only, so one that left it may have been confirmed, declined or expired; an agent that waits for the
person's decision reads here which of them it was, and repeats its request only after `confirmed`.

`state` by the hub's clock, the first that holds:

- `used`: the confirmation admitted its one request (`used_at`);
- `expired`: its time is over, whatever the person decided, so it admits nothing any more;
- `confirmed` or `declined`: the person's decision (`outcome`);
- `open`: undecided.

A confirmation of another user, an unknown one and an ID of another form are `404 not_found`, as for the decisions
(`agent_hub.stepconfirm.person`). The read is one statement by the primary key: it locks and changes nothing. Like every
authenticated `GET` it is recorded in the read log (`read.me.step_confirmation`, `agent_hub.http.readlog`), where the
polls of one confirmation by one reader are one row and a count per window.

`agent_hub.stepconfirm.routes` adds the route to those of the area.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import STEP_CONFIRMATION
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.workgroups.routes import path_id

router = HubRouter()
PATH = "/v1/me/step-confirmations/{confirmation_id}"
STATEMENT = "SELECT outcome, expires_at, used_at FROM hub.step_confirmation WHERE id = %s AND user_id = %s"


def state_of(outcome: str | None, expires_at: datetime, used_at: datetime | None, now: datetime) -> str:
    """The state of a confirmation at `now` (module docstring)."""
    if used_at is not None:
        return "used"
    if expires_at <= now:
        return "expired"
    return outcome or "open"


def confirmation_state(context: HubContext, user: UUID, ident: UUID) -> dict[str, Any]:
    """The answer of the route for the confirmation `ident` of `user` (module docstring)."""
    with context.pool.connection() as connection:
        row = connection.execute(STATEMENT, (ident, user)).fetchone()
    if row is None:
        raise HubError("not_found")
    outcome, expires_at, used_at = row
    return {
        "confirmation_id": str(ident),
        "state": state_of(outcome, expires_at, used_at, context.clock()),
        "expires_at": format_time(expires_at),
    }


@router.get(PATH, auth="browser", right="user", read_resource="me.step_confirmation", feature=STEP_CONFIRMATION)
async def get_step_confirmation(context: Context, principal: CurrentPrincipal, confirmation_id: str) -> dict[str, Any]:
    user, ident = cast(UUID, principal.principal_id), path_id(confirmation_id)
    return await asyncio.to_thread(confirmation_state, context, user, ident)
