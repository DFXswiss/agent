"""Routes of the dates area (03-api.md section 4.6.13; ADR-906 section 5, work package WM-09). The route belongs to the
feature `work_management`: while it is off in the hub's environment the app is built without it
(`agent_hub.http.routing.served_routes`), so its path is answered like any unknown path.

- `GET /v1/orgs/{org}/topics/{topic}/timeline` (`org:member`): the timeline the hub computes
  (`agent_hub.dates.timeline`) - `parent`, `from`, `to`, `tz`, `cursor`, `limit`.

Unknown, malformed and forbidden IDs answer `404 not_found` alike; a malformed parameter is `400 request_invalid`
with its pointer, checked before anything is read.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub.dates import timeline
from agent_hub.events.routes import parse_count
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.tasks import reader
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def _timeline(context: HubContext, user: UUID, org: UUID, topic: UUID, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return timeline.timeline(connection, user, org, topic, **options)


@router.get(
    "/v1/orgs/{org}/topics/{topic}/timeline",
    auth="browser",
    right="org:member",
    read_resource="org.topic.timeline",
    feature=WORK_MANAGEMENT,
)
async def get_timeline(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    topic: str,
    *,
    parent: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    tz: str | None = None,
    cursor: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    """The timeline of a topic (`agent_hub.dates.timeline`); `from` and `to` are the window's days, `tz` the reader's
    time zone (`agent_hub.tasks.reader`)."""
    user = cast(UUID, principal.principal_id)
    options = reader.reading(tz, context.clock())
    count = parse_count(limit, timeline.PAGE_DEFAULT, 1, timeline.PAGE_MAX)
    timeline.window(start, end, options)
    return await asyncio.to_thread(
        _timeline,
        context,
        user,
        path_id(org),
        path_id(topic),
        parent=parent,
        shown_from=start,
        shown_to=end,
        cursor=cursor,
        limit=count,
        options=options,
    )
