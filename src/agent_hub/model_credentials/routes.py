"""Routes of the model-access records only the central executor opens (ADR-1027; ADR-538 sections 1 to 4, E-62).

| Route | Right |
|---|---|
| `GET /v1/me/model-credentials` | `user`: the metadata of the caller's records and the central executors to seal to |
| `PUT /v1/me/model-credentials/{kind}` | `user`: a new version of the caller's record of `kind` (author = the caller) |
| `DELETE /v1/me/model-credentials/{kind}` | `user`: hide the caller's record of `kind` (never deleted, E-66) |
| `GET /v1/device/model-credentials/{owner}/{kind}` | `device`: a valid central executor the record is sealed to |
| `PUT /v1/device/model-credentials/{owner}/{kind}` | `device`: a valid central executor answering `model.login` |

Every route belongs to the feature `multi_agent` (`agent_hub.features`): while it is off the routes do not exist. The
rules live in `agent_hub.model_credentials.store`; a runner device never reads or writes such a record (`403
forbidden`) and gets no change notice or hint of one. Unknown kinds are `404 not_found` (`403 forbidden` for a device
write); a malformed owner is `404 not_found` for a read and `403 forbidden` for a write.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from pydantic import ConfigDict, Field

from agent_hub.central import store as central
from agent_hub.credentials.records import Author, device_key
from agent_hub.credentials.routes import RecordBody, user_author
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.model_credentials import store as central_records
from agent_hub.models import listnames
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.requests.store import authorizes_write

router = HubRouter()
FEATURE = "multi_agent"
UUID7 = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"


class DeviceBody(RecordBody):
    """Body of `PUT /v1/device/model-credentials/{owner}/{kind}`: the `model.login` request it answers."""

    model_config = ConfigDict(extra="forbid")
    request_id: Annotated[str, Field(pattern=UUID7)]


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


def _kind(kind: str, *, write: bool = False) -> str:
    if kind not in central_records.KINDS:
        raise HubError("forbidden" if write else "not_found")
    return kind


def _owner(text: str, *, write: bool) -> UUID:
    found = parse_id(text)
    if found is None:
        raise HubError("forbidden" if write else "not_found")
    return found


@router.get(
    "/v1/me/model-credentials", auth="browser", right="user", read_resource="me.model_credentials", feature=FEATURE
)
async def get_model_credentials(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, root = user_id(principal), context.config.platform_root_key

    def work(connection: Any) -> dict[str, Any]:
        return {
            "credentials": central_records.list_meta(connection, user, root),
            "executors": central_records.executor_keys(connection, root),
        }

    return await _in_transaction(context, work)


@router.put("/v1/me/model-credentials/{kind}", auth="browser", right="user", feature=FEATURE)
async def put_model_credential(
    context: Context, principal: CurrentPrincipal, kind: str, body: RecordBody
) -> dict[str, Any]:
    user, found_kind, now = user_id(principal), _kind(kind), context.clock()

    def work(connection: Any) -> int:
        return central_records.put(
            connection,
            owner=user,
            kind=found_kind,
            record=body.record,
            expected_version=body.expected_version,
            author=user_author(connection, principal),
            now=now,
            root_key=context.config.platform_root_key,
        )

    version = await _in_transaction(context, work)
    _listed(user)
    return {"version": version}


def _listed(owner: UUID) -> None:
    """After the commit of a write of the owner's record: whether the owner holds a usable one decides what the
    owner's stored model lists offer, so they are computed again (ADR-5092; memory only, no statement)."""
    listnames.named(users=(owner,))


@router.delete("/v1/me/model-credentials/{kind}", auth="browser", right="user", feature=FEATURE)
async def delete_model_credential(context: Context, principal: CurrentPrincipal, kind: str) -> dict[str, Any]:
    user, found_kind, now = user_id(principal), _kind(kind), context.clock()
    owner = Author(id=user, kind="user", sig_public=b"")
    await _in_transaction(context, lambda c: central_records.remove(c, owner=owner, kind=found_kind, now=now))
    _listed(user)
    return {}


@router.get(
    "/v1/device/model-credentials/{owner}/{kind}",
    auth="device",
    right="device",
    read_resource="device.model_credential",
    feature=FEATURE,
)
async def get_device_model_credential(
    context: Context, principal: ActiveDevice, owner: str, kind: str
) -> dict[str, Any]:
    device, owner_id = device_id(principal), _owner(owner, write=False)
    root = context.config.platform_root_key
    record = await _in_transaction(
        context, lambda c: central_records.for_executor(c, device, owner_id, _kind(kind), root)
    )
    return {"record": record}


@router.put("/v1/device/model-credentials/{owner}/{kind}", auth="device", right="device", feature=FEATURE)
async def put_device_model_credential(
    context: Context, principal: ActiveDevice, owner: str, kind: str, body: DeviceBody
) -> dict[str, Any]:
    device, owner_id, now = device_id(principal), _owner(owner, write=True), context.clock()
    found_kind, root = _kind(kind, write=True), context.config.platform_root_key

    def work(connection: Any) -> int:
        if not central.is_executor(connection, device, root) or not authorizes_write(
            connection, device, owner_id, request_id=UUID(body.request_id), kind=found_kind, now=now
        ):
            raise HubError("forbidden")
        author = Author(id=device, kind="device", sig_public=device_key(connection, device))
        return central_records.put(
            connection,
            owner=owner_id,
            kind=found_kind,
            record=body.record,
            expected_version=body.expected_version,
            author=author,
            now=now,
            root_key=root,
        )

    version = await _in_transaction(context, work)
    _listed(owner_id)
    return {"version": version}
