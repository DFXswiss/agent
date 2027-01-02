"""The routes of the operations page (03-api.md section 4.17, 08-monitoring.md section 8, ADR-4753).

| Route | Right |
|---|---|
| `GET /v1/platform/operations` | `platform:admin` |
| `POST /v1/platform/operations/search` | `platform:admin` |

`order` is `state` (the worst first) or `kind`, `limit` at most `store.LISTED_MAX`. The answer comes from the stored
rows alone (`agent_hub.ops.store.read`): `as_of`, the number of items per colour as the writers kept it (`summary`, null
while none holds), the items in the asked order and whether more exist (`truncated`). Both are read from one snapshot
(`agent_hub.db.snapshot`), so the numbers and the items are of the same pass. Without the right it is `403 forbidden`
before anything of the items is read.

The search answers the same over the items that fit it (`store.Search`), chosen among all of them before `limit` cuts:
`truncated` then says whether more of them fit, and `summary` stays that of all items. Its text stands in the signed
body, as in every search of a list (`agent_hub.events.views`, LISTS-VIEWS), so no address and no log holds it. It reads
only; `kinds`, `states` and `rules` are the codes whose words, which only the client knows, hold the text, and
`numbered` is the text as a name and its bare number where it reads like the client's label of one.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Query
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.auth.keys import Principal
from agent_hub.db import snapshot
from agent_hub.events import views
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.ops import store
from agent_hub.platform.fleet import require_admin

router = HubRouter()
Order = Literal["state", "kind"]
CODES_MAX = 200
"""The most codes of one sort a search names: more than there are kinds, states or rules."""
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Rule = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,127}$")]
Numbered = Annotated[
    str, StringConstraints(max_length=views.TEXT_MAX, pattern=r"^[^\x00-\x1f\x7f-\x9f]*[0-9]$", strict=True)
]
"""A name and its bare number, or the number alone."""


class SearchBody(Strict):
    """The body of a search (module docstring); `q` is checked by `agent_hub.events.views`."""

    q: str
    numbered: Numbered = ""
    order: Order = "state"
    limit: int = Field(default=store.LISTED_MAX, ge=1, le=store.LISTED_MAX)
    kinds: list[Code] = Field(default_factory=list, max_length=CODES_MAX)
    states: list[Code] = Field(default_factory=list, max_length=CODES_MAX)
    rules: list[Rule] = Field(default_factory=list, max_length=CODES_MAX)


async def _read(
    context: HubContext, principal: Principal, order: str, limit: int, search: store.Search | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)

    def work(connection: store.Connection) -> dict[str, Any]:
        require_admin(connection, user)
        # read once the snapshot stands: the time of a request that waited for its connection is older than the rows
        return store.read(connection, context.clock(), order=order, limit=limit, search=search)

    return await asyncio.to_thread(snapshot.read, context.pool, work)


@router.get("/v1/platform/operations", auth="browser", right="platform:admin", read_resource="platform.operations")
async def get_operations(
    context: Context,
    principal: CurrentPrincipal,
    order: Annotated[Order, Query()] = "state",
    limit: Annotated[int, Query(ge=1, le=store.LISTED_MAX)] = store.LISTED_MAX,
) -> dict[str, Any]:
    return await _read(context, principal, order, limit)


@router.post("/v1/platform/operations/search", auth="browser", right="platform:admin")
async def search_operations(context: Context, principal: CurrentPrincipal, body: SearchBody) -> dict[str, Any]:
    text = views.view(None, body.q).text
    search = store.Search(text, body.kinds, body.states, body.rules, body.numbered)
    return await _read(context, principal, body.order, body.limit, search)
