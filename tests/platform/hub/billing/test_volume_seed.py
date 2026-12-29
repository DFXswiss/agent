"""The lists of an account and an organization the volume data set fills (`scripts/hub_test_volume.py`): the credit and
usage of the billing, the passkeys of a member, the ended agents and push devices of the joined user, the
organizations of the volume device, and the action record of a browser. The hub's own routes
answer them in pages, so the volume specs measure lists that go on."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_hub.agents import listing
from agent_hub.crypto.agent import open_label
from agent_hub.crypto.keys import Identity
from agent_hub.platform import fleet_pages
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.test_volume_cache import Director, script

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"


@pytest.fixture
def volume() -> Any:
    return script("hub_test_volume")


@pytest.fixture
def seeder(bill: Bill, volume: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    scene = bill.scene
    monkeypatch.setattr(volume, "now", bill.hub.clock)  # the seed writes at the hub's clock
    found = volume.Seeder(Director(bill.hub.pool))
    found.org = volume.Org(bill.org, scene.wg, volume.Actor(scene.admin.id, "user", Identity.generate()))
    found.device = volume.Actor(scene.device.id, "device", Identity.generate())
    return found


def _get(actor: Actor, path: str, **params: str) -> dict[str, Any]:
    response = actor.browser.get(path, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_the_billing_lists_go_past_a_page_and_switch_no_billing_on(bill: Bill, seeder: Any, volume: Any) -> None:
    people = [bill.scene.admin.id, bill.scene.writer.id, bill.scene.reader.id]
    seeder.billing(seeder.org, people, volume.COUNTS["credits"])
    path = f"/v1/orgs/{bill.org}/billing"
    body = _get(bill.scene.admin, path, limit="10")
    totals = body["totals"]
    assert (totals["credits"], totals["days"], totals["workgroups"], totals["people"]) == (120, 30, 1, 3)
    assert len(body["credits"]) == 10
    assert body["billing_active"] is False  # no price list: the billing of the hub stays off
    page = _get(bill.scene.admin, path, part="credits", limit="100")
    assert (len(page["credits"]), page["total"], page["next_before"] is None) == (100, 120, False)


def test_a_member_has_more_passkeys_than_a_page_shows(bill: Bill, seeder: Any, volume: Any) -> None:
    seeder.passkeys(bill.scene.writer.id, volume.COUNTS["founder_passkeys"])
    path = f"/v1/orgs/{bill.org}/access/{bill.scene.writer.id}/entries"
    body = _get(bill.scene.admin, path, kind="passkey", limit="10")
    assert (len(body["entries"]), body["total"]) == (10, 13)  # with the one the member signed in with


def test_the_joined_user_has_ended_agents_and_push_devices(bill: Bill, seeder: Any, volume: Any) -> None:
    user = bill.scene.writer
    seeder.own_devices(user.id, volume.COUNTS)
    body = _get(user, "/v1/me/agents", state=listing.ENDED, limit="10")
    assert (len(body["agents"]), body["total"]) == (10, 12)
    labels = [open_label(user.identity.kem, row["agent_id"], user.id, row["label_ct"]) for row in body["agents"]]
    assert len({label["host"] for label in labels}) == 10
    push = _get(user, "/v1/me/push-subscriptions", limit="10")
    assert (len(push["subscriptions"]), push["total"]) == (3, 3)
    # no push of a volume run leaves the test
    assert bill.rows(
        "SELECT count(*) FROM hub.push_subscription WHERE endpoint NOT LIKE 'https://push.invalid/%%'"
    ) == [(0,)]


def test_the_volume_device_serves_more_organizations_than_its_page_names(bill: Bill, seeder: Any, volume: Any) -> None:
    """Read with the statement of the list page `/platform/fleet/:device/orgs`."""
    orgs = []
    for index in range(volume.COUNTS["fleet_device_orgs"]):
        founder = volume.Actor(str(volume.uuid7()), "user", Identity.generate())
        other = volume.Org(str(volume.uuid7()), str(volume.uuid7()), founder)
        other.keys = {("org", other.id, 1): b"o" * 32, ("wg", other.wg, 1): b"w" * 32}
        seeder.genesis(founder, other, f"Fleet org {index:02d}")
        orgs.append(other)
    seeder.serve(seeder.device.id, orgs)
    with bill.hub.pool.connection() as connection:
        asked = {"device": seeder.device.id, "after": None, "limit": 100}
        served = [row[0] for row in connection.execute(fleet_pages.ORGS_SQL, asked).fetchall()]
    assert served == sorted([bill.org, *(org.id for org in orgs)])
    assert len(served) > fleet_pages.ORGS_SHOWN


def test_the_record_of_a_browser_keeps_to_its_contract(volume: Any) -> None:
    sealed = SimpleNamespace(seal=lambda _device, kind, body, **header: (kind, body, header))
    count = volume.COUNTS["browser_actions"]
    record = volume.Seeder.browser_record(sealed, None, "task", "session", count)
    schemas, ref = SchemaSet(CONTRACTS), "events/objects.json#/$defs/body_browser_action"
    assert [schemas.errors(ref, body) for _kind, body, _header in record] == [[]] * count
    assert [body["seq"] for _kind, body, _header in record] == list(range(1, count + 1))
    assert {kind for kind, _body, _header in record} == {"browser.action"}
    assert sum(not body["ok"] for _kind, body, _header in record) == count // 10
