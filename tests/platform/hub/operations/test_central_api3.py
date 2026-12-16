"""U-HUB-operations (rule E-62, ADR-538 section 4b, step P4 part 2b): the section `central` `api` 3 of the desired
state - `handover`, `boot_key` and `boot_sig` of the executor's operations, its open pre-checks (`checks`) and
requests for re-delivery (`redeliveries`), the values that came for a session's device (`transfers`) - and the outbox
item `central_channel`, whose newest address the hub names as `channel` in the route and in `transfers` (03-api.md
sections 4.16a and 6.1; `agent_hub.central.device_state`, `agent_hub.central.channel`).

The scene is the real one of `test_central_transfers.Scene`: certified platform devices of the scene's organization,
a root-signed central certificate and a live executor; every value reaches the record through the hub's routes, every
desired state is read with `GET /v1/device/state` (its answer held against the contract by the test client) and every
address is pushed through `POST /v1/device/outbox`. Nothing of the routing is replaced.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.central import device_state, store
from agent_hub.central.transfer import KEEP
from agent_hub.central.transfers import GONE_AFTER
from agent_hub.crypto.encoding import b64u_encode
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_central_transfers import Scene
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item as outbox_item

Json = dict[str, Any]
URL = "https://archive-1.example/archive/v1"
NEWER = "https://archive-2.example/archive/v1"


@pytest.fixture
def scene(ops: Ops) -> Scene:
    return Scene(ops)


def central(scene: Scene, device: Actor) -> Json:
    """The section `central` of the device's desired state, read as the device reads it."""
    response = scene.ops.fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json()["central"])


def report(scene: Scene, device: Actor, url: str, *, ahead: float = -0.01) -> list[tuple[int, str, str | None]]:
    """The outbox item `central_channel` of `device` (its time `ahead` seconds from the hub's)."""
    seq = scene.ops.outbox.position(device) + 1
    body = {"url": url, "at": scene.ops.outbox.now(ahead)}
    return scene.ops.outbox.statuses(outbox_item(seq, "central_channel", body), device=device)


def channels(scene: Scene) -> list[tuple[Any, ...]]:
    return [
        tuple(row) for row in scene.ops.desk.rows("SELECT executor_id::text, url FROM hub.central_channel ORDER BY id")
    ]


def without_at(entries: list[Json]) -> list[Json]:
    """The entries of a list without their time, which the test checks once (`at` of the hub's clock)."""
    assert all(isinstance(entry["at"], str) for entry in entries)
    return [{key: value for key, value in entry.items() if key != "at"} for entry in entries]


# -- the outbox item central_channel -----------------------------------------------------------------------------------


def test_only_a_valid_central_executor_reports_its_archive_channel(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    assert [status[1:] for status in report(scene, scene.device, URL)] == [("rejected", "forbidden")]
    assert channels(scene) == []
    assert [status[1:] for status in report(scene, scene.executor, URL)] == [("ok", None)]
    assert channels(scene) == [(scene.executor.id, URL)]
    # the route names it as routing metadata
    operation = new_id()
    assert scene.route(operation, session)["channel"] == URL
    # every report is kept (E-66) and the newest counts, also for a route the hub keeps
    assert [status[1:] for status in report(scene, scene.executor, NEWER)] == [("ok", None)]
    assert [row[1] for row in channels(scene)] == [URL, NEWER]
    assert scene.route(operation, session)["channel"] == NEWER
    # an executor that reported none: the route names no channel
    other = scene.central()
    scene.offline(scene.executor)
    assert scene.route(operation, session) == {"executor_id": other.id, "seq": scene.seq(other), "channel": None}


def test_a_report_is_kept_at_the_hubs_time_at_the_latest(scene: Scene, ops: Ops) -> None:
    report(scene, scene.executor, URL, ahead=3600)
    rows = ops.desk.rows("SELECT reported_at FROM hub.central_channel")
    assert rows == [(ops.hub.clock(),)]


def test_an_address_out_of_form_is_refused(scene: Scene, ops: Ops) -> None:
    for url in ("http://archive.example/archive/v1", "https://", "https://a b", "https://" + "a" * 2041):
        seq = ops.outbox.position(scene.executor) + 1
        body = {"url": url, "at": ops.outbox.now(-0.01)}
        response = ops.outbox.push(
            outbox_item(seq, "central_channel", body), device=scene.executor, extensions=NOT_CONTRACT
        )
        assert response.status_code == 200, response.text
        assert [(row["status"], row.get("error")) for row in response.json()["results"]] == [
            ("rejected", "request_invalid")
        ], url
    assert channels(scene) == []


def test_a_refused_relay_key_is_acknowledged_rejected(scene: Scene, ops: Ops) -> None:
    """The audit detail of `outbox.rejected` names every item kind: a refused `relay_key` (here for a session the
    pushing device does not run) is acknowledged `rejected` with its audit row, never `503`, so the outbox goes on."""
    session = scene.session()  # it runs on scene.device, not on the executor
    seq = ops.outbox.position(scene.executor) + 1
    body = {"session_id": session, "boot_key": b64u_encode(bytes(32)), "at": ops.outbox.now(-0.01)}
    response = ops.outbox.push(outbox_item(seq, "relay_key", body), device=scene.executor)
    assert response.status_code == 200, response.text
    assert [(row["status"], row.get("error")) for row in response.json()["results"]] == [("rejected", "forbidden")]
    assert ops.desk.rows("SELECT count(*) FROM hub.relay_key") == [(0,)]
    assert [(row["item_kind"], row["origin_seq"], row["code"]) for row in ops.outbox.rejected_audit()] == [
        ("relay_key", seq, "forbidden")
    ]


# -- operations of api 3 -----------------------------------------------------------------------------------------------


def test_the_executor_reads_the_hand_over_of_its_operations(scene: Scene, ops: Ops) -> None:
    operation, _session = scene.handed()
    boot_key, boot_sig = ops.desk.rows("SELECT boot_key, boot_sig FROM hub.operation WHERE id = %s", operation)[0]
    section = central(scene, scene.executor)
    assert section["api"] == device_state.API == 3
    [entry] = [row for row in section["operations"] if row["operation_id"] == operation]
    assert (entry["handover"], entry["boot_key"], entry["boot_sig"]) == (
        True,
        b64u_encode(bytes(boot_key)),
        b64u_encode(bytes(boot_sig)),
    )
    # an operation routed without a hand-over (a registration of step P1, before part 2a) names none
    ops.desk.execute("UPDATE hub.operation SET boot_key = NULL, boot_sig = NULL WHERE id = %s", operation)
    [entry] = [row for row in central(scene, scene.executor)["operations"] if row["operation_id"] == operation]
    assert (entry["handover"], entry["boot_key"], entry["boot_sig"]) == (False, None, None)


def test_only_an_executor_gets_its_lists_and_only_a_handing_device_its_transfers(scene: Scene, ops: Ops) -> None:
    executor = central(scene, scene.executor)
    assert (executor["checks"], executor["redeliveries"], "transfers" in executor) == ([], [], False)
    device = central(scene, scene.device)
    assert ("checks" in device, "redeliveries" in device, device["transfers"]) == (False, False, [])
    scene.announce(scene.device)  # a runner that does not hand over
    assert "transfers" not in central(scene, scene.device)
    scene.announce(ops.device, store.HANDOVER)  # a device of an organization (D-538-1)
    assert "transfers" not in central(scene, ops.device)


# -- checks ------------------------------------------------------------------------------------------------------------


def test_the_executor_lists_the_open_pre_checks_it_was_named_for(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    assert central(scene, scene.executor)["checks"] == []  # a route alone is no request
    scene.request(operation, session)
    found = central(scene, scene.executor)["checks"]
    assert without_at(found) == [
        {"operation_id": operation, "session_id": session, "device_id": scene.device.id, "type": "github.commit"}
    ]
    # taken but not answered: still open
    scene.take(scene.executor, operation, "params")
    assert len(central(scene, scene.executor)["checks"]) == 1
    assert scene.answer(operation, "check", **scene.sealed()).status_code == 200
    assert central(scene, scene.executor)["checks"] == []
    # a new attempt is open again, until the relay would no longer hold its items
    scene.request(operation, session)
    assert len(central(scene, scene.executor)["checks"]) == 1
    ops.hub.clock.advance(KEEP.total_seconds() + 1)
    scene.heartbeat(scene.executor)
    assert central(scene, scene.executor)["checks"] == []


def test_a_pre_check_of_a_newer_route_leaves_the_former_executor(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    former = scene.executor
    other = scene.central()
    scene.offline(former)
    assert scene.route(operation, session)["executor_id"] == other.id
    scene.heartbeat(former)
    assert central(scene, former)["checks"] == []  # the newest route names another executor
    assert central(scene, other)["checks"] == []  # nothing was requested of it yet
    scene.executor = other
    scene.request(operation, session)
    assert [entry["operation_id"] for entry in central(scene, other)["checks"]] == [operation]


# -- redeliveries ------------------------------------------------------------------------------------------------------


def test_the_executor_lists_the_open_requests_for_re_delivery(scene: Scene, ops: Ops) -> None:
    operation, session = scene.handed()
    assert scene.answer(operation, "result", **scene.sealed()).status_code == 200
    scene.expire(operation)
    assert central(scene, scene.executor)["redeliveries"] == []
    assert scene.redeliver(scene.device, operation).status_code == 200
    key, sig = ops.desk.rows(
        "SELECT boot_key, boot_sig FROM hub.central_transfer WHERE operation_id = %s AND step = 'redeliver'", operation
    )[0]
    assert without_at(central(scene, scene.executor)["redeliveries"]) == [
        {
            "operation_id": operation,
            "session_id": session,
            "device_id": scene.device.id,
            "boot_key": b64u_encode(bytes(key)),
            "boot_sig": b64u_encode(bytes(sig)),
        }
    ]
    assert scene.answer(operation, "result", **scene.sealed()).status_code == 200
    assert central(scene, scene.executor)["redeliveries"] == []
    # asked again and answered `result_gone`: closed as well
    scene.redeliver(scene.device, operation)
    assert len(central(scene, scene.executor)["redeliveries"]) == 1
    assert scene.answer(operation, "result_gone").status_code == 200
    assert central(scene, scene.executor)["redeliveries"] == []
    # asked again and never answered: the hub answers `gone` after its time, and the list closes it too
    scene.redeliver(scene.device, operation)
    scene.redeliver(scene.device, operation)  # only the newest request counts
    assert len(central(scene, scene.executor)["redeliveries"]) == 1
    ops.hub.clock.advance(GONE_AFTER.total_seconds() + 1)
    scene.heartbeat(scene.executor)
    assert central(scene, scene.executor)["redeliveries"] == []


# -- transfers ---------------------------------------------------------------------------------------------------------


def kinds(scene: Scene, device: Actor) -> list[tuple[str, str, str, str | None]]:
    return [
        (entry["operation_id"], entry["kind"], entry["executor_id"], entry["channel"])
        for entry in central(scene, device)["transfers"]
    ]


def test_the_device_lists_the_values_that_came_for_it(scene: Scene, ops: Ops) -> None:
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    assert kinds(scene, scene.device) == []
    scene.answer(operation, "check", **scene.sealed())
    executor = scene.executor.id
    assert kinds(scene, scene.device) == [(operation, "check", executor, None)]
    # the executor reports its channel: every entry names it
    report(scene, scene.executor, URL)
    assert kinds(scene, scene.device) == [(operation, "check", executor, URL)]
    # a new pre-check request drops the answer of the earlier attempt
    scene.request(operation, session)
    assert kinds(scene, scene.device) == []
    scene.answer(operation, "check", **scene.sealed())
    scene.take(scene.device, operation, "check")
    assert kinds(scene, scene.device) == []
    # the git metadata answer and the result of a handed-over operation, until taken
    handed, _other = scene.handed()
    scene.answer(handed, "gitstate", **scene.sealed())
    scene.answer(handed, "result", **scene.sealed())
    assert kinds(scene, scene.device) == [(handed, "gitstate", executor, URL), (handed, "result", executor, URL)]
    scene.take(scene.device, handed, "gitstate")
    assert kinds(scene, scene.device) == [(handed, "result", executor, URL)]
    # a request for re-delivery drops what came for an earlier key, and the executor's answers are listed again
    scene.expire(handed)
    scene.redeliver(scene.device, handed)
    assert kinds(scene, scene.device) == []
    scene.answer(handed, "result_gone")
    assert kinds(scene, scene.device) == [(handed, "result_gone", executor, URL)]
    # the relay holds nothing longer than its time
    ops.hub.clock.advance(KEEP.total_seconds() + 1)
    assert kinds(scene, scene.device) == []


def test_a_pre_check_answer_follows_the_session(scene: Scene, ops: Ops) -> None:
    """The session moved: the device it left is not told of the answer it can no longer read (`_runs_on`)."""
    session = scene.session()
    operation = new_id()
    scene.route(operation, session)
    scene.request(operation, session)
    scene.answer(operation, "check", **scene.sealed())
    newer = scene.platform()
    scene.announce(newer, store.HANDOVER)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", newer.id, session)
    assert kinds(scene, scene.device) == []
    assert kinds(scene, newer) == []  # it was not sent to the new device either: that one asks for a new route
