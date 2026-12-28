"""U-HUB-subscriptions, ADR-1892 section 6d (order of 2026-12-27: every subscription shows its address): the device that
measures a subscription's owner stores the address itself - `GET /v1/device/subscription-addresses`, `PUT
/v1/device/subscriptions/{id}/addresses` (`agent_hub.subscriptions.addresses.measured_addresses`, `write_measured`) - so
no address waits for a visit of the owner or an admin. Shown here: which device may, which organizations it reaches,
that a cleared address is due again, and that the device stores the owner's own address of a record from before."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.subscriptions import addresses
from agent_hub.subscriptions.jobs import name_unaddressed
from tests.platform.hub import subscription_addresses as scenes
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.test_org_owned import _online
from tests.platform.hub.subscriptions.test_subscription_address import (
    _keyed,
    _org_created,
    _reasons,
    _record,
    _released,
    _sealed,
    _shared,
    _sig,
    _wrote,
)
from tests.platform.kind_cases import each_kind


@pytest.fixture(autouse=True)
def _own_addresses_only(hub_config: Any, owner: Any) -> None:
    """These tests are about the addresses: the database completes none (`subscription_addresses`)."""
    del hub_config  # it installs them
    scenes.without_fixtures(owner)


def _cleared(studio: Studio, record: str) -> None:
    with studio.hub.pool.connection() as connection, connection.transaction():
        addresses.clear(connection, UUID(record), studio.hub.clock())


def _measuring(desk: Any, kind: str) -> tuple[Studio, str]:
    """An organization's subscription of `kind` no address of the organization is stored of, and its one online device,
    which the hub elects to measure it."""
    studio = Studio(desk)
    _keyed(studio)
    ours = _org_created(studio, kind)
    _cleared(studio, ours)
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
    studio: Studio,
    record: str,
    *items: dict[str, Any],
    version: int = 1,
    sig: str = "",
    by: Actor | None = None,
    own: dict[str, Any] | None = None,
) -> Any:
    body: dict[str, Any] = {"version": version, "sig": sig or _sig(studio, record), "addresses": list(items)}
    if own is not None:
        body["address"] = own
    client = studio.desk.client(by or studio.scene.device)
    return client.put(f"/v1/device/subscriptions/{record}/addresses", json=body)


@each_kind()
def test_the_measuring_device_stores_the_address_and_every_member_reads_it(desk: Any, subscription_kind: str) -> None:
    studio, ours = _measuring(desk, subscription_kind)
    scene = studio.scene
    assert _shared(scene.reader, ours) is None
    entry = _entry(studio, ours)
    assert (entry["kind"], entry["version"], entry["sealed"], entry["due"]) == (
        subscription_kind,
        1,
        [],
        [studio.org],
    )
    item = _sealed(studio, ours)
    _wrote(_stored(studio, ours, item))
    assert _shared(scene.reader, ours) == {"sealed": item}
    entry = _entry(studio, ours)
    assert (entry["sealed"], entry["due"]) == ([item], [])
    # a repeat stores nothing; the row names the device as its writer
    _wrote(_stored(studio, ours, item), written=0, unchanged=1)
    last = "SELECT author_id FROM hub.subscription_address WHERE record_id = %s ORDER BY id DESC LIMIT 1"
    assert studio.rows(last, ours) == [(UUID(str(scene.device.id)),)]
    # a cleared address is due again at once
    _cleared(studio, ours)
    assert _entry(studio, ours)["due"] == [studio.org]


@each_kind()
def test_only_the_device_that_measures_the_owner_reads_and_writes(desk: Any, subscription_kind: str) -> None:
    studio, ours = _measuring(desk, subscription_kind)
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
    assert _reasons(studio, ours) == [("written",), ("login",)]


@each_kind()
def test_the_measuring_device_stores_the_owners_address_of_a_record_from_before(
    desk: Any, owner: Any, subscription_kind: str
) -> None:
    # a record stored before the rule carries the mark of the migration instead of its address: due for the device's
    # next round, named by the hourly job until then, and never without an address again afterwards
    studio, ours = _measuring(desk, subscription_kind)
    scenes.legacy(owner, ours)
    entry = _entry(studio, ours)
    assert (entry["address"], entry["owner_due"]) == (None, True)
    assert name_unaddressed(studio.hub.app.state.hub) == 1
    own = scenes.own_address()
    item = _sealed(studio, ours)
    wrong = _stored(studio, ours, item, own={**own, "epoch": 2})
    assert (wrong.status_code, wrong.json()["detail"]) == (400, {"pointers": ["/address/epoch"]}), wrong.text
    _wrote(_stored(studio, ours, item, own=own), written=2)
    _wrote(_stored(studio, ours, own=own), written=0, unchanged=1)
    entry = _entry(studio, ours)
    assert (entry["address"], entry["owner_due"]) == (own, False)
    assert name_unaddressed(studio.hub.app.state.hub) == 0
    state = "SELECT address_legacy, address_epoch FROM hub.credential WHERE id = %s"
    assert studio.rows(state, ours) == [(False, 1)]
    for back in ("address = NULL, address_epoch = NULL", "address = NULL, address_epoch = NULL, address_legacy = true"):
        with pytest.raises(psycopg.errors.CheckViolation):
            studio.execute(f"UPDATE hub.credential SET {back} WHERE id = %s", ours)


class _Platform:
    """The two facts `reach` reads of the verified platform log."""

    def __init__(self, operator: str, granted: dict[str, bool]) -> None:
        self.operator, self.operator_subscriptions = operator, granted

    def has_role(self, user: str, role: str) -> bool:
        return (user, role) == (self.operator, addresses.OPERATOR)


@each_kind()
def test_a_pooled_record_reaches_every_organization_the_pool_is_granted_to(desk: Any, subscription_kind: str) -> None:
    # the operator's pool in an organization the operator is no member of: before section 6d nobody could store its
    # address there
    studio = Studio(desk)
    operator = str(uuid7())
    pooled = _record(studio, operator, "user", subscription_kind)
    # the control: another record of the operator, which is not in the pool
    private = _record(studio, operator, "user", subscription_kind)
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
        [shown] = addresses.annotate(connection, [addresses.Wanted(pooled, (studio.org,))])
    assert shown == {"sealed": item}
    # a device that is no longer assigned in the organization neither reads its address nor writes or ends one there,
    # although it still measures the owner
    with studio.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE device_id = %s", (device,))
        found = addresses.measured_addresses(connection, UUID(operator), device, platform)
    assert {entry["id"]: (entry["sealed"], entry["due"]) for entry in found} == {pooled: ([], []), private: ([], [])}
    with pytest.raises(HubError) as error:
        write(pooled)
    assert error.value.detail == {"pointers": ["/addresses/0/org_id"]}
