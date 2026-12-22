"""U-HUB-launcher (ADR-2020 sections 3 and 4, package ML-03, contracts/changes/ML-03.md): the hub's order queue per
device for the minimal VM launcher, its three device routes behind the switch `vm_launcher` and the job
`launcher.expire`.

- Queue (`agent_hub.launcher.orders.enqueue`): only a platform device, only an order inside the contract, idempotent
  by its ID, at most `QUEUE_MAX` queued orders per device, never waiting for another producer's lock, audited `queued`.
- `GET /v1/device/launcher/orders`: the device's own queued orders that may still begin, oldest first, each signed by
  the hub over its canonical JSON; never another device's, never an expired or ended one.
- `POST /v1/device/launcher/orders/{id}/result`: the first result ends the order once (`done`, `failed` with its fault
  and tail), clears the boot data and is audited by the device; every later result answers the recorded state and
  changes nothing; another device's order or none is `404`; a body outside the contract is `400`.
- `POST /v1/device/launcher/report`: the newest report per device, replaced; an evidence snapshot stays until the next
  one; the history keeps a changed state of the device, never the moving figures; the answer counts the open orders.
- An organization's own device gets `403` on every route; with the switch off no route exists (`404`), and the job
  does nothing.
- `launcher.expire`: an order whose `expires_at` passed more than `RESULT_GRACE_S` ago ends `expired`, its boot data
  cleared, audited by the hub.
"""

from __future__ import annotations

import base64
import json
import threading
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agent_hub.crypto.ids import uuid7
from agent_hub.launcher import jobs, orders
from tests.platform.hub.conftest import HubHarness, switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.launcher.support import (
    BOOT,
    EVIDENCE,
    ORDERS,
    REPORT,
    SHA,
    Bench,
    done,
    failed,
    report,
    result_path,
    start_params,
)
from tests.platform.hub.orgs.support import World

INVALID = {"contract": False}


def _b64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _job(hub: HubHarness) -> int:
    return jobs.expire(SimpleNamespace(config=hub.config, pool=hub.pool, clock=hub.clock))


# --- the queue -------------------------------------------------------------------------------------------------------


def test_an_order_is_queued_once_by_its_id_and_audited(bench: Bench) -> None:
    order_id = uuid7()
    first = bench.enqueue("start", start_params(), order_id=order_id)
    again = bench.enqueue("start", start_params(), order_id=order_id)
    assert first == again
    assert (first.state, first.kind, first.boot) == ("queued", "start", b"#cloud-config\n")
    assert "boot" not in first.spec
    assert first.expires_at - first.created_at == orders.ORDER_TTL
    assert bench.audits(order_id) == [("hub", "queued", None)]
    with pytest.raises(orders.OrderConflict):
        bench.enqueue("start", start_params(vm="vm-0000000f"), order_id=order_id)
    with pytest.raises(orders.OrderConflict):
        bench.enqueue("stop", order_id=order_id)


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("resize", {"vm_id": "vm-0a1b2c3d"}),
        ("start", {**start_params(), "cpus": 3}),
        ("start", {**start_params(), "network": "host"}),
        ("start", {key: value for key, value in start_params().items() if key != "boot"}),
        ("start", {**start_params(), "image": {"name": "golden"}}),
        ("stop", {"vm_id": "session-of-a-person"}),
        ("stop", {"vm_id": "vm-0a1b2c3d", "image_sha256": SHA}),
        ("delete", {"vm_id": "vm-0a1b2c3d", "image_sha256": SHA}),
        ("delete", {}),
    ],
)
def test_an_order_outside_the_contract_is_never_queued(bench: Bench, kind: str, params: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="order"):
        bench.enqueue(kind, params)
    assert bench.rows("SELECT count(*) FROM hub.launcher_order") == [(0,)]


def test_an_order_id_is_a_uuid7(bench: Bench) -> None:
    with pytest.raises(ValueError, match="UUIDv7"):
        bench.enqueue(order_id=str(uuid.uuid4()))
    assert bench.rows("SELECT count(*) FROM hub.launcher_order") == [(0,)]


def test_only_a_platform_device_gets_orders(bench: Bench, world: World) -> None:
    with pytest.raises(orders.NotPlatform):
        bench.enqueue(device=world.device("org"))
    unknown = uuid.UUID(uuid7())
    with pytest.raises(orders.NotPlatform), bench.hub.pool.connection() as connection, connection.transaction():
        orders.enqueue(connection, unknown, "stop", {"vm_id": "vm-0a1b2c3d"}, now=bench.hub.clock(), order_id=unknown)


def test_a_device_holds_at_most_queue_max_queued_orders(bench: Bench) -> None:
    for _ in range(orders.QUEUE_MAX):
        bench.enqueue()
    with pytest.raises(orders.QueueFull):
        bench.enqueue()
    bench.enqueue(device=bench.other)  # the bound is per device
    first = bench.rows(
        "SELECT id FROM hub.launcher_order WHERE device_id = %s ORDER BY created_at, id", bench.device.id
    )
    assert bench.client.post(result_path(first[0][0]), json=done()).json() == {"state": "done"}
    bench.enqueue()  # an ended order frees its place


def test_a_producer_never_waits_for_another_producer_of_the_device(bench: Bench) -> None:
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with bench.hub.pool.connection() as connection, connection.transaction():
            connection.execute(orders._LOCK, (uuid.UUID(bench.device.id),))
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        with pytest.raises(orders.QueueBusy):
            bench.enqueue()
        bench.enqueue(device=bench.other)
    finally:
        release.set()
        holder.join()
    bench.enqueue()


# --- GET /v1/device/launcher/orders -----------------------------------------------------------------------------------


def test_the_device_gets_its_own_queued_orders_oldest_first_each_signed(bench: Bench) -> None:
    start = bench.enqueue("start", start_params())
    bench.hub.clock.advance(1)
    stop = bench.enqueue("stop")
    bench.hub.clock.advance(1)
    deleted = bench.enqueue("delete", {"image_sha256": SHA})
    bench.enqueue(device=bench.other)
    answer = bench.client.get(ORDERS).json()
    assert answer["report_s"] == orders.REPORT_S == 15
    assert [order["id"] for order in answer["orders"]] == [str(start.id), str(stop.id), str(deleted.id)]
    assert answer["orders"][0]["params"] == start_params()
    assert answer["orders"][0]["params"]["boot"] == BOOT
    assert answer["orders"][2]["params"] == {"image_sha256": SHA}
    signer = bench.hub.config.signer()
    public = Ed25519PublicKey.from_public_bytes(signer.public_key)
    for order in answer["orders"]:
        assert order["key_id"] == signer.key_id
        assert order["device_id"] == bench.device.id
        unsigned = {key: value for key, value in order.items() if key not in ("key_id", "sig")}
        text = b"agent-launcher-order/v1\n" + json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
        public.verify(_b64u(order["sig"]), text)  # raises on a wrong signature
    assert bench.client.get(ORDERS).json() == answer  # the same bytes at every hand-out
    other = bench.other_client.get(ORDERS).json()["orders"]
    assert [order["device_id"] for order in other] == [bench.other.id]


def test_a_signature_covers_every_field_of_the_order(bench: Bench) -> None:
    stop = bench.enqueue("stop")
    served = bench.client.get(ORDERS).json()["orders"][0]
    assert served["id"] == str(stop.id)
    public = Ed25519PublicKey.from_public_bytes(bench.hub.config.signer().public_key)
    unsigned = {key: item for key, item in served.items() if key not in ("key_id", "sig")}
    public.verify(_b64u(served["sig"]), orders.signed_text(unsigned))
    for field, value in (("kind", "delete"), ("device_id", bench.other.id), ("params", {"vm_id": "vm-00000000"})):
        with pytest.raises(InvalidSignature):
            public.verify(_b64u(served["sig"]), orders.signed_text(unsigned | {field: value}))


def test_an_order_past_its_begin_or_ended_is_no_longer_served(bench: Bench) -> None:
    short = bench.enqueue(ttl=timedelta(seconds=30))
    ended = bench.enqueue()
    kept = bench.enqueue()
    assert bench.client.post(result_path(ended.id), json=done()).status_code == 200
    bench.hub.clock.advance(31)
    assert [order["id"] for order in bench.client.get(ORDERS).json()["orders"]] == [str(kept.id)]
    assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", short.id) == [("queued",)]


# --- POST /v1/device/launcher/orders/{id}/result ----------------------------------------------------------------------


def test_the_first_result_ends_the_order_once(bench: Bench) -> None:
    start = bench.enqueue("start", start_params())
    assert bench.client.post(result_path(start.id), json=done()).json() == {"state": "done"}
    row = bench.rows(
        "SELECT state, boot, fault, tail, ended_at IS NOT NULL FROM hub.launcher_order WHERE id = %s", start.id
    )
    assert row == [("done", None, None, None, True)]
    assert bench.audits(start.id) == [("hub", "queued", None), ("device", "done", None)]
    assert bench.client.post(result_path(start.id), json=done()).json() == {"state": "done"}
    assert bench.client.post(result_path(start.id), json=failed()).json() == {"state": "done"}
    assert bench.audits(start.id) == [("hub", "queued", None), ("device", "done", None)]
    kept = bench.rows(
        "SELECT op, old_values, sel_kind, sel_id::text FROM hub.row_history WHERE table_name = 'launcher_order'"
    )
    assert kept == [("update", {"state": "queued"}, "device", bench.device.id)]  # never the boot data


def test_a_failed_result_keeps_its_fault_and_tail(bench: Bench) -> None:
    stop = bench.enqueue()
    answer = bench.client.post(result_path(stop.id), json=failed("not_found", "FATA[0000] instance does not exist"))
    assert answer.json() == {"state": "failed"}
    assert bench.rows("SELECT state, fault, tail FROM hub.launcher_order WHERE id = %s", stop.id) == [
        ("failed", "not_found", "FATA[0000] instance does not exist")
    ]
    assert bench.audits(stop.id)[-1] == ("device", "failed", "not_found")
    deadline = bench.enqueue()
    assert bench.client.post(result_path(deadline.id), json=failed("deadline", None)).json() == {"state": "failed"}
    assert bench.rows("SELECT fault, tail FROM hub.launcher_order WHERE id = %s", deadline.id) == [("deadline", None)]


def test_a_result_of_another_devices_order_or_of_none_is_not_found(bench: Bench) -> None:
    theirs = bench.enqueue(device=bench.other)
    assert bench.client.post(result_path(theirs.id), json=done()).status_code == 404
    assert bench.client.post(result_path(uuid7()), json=done()).status_code == 404
    assert bench.client.post(result_path("not-an-id"), json=done(), extensions=INVALID).status_code == 404
    assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", theirs.id) == [("queued",)]


@pytest.mark.parametrize(
    "body",
    [
        {**done(), "fault": "deadline"},
        {**failed(), "fault": None},
        {**failed(), "fault": "timeout"},
        {**failed(), "tail": "x" * 2049},
        {**done(), "tail": "x"},
        {**done(), "schema": "launcher-result/v2"},
        {**done(), "outcome": "retry"},
        {key: value for key, value in done().items() if key != "schema"},
        {**done(), "vm_log": "x"},
    ],
)
def test_a_result_outside_the_contract_is_refused(bench: Bench, body: dict[str, Any]) -> None:
    stop = bench.enqueue()
    assert bench.client.post(result_path(stop.id), json=body, extensions=INVALID).status_code == 400
    assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", stop.id) == [("queued",)]


def test_a_result_after_the_begin_but_before_the_expiry_still_counts(bench: Bench) -> None:
    stop = bench.enqueue(ttl=timedelta(seconds=30))
    bench.hub.clock.advance(60)
    assert bench.client.post(result_path(stop.id), json=done()).json() == {"state": "done"}


# --- POST /v1/device/launcher/report ----------------------------------------------------------------------------------


def test_the_report_is_stored_replaced_and_counts_the_open_orders(bench: Bench) -> None:
    assert bench.client.post(REPORT, json=report()).json() == {"open_orders": 0}
    bench.enqueue()
    bench.enqueue(device=bench.other)
    assert bench.client.post(REPORT, json=report(uptime_s=3615)).json() == {"open_orders": 1}
    stored = bench.rows(
        "SELECT version, uptime_s, instances, capacity->>'disk_container_free_mib', evidence FROM hub.launcher_report"
        " WHERE device_id = %s",
        bench.device.id,
    )
    assert stored == [("1.0.0", 3615, [{"vm_id": "vm-0a1b2c3d", "state": "Running"}], "400000", None)]
    assert bench.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'launcher_report'") == [(0,)]
    device_rows = "SELECT count(*) FROM hub.audit WHERE action = 'device.launcher_order' AND actor_kind = 'device'"
    assert bench.rows(device_rows) == [(0,)]  # a report writes no audit row of its own (audit/generic_routes.py)


def test_a_changed_state_of_the_device_is_kept_and_the_evidence_stays(bench: Bench) -> None:
    bench.client.post(REPORT, json=report())
    bench.client.post(REPORT, json=report(evidence=EVIDENCE))
    capacity = {**report()["capacity"], "cpu_use_pct": 90}
    bench.client.post(REPORT, json=report(capacity=capacity))  # moving figures only, the evidence stays
    assert bench.rows(
        "SELECT evidence->>'trigger', evidence_at IS NOT NULL, capacity->>'cpu_use_pct' FROM hub.launcher_report"
    ) == [("deadline", True, "90")]
    broken = [{"vm_id": "vm-0a1b2c3d", "state": "Broken"}]
    bench.client.post(REPORT, json=report(instances=broken, version="1.0.1"))
    kept = bench.rows(
        "SELECT old_values, sel_kind FROM hub.row_history WHERE table_name = 'launcher_report' ORDER BY changed_at, id"
    )
    assert [sorted(old) for old, _ in kept] == [["evidence"], ["instances", "version"]]
    assert kept[0][0]["evidence"] is None
    assert kept[1][0]["instances"] == [{"vm_id": "vm-0a1b2c3d", "state": "Running"}]
    assert {kind for _, kind in kept} == {"device"}


@pytest.mark.parametrize(
    "body",
    [
        report(instances=[{"vm_id": "vm-0a1b2c3d", "state": "Paused"}]),
        report(instances=[{"vm_id": "vm-0a1b2c3d", "state": "Running"}] * 2),
        report(running=[uuid7() for _ in range(5)]),
        report(capacity={**report()["capacity"], "cpu_use_pct": 101}),
        report(evidence={**EVIDENCE, "per_user": [{"id": "root", "count": 1}]}),
        report(evidence={**EVIDENCE, "processes": EVIDENCE["processes"] * 201}),
        report(schema="launcher-report/v2"),
        report(version="latest"),
        {**report(), "log": "x"},
    ],
)
def test_a_report_outside_the_contract_is_refused(bench: Bench, body: dict[str, Any]) -> None:
    assert bench.client.post(REPORT, json=body, extensions=INVALID).status_code == 400
    assert bench.rows("SELECT count(*) FROM hub.launcher_report") == [(0,)]


# --- who may call, and the switch -------------------------------------------------------------------------------------


def test_an_organizations_own_device_is_forbidden(world: World, fleet: Fleet, bench: Bench) -> None:
    scene = org_device_scene(world)
    client = fleet.client(scene.device)
    stop = bench.enqueue()
    assert client.get(ORDERS).status_code == 403
    assert client.post(result_path(stop.id), json=done()).status_code == 403
    assert client.post(REPORT, json=report()).status_code == 403
    assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", stop.id) == [("queued",)]


@switched_off
def test_no_route_exists_and_the_job_does_nothing_while_the_switch_is_off(bench: Bench) -> None:
    stop = bench.enqueue(ttl=timedelta(seconds=1))
    assert bench.client.get(ORDERS).status_code == 404
    assert bench.client.post(result_path(stop.id), json=done(), extensions=INVALID).status_code == 404
    assert bench.client.post(REPORT, json=report(), extensions=INVALID).status_code == 404
    bench.hub.clock.advance(orders.RESULT_GRACE_S + 60)
    assert _job(bench.hub) == 0
    assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", stop.id) == [("queued",)]


# --- launcher.expire -----------------------------------------------------------------------------------------------


def test_the_job_expires_an_order_only_after_its_grace(bench: Bench) -> None:
    start = bench.enqueue("start", start_params(), ttl=timedelta(seconds=60))
    answered = bench.enqueue(ttl=timedelta(seconds=60))
    bench.client.post(result_path(answered.id), json=done())
    bench.hub.clock.advance(60 + orders.RESULT_GRACE_S - 1)
    assert _job(bench.hub) == 0
    bench.hub.clock.advance(2)
    assert _job(bench.hub) == 1
    assert bench.rows("SELECT state, boot FROM hub.launcher_order WHERE id = %s", start.id) == [("expired", None)]
    assert bench.audits(start.id) == [("hub", "queued", None), ("hub", "expired", None)]
    assert bench.client.post(result_path(start.id), json=done()).json() == {"state": "expired"}
    assert bench.audits(start.id)[-1] == ("hub", "expired", None)


def test_the_job_ends_more_than_one_batch(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orders, "SWEEP_LIMIT", 2)
    for device in (bench.device, bench.other):
        for _ in range(3):
            bench.enqueue(device=device, ttl=timedelta(seconds=1))
    bench.hub.clock.advance(orders.RESULT_GRACE_S + 5)
    assert _job(bench.hub) == 6
    assert bench.rows("SELECT DISTINCT state FROM hub.launcher_order") == [("expired",)]
