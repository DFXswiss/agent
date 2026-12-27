"""U-HUB-images (ML-05 second part, step 1; `agent_hub.images.device_state`): the hub hands a device its part of the
images of the VMs through its desired state (`GET /v1/device/state`, field `vm_images`).

- A build device (`vm.image_build`) and a serving executor (`central.images`) get exactly the answer of
  `GET /v1/device/images`: the builds placed on the device, and the builds whose image the executor keeps.
- For each of them the field costs one statement (`store.view_read`) and changes no other statement of the request.
- A platform device that announced neither feature gets no field: its answer is byte for byte the one of a hub without
  the field, and the field runs no statement for it, also with a build placed on it.
- An organization's own device gets no field, whatever it announced.
- With the switch `central_images` off no device gets the field.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.device import state
from agent_hub.images import device_state, store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.support import BUILDER, IMAGES, Bench
from tests.platform.hub.orgs.support import World
from tests.platform.hub.sessions.test_device_state_timing import _route_statements

STATE = "/v1/device/state"
VIEW = "WITH s AS (SELECT e.executor_id"
"""How the one statement of the field begins (`agent_hub.images.store._VIEW`), in the hub's timing of its shape."""


def _state(client: Any) -> dict[str, Any]:
    answer = client.get(STATE)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def _ran(before: dict[str, tuple[int, int, float]]) -> dict[str, int]:
    """The statements the route ran since `before`, per statement shape (the hub's own timing)."""
    ran = {shape: count - before.get(shape, (0, 0, 0.0))[0] for shape, (count, _, _) in _route_statements().items()}
    return {shape: count for shape, count in ran.items() if count}


def test_a_build_device_and_a_serving_executor_get_the_answer_of_the_images_route(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    placed = _state(bench.client)["vm_images"]
    assert placed == bench.client.get(IMAGES).json()
    assert [(build["id"], build["state"], build["executor_id"]) for build in placed["builds"]] == [
        (build_id, "placed", bench.executor.id)
    ]
    assert placed["stores"] == []
    bench.built(build_id)
    bench.renew()
    kept = _state(bench.executor_client)["vm_images"]
    assert kept == bench.executor_client.get(IMAGES).json()
    assert [(item["id"], item["device_id"], item["state"]) for item in kept["stores"]] == [
        (build_id, bench.device.id, "built")
    ]
    assert kept["builds"] == []


@pytest.mark.parametrize("who", ["build device", "executor"])
def test_the_field_costs_one_statement_and_changes_no_other(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    """The field's statement is the one of `store.view_read`, sent ahead with the other areas' reads; every other
    statement of the request is the one of the same device without the field."""
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    bench.built(build_id)
    bench.renew()
    client = bench.client if who == "build device" else bench.executor_client
    _state(client)  # what a first read of the state writes once falls into neither request
    before = _route_statements()
    found = _state(client)
    ran_now = _ran(before)
    monkeypatch.setitem(state._state, "sections", tuple(s for s in state.sections() if s is not device_state.SECTION))
    before = _route_statements()
    _state(client)
    ran_then = _ran(before)
    added = {shape: ran_now.get(shape, 0) - ran_then.get(shape, 0) for shape in {*ran_now, *ran_then}}
    view = [(shape, count) for shape, count in added.items() if count]
    assert len(found[device_state.FIELD]["builds" if who == "build device" else "stores"]) == 1
    assert [(VIEW in shape, count) for shape, count in view] == [(True, 1)], view


def test_a_device_that_announced_neither_feature_gets_the_answer_of_before_and_no_statement(
    bench: Bench, world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The comparison is with the sections of the hub before the field (`state.sections` without
    `device_state.SECTION`), on the same device, the same database and the same clock."""
    plain = world.device("platform")
    build_id = bench.order()["build"]["id"]
    bench.place(build_id, plain)  # even a build placed on it gives no field without the feature
    client = fleet.client(plain)
    _state(client)  # what a first read of the state writes once falls into neither request
    before = _route_statements()
    now = client.get(STATE)
    ran_now = _ran(before)
    monkeypatch.setitem(state._state, "sections", tuple(s for s in state.sections() if s is not device_state.SECTION))
    before = _route_statements()
    then = client.get(STATE)
    ran_then = _ran(before)
    assert device_state.FIELD not in now.json()
    assert now.content == then.content
    assert ran_now == ran_then


def test_an_organizations_own_device_gets_no_field(world: World, fleet: Fleet, bench: Bench) -> None:
    device = org_device_scene(world).device
    world.rows(BUILDER + " RETURNING id", store.DEVICE_FEATURE, store.DEVICE_FEATURE, device.id)
    world.rows(BUILDER + " RETURNING id", store.EXECUTOR_FEATURE, store.EXECUTOR_FEATURE, device.id)
    assert device_state.FIELD not in _state(fleet.client(device))
    assert device_state.FIELD in _state(bench.client)  # the same hub hands it to a platform device


@switched_off
def test_no_device_gets_the_field_while_the_switch_is_off(world: World, fleet: Fleet) -> None:
    device = world.device("platform")
    world.rows(BUILDER + " RETURNING id", store.DEVICE_FEATURE, store.DEVICE_FEATURE, device.id)
    world.rows(BUILDER + " RETURNING id", store.EXECUTOR_FEATURE, store.EXECUTOR_FEATURE, device.id)
    assert device_state.FIELD not in _state(fleet.client(device))
