"""U-HUB-subscriptions, ADR-1892 section 6d (order of 2026-12-27: every subscription shows its address): the device that
measures a subscription's owner stores the address itself - `GET /v1/device/subscription-addresses`, `PUT
/v1/device/subscriptions/{id}/addresses` (`agent_hub.subscriptions.addresses.measured_addresses`, `write_measured`) - so
no address waits for a visit of the owner or an admin. Shown here: which device may, which organizations it reaches,
that a login's clear is due again, and that a client that knows no address never ends the one the provider named."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.subscriptions import addresses
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.test_org_owned import _created, _first_key, _online
from tests.platform.hub.subscriptions.test_subscription_address import (
    _epoch,
    _reasons,
    _record,
    _released,
    _sealed,
    _shared,
    _sig,
    _write,
    _wrote,
)


def _measuring(desk: Any) -> tuple[Studio, str]:
    """An organization's subscription and its one online device, which the hub elects to measure it."""
    studio = Studio(desk)
    _first_key(studio)
    ours = _created(studio)
    _released(studio, ours, studio.org)
    _online(studio, studio.scene.device)
    return studio, ours


def _asked(studio: Studio, device: Actor, owner: str) -> Any:
    return studio.desk.client(device).get(f"/v1/device/subscription-addresses?owner_id={owner}")


def _entry(studio: Studio, record: str) -> dict[str, Any]:
    response = _asked(studio, studio.scene.device, studio.org)
    assert response.status_code == 200, response.text
    [found] = [item for item in response.json()["addresses"] if item["id"] == record]
    return dict(found)


def _stored(
    studio: Studio, record: str, *items: dict[str, Any], version: int = 1, sig: str = "", by: Actor | None = None
) -> Any:
    body = {"version": version, "sig": sig or _sig(studio, record), "addresses": list(items)}
    client = studio.desk.client(by or studio.scene.device)
    return client.put(f"/v1/device/subscriptions/{record}/addresses", json=body)


def test_the_measuring_device_stores_the_address_and_every_member_reads_it(desk: Any) -> None:
    studio, ours = _measuring(desk)
    scene = studio.scene
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "admins"}
    entry = _entry(studio, ours)
    assert (entry["kind"], entry["version"], entry["sealed"], entry["due"]) == (
        "claude_subscription",
        1,
        [],
        [studio.org],
    )
    item = _sealed(studio, ours)
    _wrote(_stored(studio, ours, item))
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}
    entry = _entry(studio, ours)
    assert (entry["sealed"], entry["due"]) == ([item], [])
    # a repeat stores nothing; the row names the device as its writer
    _wrote(_stored(studio, ours, item), written=0, unchanged=1)
    assert studio.rows("SELECT author_id FROM hub.subscription_address WHERE record_id = %s", ours) == [
        (UUID(str(scene.device.id)),)
    ]
    # a login ends the address: due again at once
    with studio.hub.pool.connection() as connection, connection.transaction():
        addresses.clear_for_login(connection, UUID(ours), studio.hub.clock())
    assert _entry(studio, ours)["due"] == [studio.org]


def test_only_the_device_that_measures_the_owner_reads_and_writes(desk: Any) -> None:
    studio, ours = _measuring(desk)
    scene = studio.scene
    item = _sealed(studio, ours)
    assert _asked(studio, scene.other_device, studio.org).status_code == 404
    refused = _stored(studio, ours, item, by=scene.other_device)
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden"), refused.text
    # an owner the device holds nothing of, and a record that does not exist
    assert _asked(studio, scene.device, str(scene.stranger.id)).status_code == 404
    unknown = _stored(studio, str(uuid7()), item, sig=_sig(studio, ours))
    assert unknown.status_code == 404, unknown.text
    # another record than the stored one, and an organization the record does not reach
    stale = _stored(studio, ours, item, version=2)
    assert (stale.status_code, stale.json()["detail"]) == (409, {"expected": 1}), stale.text
    elsewhere = _stored(studio, ours, {**item, "org_id": str(uuid7())})
    assert elsewhere.status_code == 400, elsewhere.text
    assert elsewhere.json()["detail"]["pointers"] == ["/addresses/0/org_id"]
    assert _reasons(studio, ours) == []


def test_an_absent_address_stays_due_for_the_device_and_a_client_never_ends_the_providers(desk: Any) -> None:
    studio, ours = _measuring(desk)
    scene = studio.scene
    absent = {"org_id": studio.org, "epoch": _epoch(studio), "sealed": None}
    _wrote(_stored(studio, ours, absent))
    assert _shared(scene.reader, ours) == {"sealed": None, "missing": "absent"}
    # no client has anything to write for this version, the device asks the provider again
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions?records=sealed").json()["addresses"]
    assert [found["due"] for found in listed if found["id"] == ours] == [[]]
    assert _entry(studio, ours)["due"] == [studio.org]
    item = _sealed(studio, ours, "holder@example.com")
    _wrote(_stored(studio, ours, item))
    # an older client opened the same version, whose record names no address: the stored one stays
    _wrote(_write(scene.admin, ours, absent, sig=_sig(studio, ours)), written=0, unchanged=1)
    assert _shared(scene.reader, ours) == {"sealed": item, "missing": None}
    assert _reasons(studio, ours) == [("absent",), ("written",)]


class _Platform:
    """The two facts `reach` reads of the verified platform log."""

    def __init__(self, operator: str, granted: dict[str, bool]) -> None:
        self.operator, self.operator_subscriptions = operator, granted

    def has_role(self, user: str, role: str) -> bool:
        return (user, role) == (self.operator, addresses.OPERATOR)


def test_a_pooled_record_reaches_every_organization_the_pool_is_granted_to(desk: Any) -> None:
    # the operator's pool in an organization the operator is no member of: before section 6d nobody could store its
    # address there (`outside`)
    studio = Studio(desk)
    operator = str(uuid7())
    pooled, private = _record(studio, operator, "user"), _record(studio, operator, "user", "openai_subscription")
    _released(studio, pooled, operator, pool=True, orgs=[])
    refused = str(uuid7())
    platform: Any = _Platform(operator, {studio.org: True, refused: False})
    item = _sealed(studio, pooled, "pool@example.com")
    device = UUID(str(studio.scene.device.id))

    def write(record: str, *, measures: bool = True) -> addresses.Written:
        with studio.hub.pool.connection() as connection, connection.transaction():
            return addresses.write_measured(
                connection,
                UUID(record),
                device,
                addresses.Opened(1, bytes(64)),
                [(item["org_id"], item["epoch"], item["sealed"])],
                now=studio.hub.clock(),
                platform=platform,
                measures=lambda owner: measures and str(owner) == operator,
            )

    with studio.hub.pool.connection() as connection:
        due = {
            found["id"]: found["due"]
            for found in addresses.measured_addresses(connection, UUID(operator), device, platform)
        }
        # a person without the role reaches nobody through the pool
        other: Any = _Platform(str(uuid7()), {studio.org: True})
        assert addresses.reach(connection, UUID(operator), org=False, pooled=True, platform=other) == []
    assert due == {pooled: [studio.org], private: []}
    with pytest.raises(HubError) as error:
        write(pooled, measures=False)
    assert error.value.code == "forbidden"
    with pytest.raises(HubError) as error:
        write(private)  # not in the pool: no organization of the operator holds the reader
    assert error.value.detail == {"pointers": ["/addresses/0/org_id"]}
    assert write(pooled).written == 1
    with studio.hub.pool.connection() as connection:
        [shown] = addresses.annotate(connection, [addresses.Wanted(pooled, operator, (studio.org,))])
    assert shown == {"sealed": item, "missing": None}
    # a device that is no longer assigned in the organization neither reads its address nor writes or ends one there,
    # although it still measures the owner
    with studio.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE device_id = %s", (device,))
        found = addresses.measured_addresses(connection, UUID(operator), device, platform)
    assert {entry["id"]: (entry["sealed"], entry["due"]) for entry in found} == {pooled: ([], []), private: ([], [])}
    with pytest.raises(HubError) as error:
        write(pooled)
    assert error.value.detail == {"pointers": ["/addresses/0/org_id"]}
