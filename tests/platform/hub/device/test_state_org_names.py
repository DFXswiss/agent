"""U-HUB-device-api (state, ADR-2813): `org_names` of `GET /v1/device/state` - the unique names of the organizations the
device reads, after each change, and of no other organization."""

from __future__ import annotations

from typing import Any

from agent_hub.orgs import unique_name
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, OrgDraft, World


def put(draft: OrgDraft, name: str | None) -> None:
    answer = draft.founder.browser.put(f"/v1/orgs/{draft.id}/unique-name", json={"unique_name": name})
    assert answer.status_code == 200, answer.text


def state(fleet: Fleet, device: Actor) -> dict[str, Any]:
    """The device's state, which the client holds to the contract."""
    answer = fleet.client(device).get("/v1/device/state")
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_the_names_follow_every_change(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    before = state(fleet, scene.device)
    assert "org_names" not in before  # no name yet: the answer of an older hub
    put(scene.draft, "dfx")
    set_ = state(fleet, scene.device)
    assert set_["org_names"] == [{"org_id": scene.org, "unique_name": "dfx", "former_names": []}]
    assert set_["orgs"] == before["orgs"]  # an older runner refuses another key there
    world.hub.clock.advance(1)
    put(scene.draft, "dfx-swiss")
    changed = [{"org_id": scene.org, "unique_name": "dfx-swiss", "former_names": ["dfx"]}]
    assert state(fleet, scene.device)["org_names"] == changed
    put(scene.draft, None)
    removed = [{"org_id": scene.org, "unique_name": None, "former_names": ["dfx-swiss", "dfx"]}]
    assert state(fleet, scene.device)["org_names"] == removed


def test_a_device_gets_the_names_of_the_organizations_it_reads_only(world: World, fleet: Fleet) -> None:
    scene, other = org_device_scene(world), world.public_org()
    put(other, "other")
    assert "org_names" not in state(fleet, scene.device)  # a foreign organization
    member = fleet.org_device(other, {})  # of the organization, but assigned to none of its workgroups
    answer = state(fleet, member)
    assert [item["org_id"] for item in answer["orgs"]] == [other.id]
    assert "org_names" not in answer
    platform, _seq = fleet.platform_device()
    assert "org_names" not in state(fleet, platform)


def test_no_organization_takes_no_statement() -> None:
    class Refusing:
        def execute(self, *_args: object, **_options: object) -> None:
            raise AssertionError("no statement is needed")

    refusing: Any = Refusing()
    assert unique_name.named(refusing, []) == []
