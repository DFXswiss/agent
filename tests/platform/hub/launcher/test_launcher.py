"""U-HUB-launcher (ADR-2020 sections 3 and 4, package ML-03, contracts/changes/ML-03.md): the hub's order queue per
device for the minimal VM launcher, its three device routes behind the switch `vm_launcher` and the job
`launcher.expire`.

- Queue (`agent_hub.launcher.orders.enqueue`): only a platform device, only an order inside the contract, idempotent
  by its ID, at most `QUEUE_MAX` queued orders per device, never waiting for another producer's lock, audited `queued`;
  the largest start order with the longest image address fits the stored bound of an order's parameters.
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
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, prepare, verify_chain
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.launcher import jobs, models, orders, reports
from agent_hub.launcher.models import ReportRequest, ResultRequest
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
    with pytest.raises(orders.OrderConflict):  # the boot data count while the start is queued
        bench.enqueue("start", start_params(boot="b3RoZXIK"), order_id=order_id)


def test_an_ended_start_is_the_same_order_when_queued_again(bench: Bench) -> None:
    """Review 1 of #2109: the end of a start clears its boot data, so a repeated `enqueue` of its ID compares the order
    without them; it returns the ended order and queues and audits nothing; other parameters stay a conflict."""
    order_id = uuid7()
    first = bench.enqueue("start", start_params(), order_id=order_id)
    assert bench.client.post(result_path(first.id), json=done()).json() == {"state": "done"}
    again = bench.enqueue("start", start_params(), order_id=order_id)
    assert (again.id, again.state, again.boot) == (first.id, "done", None)
    assert bench.audits(order_id) == [("hub", "queued", None), ("device", "done", None)]
    assert bench.rows("SELECT count(*) FROM hub.launcher_order") == [(1,)]
    with pytest.raises(orders.OrderConflict):
        bench.enqueue("start", start_params(vm="vm-0000000f"), order_id=order_id)


def test_an_ended_start_names_its_spec_and_the_reserve_and_no_boot_data(bench: Bench) -> None:
    """Review 2 at 1e34d695: `Order.params` of a start whose result cleared its boot data is the stored spec with the
    hub's `RESERVE_GIB` and without `boot`, and it leaves the stored spec as it was."""
    order_id = uuid7()
    queued = bench.enqueue("start", start_params(), order_id=order_id)
    assert bench.client.post(result_path(queued.id), json=done()).json() == {"state": "done"}
    ended = bench.enqueue("start", start_params(), order_id=order_id)
    assert (ended.state, ended.boot) == ("done", None)
    stored = {key: value for key, value in start_params().items() if key != "boot"}
    params = ended.params()
    assert {key: value for key, value in params.items() if key != orders.RESERVED} == stored
    assert params[orders.RESERVED] == orders.RESERVE_GIB
    assert "boot" not in params
    params["vm_id"] = "vm-0000000f"  # the answer is a copy: changing it changes no stored spec
    assert dict(ended.spec) == stored
    assert bench.rows("SELECT spec FROM hub.launcher_order WHERE id = %s", ended.id) == [(stored,)]


def test_an_id_stored_by_another_producer_meanwhile_is_the_repeat_path(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2109: when the insert finds the ID taken (`ON CONFLICT DO NOTHING` returns no row) - another
    transaction stored it between the read and the insert - `enqueue` takes the repeat path: it returns the stored order
    and audits no second `queued`. The other producer is simulated by the queue's count, which stores the row first."""
    order_id = uuid7()
    other_producer = (
        "WITH other AS (INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at)"
        f" SELECT '{order_id}'::uuid, %s::uuid, 'stop', '{{\"vm_id\": \"vm-0a1b2c3d\"}}'::jsonb, 'queued', now(),"
        " now() + interval '5 minutes' RETURNING 1) SELECT 0 FROM other, (SELECT %s::int) bound"
    )
    monkeypatch.setattr(orders, "_COUNT", other_producer)
    found = bench.enqueue("stop", order_id=order_id)
    assert (str(found.id), found.state) == (order_id, "queued")
    assert bench.audits(order_id) == []  # the other producer audits its own order; this call audited none
    monkeypatch.undo()
    conflict = uuid7()
    monkeypatch.setattr(orders, "_COUNT", other_producer.replace(order_id, conflict))
    with pytest.raises(orders.OrderConflict):
        bench.enqueue("stop", {"vm_id": "vm-0000000f"}, order_id=conflict)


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


LONGEST = "https://" + ("Az09._~:/?#[]@!$&'()*+,;=%-" * 80)[: models.ADDRESS_MAX - len("https://")]
"""An address of `models.ADDRESS_MAX` characters made of every character of `models.ADDRESS_CHARS`."""


def _largest_start(address: str) -> dict[str, Any]:
    """The largest start order the contract allows (the largest size of the class table, the largest image), its image
    named by `address`."""
    image = {"sha256": SHA, "size_bytes": 1_099_511_627_776, "address": address}
    return {**start_params(), "image": image, "cpus": 16, "memory_mib": 1_048_576, "disk_gib": 4096}


def test_the_largest_start_with_the_longest_address_fits_the_stored_bound(bench: Bench) -> None:
    """Review 2 of #2231 at e1f064b: the stored parameters of an order are at most 4,096 bytes as text (the check of
    `hub.launcher_order.spec`); an address takes exactly as many bytes as characters (`models.ADDRESS_CHARS`, nothing
    JSON escapes), so the largest start order with the longest address is queued through the real transaction."""
    order = bench.enqueue("start", _largest_start(LONGEST))
    assert order.spec["image"]["address"] == LONGEST
    stored = "SELECT octet_length(spec::text), octet_length(spec->'image'->>'address') FROM hub.launcher_order"
    [(size, address)] = bench.rows(stored + " WHERE id = %s", str(order.id))
    assert address == models.ADDRESS_MAX
    assert size <= 4096


@pytest.mark.parametrize(
    "address", [LONGEST + "a", LONGEST[:-1] + '"', LONGEST[:-1] + "\\"], ids=["beyond", "quote", "backslash"]
)
def test_an_address_beyond_the_bound_or_with_an_escaped_character_is_never_queued(bench: Bench, address: str) -> None:
    """One character more, or the quotation mark or the backslash - which JSON writes in two bytes, so an address of
    them could break the stored bound - is out of the contract (`models.ADDRESS_PATTERN`): nothing is queued."""
    with pytest.raises(ValueError, match="order"):
        bench.enqueue("start", _largest_start(address))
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
    # the start names the hub's reserve, which no producer names and no row stores
    assert answer["orders"][0]["params"] == {**start_params(), "reserve_gib": orders.RESERVE_GIB}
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


# --- the global audit lock (ADR-1191, `agent_hub.audit.readwait.record_targeted`) -------------------------------------

WAITING_ROWS = (
    "SELECT action, target_id, detail->>'event', detail->>'route' FROM hub.audit_read_wait WHERE chained_seq IS NULL"
    " ORDER BY id"
)


@contextmanager
def _audit_lock_held(bench: Bench) -> Iterator[None]:
    """Another transaction holds the global audit lock until the block ends (a chain writer before its commit)."""
    with bench.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def _sent(worker: ThreadPoolExecutor, call: Callable[[], Any]) -> Any:
    """`call` in the worker's thread, failing after 10 s: a call that waited for the held lock never ends in time. The
    worker is made before the lock is taken (`with ThreadPoolExecutor(...) as worker, _audit_lock_held(...)`, as
    `tests/platform/hub/core/test_read_log_wait.py` does), so the lock is let go before the executor joins its thread
    and a waiting call fails the test after 10 s instead of hanging it."""
    return worker.submit(call).result(timeout=10)


@pytest.fixture
def chain(monkeypatch: pytest.MonkeyPatch) -> Callable[[Any], dict[int, int]]:
    """The passes of `readwait.chain_all`, run only by the test: the read log's sweeper of the test hub finds nothing to
    do meanwhile, so the waiting rows the test asserts are not appended behind its back."""
    passes = readwait.chain_all
    monkeypatch.setattr(readwait, "chain_all", lambda *args, **kwargs: {})
    return passes


def _seqs(bench: Bench, order_id: object) -> dict[str, int]:
    """The chain place of each step of an order (`seq` by its event)."""
    rows = bench.rows(
        "SELECT detail->>'event', seq FROM hub.audit WHERE action = 'device.launcher_order' AND target_id = %s",
        str(order_id),
    )
    return {str(event): int(seq) for event, seq in rows}


def test_no_route_no_producer_and_no_job_waits_for_the_audit_lock(
    bench: Bench, chain: Callable[[Any], dict[int, int]]
) -> None:
    start = bench.enqueue("start", start_params())
    stop = bench.enqueue()
    with ThreadPoolExecutor(max_workers=1) as worker, _audit_lock_held(bench):
        assert _sent(worker, lambda: bench.client.get(ORDERS)).status_code == 200
        assert _sent(worker, lambda: bench.client.post(result_path(start.id), json=done())).json() == {"state": "done"}
        assert _sent(worker, lambda: bench.client.post(result_path(start.id), json=done())).json() == {"state": "done"}
        assert _sent(worker, lambda: bench.client.post(result_path(uuid7()), json=done())).status_code == 404
        assert _sent(worker, lambda: bench.client.post(REPORT, json=report())).json() == {"open_orders": 1}
        held = _sent(worker, bench.enqueue)
        bench.hub.clock.advance(orders.ORDER_TTL.total_seconds() + orders.RESULT_GRACE_S + 1)
        assert _sent(worker, lambda: _job(bench.hub)) == 2
    waiting = bench.rows(WAITING_ROWS)
    launcher = [(target, event) for action, target, event, _ in waiting if action == orders.AUDIT]
    assert launcher[:2] == [(str(start.id), "done"), (str(held.id), "queued")]
    assert sorted(launcher[2:]) == sorted([(str(held.id), "expired"), (str(stop.id), "expired")])
    routes = {route for action, _, _, route in waiting if action in ("request.write", "request.refused")}
    assert routes == {"/v1/device/launcher/orders/{id}/result", "/v1/device/launcher/report"}
    assert any(action == "read.device.launcher_orders" for action, _, _, _ in waiting)
    chain(bench.hub.pool)
    assert bench.rows("SELECT count(*) FROM hub.audit_read_wait WHERE chained_seq IS NULL") == [(0,)]
    for order, steps in ((start, ["queued", "done"]), (held, ["queued", "expired"]), (stop, ["queued", "expired"])):
        assert [event for _, event, _ in bench.audits(order.id)] == steps
    with bench.hub.pool.connection() as connection:
        assert verify_chain(connection).ok


def test_a_result_waits_behind_its_queued_row_that_waits(bench: Bench, chain: Callable[[Any], dict[int, int]]) -> None:
    """The order is queued while another transaction holds the audit lock, so its `queued` row waits; once the lock is
    free the result's `done` row is stored behind it, not appended at once, and the pass appends both in their order."""
    with ThreadPoolExecutor(max_workers=1) as worker, _audit_lock_held(bench):
        order = _sent(worker, bench.enqueue)
    assert bench.client.post(result_path(order.id), json=done()).json() == {"state": "done"}
    waiting = [(target, event) for action, target, event, _ in bench.rows(WAITING_ROWS) if action == orders.AUDIT]
    assert waiting == [(str(order.id), "queued"), (str(order.id), "done")]
    assert _seqs(bench, order.id) == {}
    chain(bench.hub.pool)
    seqs = _seqs(bench, order.id)
    assert seqs["queued"] < seqs["done"]
    assert bench.rows("SELECT count(*) FROM hub.audit_read_wait WHERE chained_seq IS NULL") == [(0,)]


def _row(bench: Bench, target: str, event: str, action: str = orders.AUDIT) -> AuditRow:
    return AuditRow(
        at=bench.hub.clock(),
        actor_kind="hub",
        action=action,
        result="ok",
        device_id=uuid.UUID(bench.device.id),
        target_kind="launcher_order",
        target_id=target,
        detail={"order_id": target, "kind": "stop", "event": event, "fault": None},
    )


def test_record_targeted_orders_per_target(bench: Bench, chain: Callable[[Any], dict[int, int]]) -> None:
    """A row whose order still has a waiting row is stored behind it although the lock is free; a row of another order
    is appended at once; with the lock held every row waits, in its order; an empty list writes nothing."""
    first, other, third = uuid7(), uuid7(), uuid7()
    with bench.hub.pool.connection() as connection, connection.transaction():
        readwait.store(connection, prepare(_row(bench, first, "queued")))
        stored = readwait.record_targeted(connection, [_row(bench, first, "done"), _row(bench, other, "queued")])
        assert readwait.record_targeted(connection, []) == []
    assert len(stored) == 1
    waiting = [(target, event) for _, target, event, _ in bench.rows(WAITING_ROWS)]
    assert waiting == [(first, "queued"), (first, "done")]
    assert list(_seqs(bench, other)) == ["queued"]
    rows = [_row(bench, other, "done"), _row(bench, third, "queued")]

    def recorded() -> list[int]:
        # its own connection in the worker's thread: a waiting call holds no connection of the test's thread
        with bench.hub.pool.connection() as connection, connection.transaction():
            return readwait.record_targeted(connection, rows)

    with ThreadPoolExecutor(max_workers=1) as worker, _audit_lock_held(bench):
        assert len(_sent(worker, recorded)) == 2
    assert [(target, event) for _, target, event, _ in bench.rows(WAITING_ROWS)][2:] == [
        (other, "done"),
        (third, "queued"),
    ]
    chain(bench.hub.pool)
    for target in (first, other):
        seqs = _seqs(bench, target)
        assert seqs["queued"] < seqs["done"]


@pytest.mark.parametrize("actions", [("device.pause",), (orders.AUDIT, "device.pause")])
def test_record_targeted_takes_the_rows_of_one_targeted_action_only(bench: Bench, actions: tuple[str, ...]) -> None:
    rows = [_row(bench, uuid7(), "done", action) for action in actions]
    with pytest.raises(ValueError, match=r"device\.launcher_order"), bench.hub.pool.connection() as connection:
        readwait.record_targeted(connection, rows)
    assert bench.rows(WAITING_ROWS) == []


# --- no result and no report waits for another writer of its row (ADR-1191) ------------------------------------------

STORED_REPORT = "SELECT uptime_s, evidence IS NOT NULL FROM hub.launcher_report WHERE device_id = %s"


@contextmanager
def _held(bench: Bench, write: Callable[[Any], object]) -> Iterator[None]:
    """`write(connection)` in another transaction that stays open until the block ends and is committed then: a writer
    of the launcher's rows before its commit."""
    with bench.hub.pool.connection() as writer, writer.transaction():
        write(writer)
        yield


def _busy(answer: Any) -> None:
    assert answer.status_code == 503, answer.text
    assert answer.headers["Retry-After"] == "1"


def test_a_result_never_waits_for_a_second_result_of_its_order(bench: Bench) -> None:
    """Review 2 at 203bb928, finding 3: while a second result of the order is stored (its transaction holds the order's
    row before its commit), a result answers `503 unavailable` with `Retry-After: 1` at once and changes nothing, so the
    launcher keeps it; sent again after the commit, it answers the recorded state, and the order ended once."""
    stop = bench.enqueue()
    second = ResultRequest.model_validate(failed())
    now = bench.hub.clock()

    def other_result(connection: Any) -> object:
        return orders.record_result(connection, uuid.UUID(bench.device.id), stop.id, second, now=now)

    with ThreadPoolExecutor(max_workers=1) as worker, _held(bench, other_result):
        _busy(_sent(worker, lambda: bench.client.post(result_path(stop.id), json=done())))
        assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", stop.id) == [("queued",)]
    assert bench.client.post(result_path(stop.id), json=done()).json() == {"state": "failed"}
    assert bench.audits(stop.id) == [("hub", "queued", None), ("device", "failed", "limactl")]


def test_a_result_never_waits_for_the_expiry_of_its_order(bench: Bench) -> None:
    """Review 2 at 203bb928, finding 3: while the job `launcher.expire` holds the order's row before its commit, a
    result answers `503 unavailable` with `Retry-After: 1` at once and changes nothing; sent again after the commit, it
    answers `expired`, and the order never ends `done`."""
    stop = bench.enqueue(ttl=timedelta(seconds=1))
    bench.hub.clock.advance(orders.RESULT_GRACE_S + 5)
    now = bench.hub.clock()

    def job(connection: Any) -> object:
        ended = orders.expire(connection, now)
        assert [order_id for order_id, _, _ in ended] == [stop.id]
        return ended

    with ThreadPoolExecutor(max_workers=1) as worker, _held(bench, job):
        _busy(_sent(worker, lambda: bench.client.post(result_path(stop.id), json=done())))
        assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", stop.id) == [("queued",)]
    assert bench.client.post(result_path(stop.id), json=done()).json() == {"state": "expired"}
    assert bench.audits(stop.id) == [("hub", "queued", None), ("hub", "expired", None)]


def test_a_report_never_waits_for_another_report_of_the_device(bench: Bench) -> None:
    """Review 2 at 203bb928, finding 4: while another report of the device is stored (its transaction holds the device's
    claim and row before its commit), a report answers `503 unavailable` with `Retry-After: 1` at once and stores
    nothing, so its evidence snapshot is not acknowledged; another device reports meanwhile, and the report sent again
    after the commit is stored with its snapshot."""
    first = ReportRequest.model_validate(report(uptime_s=3600))
    now = bench.hub.clock()

    def other_report(connection: Any) -> object:
        return reports.store(connection, uuid.UUID(bench.device.id), first, now=now)

    later = report(uptime_s=3615, evidence=EVIDENCE)
    with ThreadPoolExecutor(max_workers=1) as worker, _held(bench, other_report):
        _busy(_sent(worker, lambda: bench.client.post(REPORT, json=later)))
        assert _sent(worker, lambda: bench.other_client.post(REPORT, json=report())).json() == {"open_orders": 0}
    assert bench.rows(STORED_REPORT, bench.device.id) == [(3600, False)]
    assert bench.client.post(REPORT, json=later).json() == {"open_orders": 0}
    assert bench.rows(STORED_REPORT, bench.device.id) == [(3615, True)]


def test_a_first_report_never_waits_for_a_writer_of_the_device_row(bench: Bench) -> None:
    """Review 2 at b4c25770, finding 2: while a writer holds the device row `FOR UPDATE` (as `platform.vm_class` and
    `platform.retire` do), the first report of the device, whose insert would check its foreign key, answers
    `503 unavailable` with `Retry-After: 1` at once and stores nothing; another device reports meanwhile, and the report
    sent again after the writer's commit is stored with its snapshot."""

    def device_writer(connection: Any) -> object:
        return connection.execute("SELECT 1 FROM hub.device WHERE id = %s FOR UPDATE", (bench.device.id,)).fetchone()

    later = report(uptime_s=3615, evidence=EVIDENCE)
    with ThreadPoolExecutor(max_workers=1) as worker, _held(bench, device_writer):
        _busy(_sent(worker, lambda: bench.client.post(REPORT, json=later)))
        assert bench.rows(STORED_REPORT, bench.device.id) == []
        assert _sent(worker, lambda: bench.other_client.post(REPORT, json=report())).json() == {"open_orders": 0}
    assert bench.client.post(REPORT, json=later).json() == {"open_orders": 0}
    assert bench.rows(STORED_REPORT, bench.device.id) == [(3615, True)]


def test_a_report_of_a_device_without_its_row_is_refused_forbidden(bench: Bench) -> None:
    """Review 1 pass 37 at 24b9dd0f: the route refuses a device that is no platform device before (`routes._work`);
    called without that check for a device that has no row, `reports.store` refuses it `forbidden`, never with a foreign
    key error, and stores nothing."""
    unknown = uuid.UUID(uuid7())
    body = ReportRequest.model_validate(report())
    with bench.hub.pool.connection() as connection, connection.transaction(), pytest.raises(HubError) as refused:
        reports.store(connection, unknown, body, now=bench.hub.clock())
    assert refused.value.code == "forbidden"
    assert bench.rows(STORED_REPORT, unknown) == []


def test_a_result_never_answers_queued(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 at b4c25770, finding 3: the claim finds no queued row, but the later read of the order does (a producer
    committed it between the two statements, simulated by a claim that finds nothing): the result answers
    `503 unavailable` with `Retry-After: 1`, never the state `queued`, and writes nothing; sent again with the real
    claim, it ends the order once with one audit row."""
    stop = bench.enqueue()
    monkeypatch.setattr(orders, "_CLAIM", "SELECT 1 FROM hub.launcher_order WHERE id = %s AND device_id = %s AND false")
    _busy(bench.client.post(result_path(stop.id), json=done()))
    assert bench.rows("SELECT state FROM hub.launcher_order WHERE id = %s", stop.id) == [("queued",)]
    assert bench.audits(stop.id) == [("hub", "queued", None)]
    monkeypatch.undo()
    assert bench.client.post(result_path(stop.id), json=done()).json() == {"state": "done"}
    assert bench.audits(stop.id) == [("hub", "queued", None), ("device", "done", None)]
