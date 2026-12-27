"""U-HUB-subscriptions (ADR-090 section 3): the plaintext mirror of a further subscription's use, set with `PUT
/v1/subscriptions/{id}` `use`, and the subscriptions a device is told about in `GET /v1/device/state`
`subscriptions.shared` (by the one rule of the list, ADR-788: an organization it serves, or the operator's pool on a
platform device, and only owners whose `CK` it holds; each with the organizations it is released for)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import PROGRAM_PERSONAL
from agent_hub.subscriptions import store
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.orgs.support import Actor

KIND, SECOND = "claude_subscription", "openai_subscription"
both_programs = pytest.mark.parametrize("kind", [KIND, SECOND])


def _put(desk: Desk, owner: Actor, kind: str, *, version: int = 1, record_id: str | None = None, **use: Any) -> str:
    record = desk.record(owner, kind, record_id=record_id or uuid7(), version=version)
    body: Json = {"record": record, "expected_version": version - 1}
    if use:
        body["use"] = use
    response = owner.browser.put(f"/v1/subscriptions/{record['header']['id']}", json=body)
    assert response.status_code == 200, response.text
    return str(record["header"]["id"])


def _shared(desk: Desk, device: Actor) -> list[Json]:
    return list(desk.client(device).get("/v1/device/state").json()["subscriptions"]["shared"])


def _mirror(desk: Desk, record_id: str) -> list[tuple[Any, ...]]:
    return desk.world.rows("SELECT pool, orgs FROM hub.subscription_use WHERE credential_id = %s", record_id)


@both_programs
def test_the_use_mirror_is_set_kept_and_removed(desk: Desk, kind: str) -> None:
    writer, org = desk.scene.writer, desk.scene.org
    record_id = _put(desk, writer, kind, pool=False, orgs=[org, org])
    assert _mirror(desk, record_id) == [(False, [org])]
    _put(desk, writer, kind, version=2, record_id=record_id)  # without `use` the mirror stays
    assert _mirror(desk, record_id) == [(False, [org])]
    _put(desk, writer, kind, version=3, record_id=record_id, pool=False, orgs=[])
    assert _mirror(desk, record_id) == []
    _put(desk, writer, kind, version=4, record_id=record_id, pool=True, orgs=[])
    assert writer.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    assert _mirror(desk, record_id) == []


@both_programs
def test_a_member_who_sees_the_owner_cannot_write_the_shared_record(desk: Desk, kind: str) -> None:
    """ADR-754: a member of the organization sees another member's released subscription with its owner, and a write of
    the member's own record under its ID is `409 id_conflict`: the record, its version and its use stay the owner's."""
    writer, reader, org = desk.scene.writer, desk.scene.reader, desk.scene.org
    released = _put(desk, writer, kind, pool=False, orgs=[org])
    listed = reader.browser.get("/v1/me/subscriptions").json()["shared"]
    assert [(row["id"], row["owner_id"]) for row in listed] == [(released, writer.id)]
    before = desk.world.rows("SELECT owner_id::text, version FROM hub.credential WHERE id = %s", released)
    record = desk.record(reader, kind, record_id=released, version=2)
    body = {"record": record, "expected_version": 1, "use": {"pool": False, "orgs": []}}
    response = reader.browser.put(f"/v1/subscriptions/{released}", json=body)
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})
    assert desk.world.rows("SELECT owner_id::text, version FROM hub.credential WHERE id = %s", released) == before
    assert _mirror(desk, released) == [(False, [org])]


@both_programs
def test_a_device_is_told_about_subscriptions_for_its_organizations(desk: Desk, kind: str) -> None:
    writer, reader, device = desk.scene.writer, desk.scene.reader, desk.scene.device
    org = desk.scene.org
    assert _shared(desk, device) == []
    named = _put(desk, writer, kind, pool=False, orgs=[org])
    _put(desk, writer, kind, pool=False, orgs=[uuid7()])  # another organization
    pooled = _put(desk, reader, kind, pool=True, orgs=[])
    _put(desk, writer, kind)  # measure only
    # each with the organizations it is released for (ADR-788)
    row = {"subscription_id": named, "owner_id": writer.id, "orgs": [org]}
    assert _shared(desk, device) == ([row] if kind == KIND else [])  # an older runner reads the first program's alone
    desk.world.rows(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s RETURNING id",
        PROGRAM_PERSONAL,
        device.id,
    )
    assert _shared(desk, device) == [{**row, "kind": kind}]
    assert desk.client(device).get("/v1/device/state").json()["subscriptions"]["api"] == 11
    # the operator's pool reaches platform devices only, and only by the rule of the list (owner `operator`, granted
    # organization: `tests/platform/hub/usage/test_subscription_one_rule.py`); a device of an organization never hears
    # of it
    with desk.hub.pool.connection() as connection:
        told = store.shared_for(connection, UUID(device.id), [org], None, kinds=(kind,))
    assert pooled not in {row["subscription_id"] for row in told}
    # a device that cannot open the owner's key is not told
    assert _shared(desk, desk.stranger_device()) == []
