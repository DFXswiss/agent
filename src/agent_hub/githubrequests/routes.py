"""The route of the requests of an agent with full access to GitHub (ADR-5867).

- `POST /v1/device/requests/{id}/github-request` (`device_addressed`): `store.permit`, by a central executor directly
  before it sends the request. It answers `send` once, or `ended` with why not.

The request itself comes in by `POST /v1/device-requests` and ends by `POST /v1/device/requests/{id}/responses`
(`agent_hub.requests.routes`). No route waits for GitHub: each reads and writes the hub's own tables only (ADR-1191).
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from agent_hub.crypto.encoding import b64u_decode
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.githubrequests import store
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications.rules import publish_rows_async
from agent_hub.personacts.models import ProofBody
from agent_hub.requests import store as requests
from agent_hub.workgroups.routes import path_id

router = HubRouter()
PERMIT = "/v1/device/requests/{id}/github-request"


class PermitBody(ProofBody):
    """Body of `POST /v1/device/requests/{id}/github-request`: what goes to GitHub, without its query and never with its
    body, and the account and the record it goes with."""

    method: Literal["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
    path: Annotated[str, StringConstraints(pattern=r"^/[!-~]*$"), Field(min_length=1, max_length=2048)]


def _permit(context: HubContext, device: UUID, request: UUID, body: PermitBody) -> store.Answer:
    now, root = context.clock(), context.config.platform_root_key
    sent = store.Sent(body.method, body.path, body.account_id, b64u_decode(body.record_sig, 64))
    with context.pool.connection() as connection, connection.transaction():
        row = requests.asked_write(connection, device, request, now, kinds=(store.KIND,), root_key=root)
        return store.permit(connection, row, sent, now)


@router.post(PERMIT, auth="device", right="device_addressed")
async def permit_github_request(
    context: Context, principal: ActiveDevice, id: str, body: PermitBody
) -> dict[str, str | None]:
    answer = await asyncio.to_thread(_permit, context, device_id(principal), path_id(id), body)
    await publish_rows_async(context, list(answer.notices))
    return {"state": answer.state, "reason": answer.reason}
