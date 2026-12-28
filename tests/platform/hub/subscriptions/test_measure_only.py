"""U-HUB-subscriptions (ADR-090 section 3): a further subscription whose use is "measure only" (no organization, no
pool) has no use mirror, so no device is told about it in `GET /v1/device/state` `subscriptions.shared` - neither a
device of an organization nor a platform device serving the operator's pool -, also after a use that allowed it was
switched back to "measure only". Its owner still lists it."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.subscriptions import store
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.outcome_support import seen

KIND = "claude_subscription"


def put(desk: Desk, owner: Actor, *, version: int = 1, record_id: str | None = None, **use: Any) -> str:
    record = desk.record(owner, KIND, record_id=record_id or uuid7(), version=version)
    body: Json = {"record": record, "expected_version": version - 1}
    if use:
        body["use"] = use
    response = owner.browser.put(f"/v1/subscriptions/{record['header']['id']}", json=body)
    assert response.status_code == 200, response.text
    return str(record["header"]["id"])


def told(desk: Desk) -> list[Json]:
    """What the organization's device is told."""
    return list(desk.client(desk.scene.device).get("/v1/device/state").json()["subscriptions"]["shared"])


def told_everywhere(desk: Desk) -> list[dict[str, Any]]:
    """What a platform device serving the operator's pool and the organization would be told: the owner holds the
    platform role `operator` and the organization is granted the operator's pool."""
    platform = SimpleNamespace(operator_subscribed=lambda _org: True, has_role=lambda _user, _role: True)
    with desk.hub.pool.connection() as connection:
        return store.shared_for(connection, UUID(desk.scene.device.id), [desk.scene.org], cast(Any, platform))


def mirror(desk: Desk, record_id: str) -> list[tuple[Any, ...]]:
    return desk.world.rows("SELECT pool, orgs FROM hub.subscription_use WHERE credential_id = %s", record_id)


def test_a_measure_only_subscription_is_told_to_no_device(desk: Desk) -> None:
    writer, org = desk.scene.writer, desk.scene.org
    explicit = put(desk, writer, pool=False, orgs=[])
    default = put(desk, writer)  # a new subscription without `use`
    assert mirror(desk, explicit) == mirror(desk, default) == []
    assert told(desk) == []
    assert told_everywhere(desk) == []
    # shared with the organization and the pool, then switched back to measure only
    switched = put(desk, writer, pool=True, orgs=[org])
    assert told(desk) == [{"subscription_id": switched, "owner_id": writer.id, "orgs": [org]}]
    assert told_everywhere(desk) == [{"subscription_id": switched, "owner_id": writer.id, "orgs": [org]}]
    put(desk, writer, version=2, record_id=switched, pool=False, orgs=[])
    assert mirror(desk, switched) == []
    assert told(desk) == []
    assert told_everywhere(desk) == []
    # the owner still lists all three
    seen(desk.hub)
    listed = writer.browser.get("/v1/me/subscriptions").json()["subscriptions"]
    assert {explicit, default, switched} <= {item["id"] for item in listed}
