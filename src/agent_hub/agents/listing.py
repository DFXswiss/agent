"""The paged list of a user's agents (`GET /v1/me/agents` with `state`, `before` or `limit`; 11-agent-access.md section
4, contracts/changes/LISTS-ACCOUNT.md).

One page of `agent_hub.agents.store.list_agents` with the total of the list (`agent_hub.events.totals`): of every agent
of the user, or with `state` of one half of the list as the settings show it - the `live` agents (`active`, or
`confirmed` before the claim deadline) or the `ended` ones (`revoked` or `expired`).

The live agents of a user are few while the ended ones grow with every orchestrator session, so the live ones have
their own partial index `agent_user_live`: their page never reads past the revoked ones, only past the expired ones,
which were confirmed and never claimed. The ended ones are read from the user's range of `agent_user`, which skips only
the few live rows. An agent that ends between two pages leaves the live ones, and the ended ones show it only when the
cursor has not passed its time of creation.

With `sort` the page has the order asked for, the newest or the oldest first (`agent_hub.events.views`), from the same
two indexes. A cursor of the oldest first belongs to its `state`: used for another half it would skip agents without a
word. The cursor of the newest first is the one of before `sort`, which names no `state` (LISTS-VIEWS-ACCOUNT).

`live_held` says on every page whether any live agent of the user holds a copy of the user's identity: the dialog that
disconnects every agent names it (ADR-082 section 4), whatever the page holds.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.store import LISTED_COLUMNS, listed
from agent_hub.events import paging, totals, views

LIVE, ENDED = "live", "ended"
STATES = (LIVE, ENDED)
LIVE_WHERE = "user_id = %(user)s AND state IN ('confirmed', 'active') AND (state = 'active' OR expires_at > %(now)s)"
"""The first condition on `state` is the one of the partial index `agent_user_live`, as it stands there."""
WHERE = {
    None: "user_id = %(user)s",
    LIVE: LIVE_WHERE,
    ENDED: "user_id = %(user)s AND (state = 'revoked' OR (state = 'confirmed' AND expires_at <= %(now)s))",
}
HELD = f"SELECT 1 FROM hub.agent WHERE {LIVE_WHERE} AND held_identity LIMIT 1"


def page_agents(
    connection: psycopg.Connection[Any],
    user: UUID,
    now: datetime,
    *,
    state: str | None,
    window: paging.Window,
    asked: views.View = views.PLAIN,
) -> dict[str, Any]:
    """The paged answer (module docstring): `{agents, next_before, total, live_held}`, in the order `asked`, which made
    `window`."""
    values = {"user": user, "now": now}
    listing = totals.Listing(table="hub.agent", columns=LISTED_COLUMNS, where=WHERE[state])
    page = totals.read(connection, listing, values, window, oldest=asked.sort == views.OLDEST, mark=asked.mark)
    held = connection.execute(HELD, values).fetchone()
    return {"agents": listed(connection, page.rows, now), **page.extra(), "live_held": held is not None}
