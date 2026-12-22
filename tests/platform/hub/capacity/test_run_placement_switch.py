"""Placed runs with the switch `placed_test_runs` off (ADR-1776, the owner's decision A of 2026-12-22;
`agent_hub.features.PLACED_TEST_RUNS`): nothing of the placement runs and the hub behaves as before it.

The scene of `test_run_placement.py` - two certified platform devices that announced `run.placed`, a `test.run` of the
session - on a hub with the switch off: the device state names no `run_placements` (so every runner keeps its own test
runs on its own path), a work start of kind `run` is refused as invalid before any row is read or written, the routes
of the report and the cancel do not exist, and the device socket admits no end of a run's stream. The work starts of
the other kinds are judged as before: their suites run with the switch on and off alike (`test_work_start.py`).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import UUID

import pytest

from agent_hub.features import PLACED_TEST_RUNS, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.stream.service import StreamService
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import CANCEL, REPORT, operation, run, scene
from tests.platform.hub.capacity.test_work_start import PATH

__all__ = ["scene"]

PLACEMENT = "0193002d-0000-7000-8000-0000000000d1"


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM and `placed_test_runs` (module docstring)."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL, PLACED_TEST_RUNS)


def test_the_device_state_names_no_placed_runs_while_the_switch_is_off(scene: Moves) -> None:
    """Without the section a runner keeps its test runs on its own path (`agent_runner.runplace.reconcile`), as with a
    hub before ADR-1776, although both devices announced `run.placed`."""
    for device in (scene.short, scene.room):
        assert "run_placements" not in scene.fleet.client(device).get("/v1/device/state").json()


def test_a_work_start_of_kind_run_is_invalid_and_writes_nothing_while_the_switch_is_off(scene: Moves) -> None:
    """The kind `run` is refused before any judgement: no ticket, no attempt; a close of a ticket is still answered,
    so one from before the switch went off can end."""
    _, session = scene.task(state="working")
    op = operation(scene, session)
    client = scene.fleet.client(scene.short)
    answer = client.post(PATH, json=run(session, op))
    assert answer.status_code == 400, answer.text
    assert answer.json()["error"] == "request_invalid"
    assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
    assert scene.desk.rows("SELECT count(*) FROM hub.run_placement WHERE session_id = %s", session) == [(0,)]
    assert client.post(PATH, json=run(session, op, action="close")).json() == {"state": "closed"}


def test_the_routes_of_placed_runs_do_not_exist_while_the_switch_is_off(scene: Moves) -> None:
    """The app is built without the two routes (`agent_hub.http.routing`, the route's `feature`): no route serves
    their paths, so every call is `404`, as before ADR-1776; the work start's own route stays."""
    served = {str(getattr(route, "path", "")) for route in scene.desk.hub.app.router.routes}
    assert PATH in served
    assert not {REPORT, CANCEL} & served
    for path, body in (
        (REPORT, {"placement_id": PLACEMENT, "event": "alive"}),
        (CANCEL, {"placement_id": PLACEMENT, "reason": "restart"}),
    ):
        assert scene.fleet.client(scene.room).post(path, json=body).status_code == 404


def test_the_device_socket_admits_no_end_of_a_run_stream_while_the_switch_is_off(switches: Switches) -> None:
    """`StreamService._admit_run_end` answers no before any statement, so every `run.open` is refused."""
    service = SimpleNamespace(context=SimpleNamespace(config=SimpleNamespace(features=switches)))
    admitted = asyncio.run(
        StreamService._admit_run_end(service, UUID(PLACEMENT), UUID(PLACEMENT), "workspace", "target")  # type: ignore[arg-type]
    )
    assert admitted is False
