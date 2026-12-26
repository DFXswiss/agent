"""U-HUB-device-retire: a platform operator retires a device that will not return
(`POST /v1/platform/devices/{device}/retire`, ADR-1006 C1-C8, 03-api.md section 4.11).

Only the platform role `operator` may, for every device of the platform overview, and only while the device is
offline; the body is closed and `confirm` names the path's device again. One transaction marks the device `removed`
with who, when and why, deletes its VM rows, fails its open device requests, revokes its DFX key and writes
`device.retire`; a repeat answers the stored values and writes nothing. The device is refused from then on, is in no
device list (the org device list keeps its row with the mark), stays retired (the trigger and the projections of the
platform log) and the answer names what only a key holder can still do. Off, the route does not exist."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.platform import projections
from agent_hub.platform import retire as retire_module
from agent_hub.platform import routes as platform_routes
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin, read
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import audit_rows

REASON = "Mac mini in office 2 is broken for good"
RETIRED = "SELECT state, retired_at, retired_by, retire_reason FROM hub.device WHERE id = %s"


def post(user: Actor, device: str, body: dict[str, Any] | None = None, *, checked: bool = True) -> Any:
    options: dict[str, Any] = {} if checked else {"extensions": {"contract": False}}
    sent = {"reason": REASON, "confirm": device} if body is None else body
    return user.browser.post(f"/v1/platform/devices/{device}/retire", json=sent, **options)


def retire(user: Actor, device: str, reason: str = REASON) -> dict[str, Any]:
    response = post(user, device, {"reason": reason, "confirm": device})
    assert response.status_code == 200, response.text
    return dict(response.json())


def own_device(watch: Watch) -> str:
    """The org device of `mine`, bound to its org as an org enrollment stores it, and offline."""
    watch.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", watch.mine.id, watch.own.id)
    watch.desk.offline(watch.own)
    return watch.own.id


def leave(watch: Watch, device: str) -> None:
    """An admin of `mine` removed the device from the org (its membership row, as the projection of `remove`)."""
    watch.desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        watch.mine.id,
        device,
    )


def device_request(watch: Watch, device: str, state: str) -> str:
    request = uuid7()
    now = watch.now()
    watch.desk.execute(
        "INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at)"
        " VALUES (%s, %s, %s, 'credential.check', %s, 'x', %s, %s)",
        request,
        watch.admin.id,
        device,
        state,
        now,
        now.replace(year=now.year + 1),
    )
    return request


def dfx_key(watch: Watch, org: str, device: str) -> None:
    watch.desk.execute(
        "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at) VALUES (%s, %s, %s, %s)",
        uuid7(),
        org,
        device,
        watch.now(),
    )


def issuer(watch: Watch, device: Actor) -> None:
    """The device announced itself as DFX key issuer (`dfx_key_state {issuer: true}`, `hub.dfx_issuer`)."""
    watch.desk.execute("INSERT INTO hub.dfx_issuer (device_id, announced_at) VALUES (%s, %s)", device.id, watch.now())


def reconciled(published: MemoryPublisher) -> list[str]:
    """The devices hinted `reconcile`, in the order of the hints."""
    return [
        str(item.audience.id)
        for item in published.items()
        if item.audience.kind == "device" and item.frame == "reconcile"
    ]


def decertified_hints(published: MemoryPublisher, device: str) -> int:
    return sum(
        1
        for item in published.items()
        if item.audience.kind == "device" and str(item.audience.id) == device and item.frame == "decertified"
    )


# ------------------------------------------------------------------------------------------------ who may retire


def test_only_platform_operators_retire_a_device(watch: Watch) -> None:
    device = own_device(watch)
    body = {"reason": REASON, "confirm": device}
    assert watch.hub.anon.post(f"/v1/platform/devices/{device}/retire", json=body).status_code == 401
    for user in (watch.admin, admin(watch, "inviter")):  # the org's own admin, a platform admin who only invites
        response = post(user, device, body)
        assert (response.status_code, response.json()["error"]) == (403, "forbidden")
        # the role is checked before the confirmation
        wrong = post(user, device, {"reason": REASON, "confirm": new_id()})
        assert (wrong.status_code, wrong.json()["error"]) == (403, "forbidden")
    assert watch.desk.rows(RETIRED, device) == [("active", None, None, None)]
    assert audit_rows(watch.desk, "device.retire") == []


# ------------------------------------------------------------------------------------------------ the request


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({"confirm": "DEVICE"}, "/reason"),
        ({"reason": REASON}, "/confirm"),
        ({"reason": "", "confirm": "DEVICE"}, "/reason"),
        ({"reason": "   ", "confirm": "DEVICE"}, "/reason"),
        ({"reason": "two\nlines", "confirm": "DEVICE"}, "/reason"),
        ({"reason": "x" * 201, "confirm": "DEVICE"}, "/reason"),
        ({"reason": 7, "confirm": "DEVICE"}, "/reason"),
        ({"reason": REASON, "confirm": "UPPER"}, "/confirm"),
        ({"reason": REASON, "confirm": "not-a-uuid"}, "/confirm"),
        ({"reason": REASON, "confirm": None}, "/confirm"),
        ({"reason": REASON, "confirm": "DEVICE", "force": True}, ""),
    ],
)
def test_a_body_out_of_form_is_refused(watch: Watch, body: dict[str, Any], pointer: str) -> None:
    device = own_device(watch)
    sent = {
        key: device if value == "DEVICE" else device.upper() if value == "UPPER" else value
        for key, value in body.items()
    }
    # the body is checked first: also a user without the role gets 400
    for user in (admin(watch), watch.admin):
        response = post(user, device, sent, checked=False)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
        assert response.json()["detail"]["pointers"] == [pointer]
    assert watch.desk.rows(RETIRED, device) == [("active", None, None, None)]


def test_confirm_must_name_the_device_of_the_path(watch: Watch) -> None:
    device = own_device(watch)
    for other in (new_id(), watch.shared.id):
        response = post(admin(watch), device, {"reason": REASON, "confirm": other}, checked=False)
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/confirm"]}},
        )
    assert watch.desk.rows(RETIRED, device) == [("active", None, None, None)]


def test_an_unknown_or_removed_device_is_not_found(watch: Watch) -> None:
    operator = admin(watch)
    removed = watch.world.device().id
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", removed)
    for device in (new_id(), removed):
        response = post(operator, device, checked=False)
        assert (response.status_code, response.json()["error"]) == (404, "not_found")
    for path in ("not-a-uuid", new_id().upper()):
        response = post(operator, path, {"reason": REASON, "confirm": new_id()}, checked=False)
        assert (response.status_code, response.json()["error"]) == (404, "not_found")
    assert watch.desk.rows(RETIRED, removed) == [("removed", None, None, None)]
    assert audit_rows(watch.desk, "device.retire") == []


def test_an_online_device_is_not_retired(watch: Watch) -> None:
    operator = admin(watch)
    device = watch.own.id  # online (Watch.build)
    response = post(operator, device, checked=False)
    online = {"error": "conflict", "detail": {"reason": "device_online"}}
    assert (response.status_code, response.json()) == (409, online)
    assert watch.desk.rows(RETIRED, device) == [("active", None, None, None)]
    # a connection whose heartbeat is older than the online window is offline: the overview's rule
    window = watch.hub.app.state.hub.config.device_online_seconds
    watch.hub.clock.advance(window + 1)
    assert retire(operator, device)["changed"] is True


# ------------------------------------------------------------------------------------------------ the effects


def test_an_org_device_is_retired_with_its_vms_requests_and_key(watch: Watch, published: MemoryPublisher) -> None:
    operator = admin(watch)
    device = own_device(watch)
    running, stopped = watch.vm(watch.own, watch.mine.default_wg), watch.vm(watch.own, None, "stopped")
    gone = watch.vm(watch.own, watch.mine.default_wg, "deleted")
    elsewhere = watch.vm(watch.shared, watch.mine.default_wg)
    pending, delivered = device_request(watch, device, "pending"), device_request(watch, device, "delivered")
    answered = device_request(watch, device, "answered")
    other_request = device_request(watch, watch.shared.id, "pending")
    dfx_key(watch, watch.mine.id, device)
    dfx_key(watch, watch.other.id, watch.shared.id)  # revoked by the same statement, but not this device's
    issuer(watch, watch.shared)  # the elected issuer, whose own stale key is revoked too
    published.clear()
    answer = retire(operator, device)
    at = answer["retired"]["at"]
    assert answer == {
        "device_id": device,
        "changed": True,
        "retired": {"at": at, "by": operator.id, "reason": REASON},
        "kind": "org",
        "owner_org": watch.mine.id,
        "owed": {"platform_decertify": False, "org_removal": [watch.mine.id]},
    }
    assert at == format_time(watch.now())
    assert watch.desk.rows(RETIRED, device) == [("removed", watch.now(), UUID(operator.id), REASON)]
    devices = [device, watch.shared.id]
    states = dict(watch.desk.rows("SELECT id, state FROM hub.vm WHERE device_id = ANY(%s::uuid[])", devices))
    assert states == {running: "deleted", stopped: "deleted", gone: "deleted", elsewhere: "running"}
    assert dict(watch.desk.rows("SELECT id, state_at FROM hub.vm WHERE id = ANY(%s)", [running, stopped])) == {
        running: watch.now(),
        stopped: watch.now(),
    }
    requests = dict(watch.desk.rows("SELECT id::text, state FROM hub.device_request"))
    assert requests == {
        pending: "failed",
        delivered: "failed",
        answered: "answered",
        other_request: "pending",
    }
    # every transition of a request is audited: one `device_request.failed` per failed request, as the job writes it
    # for a device that is no longer eligible, after the retirement's own row
    failed_rows = watch.desk.rows(
        "SELECT action, actor_kind, actor_id, device_id, target_kind, target_id, detail FROM hub.audit"
        " WHERE action LIKE 'device_request.%%' OR action = 'device.retire' ORDER BY seq"
    )
    assert failed_rows == [
        failed_rows[0],
        *(
            (
                "device_request.failed",
                "hub",
                None,
                UUID(device),
                "device_request",
                request,
                {"kind": "credential.check", "error_code": "device_not_assigned"},
            )
            # in the order of `requests.store.fail_device`: created at the test's one clock, then by ID - two IDs of the
            # same millisecond are in no fixed order
            for request in sorted((pending, delivered), key=UUID)
        ),
    ]
    assert failed_rows[0][0] == "device.retire"
    audit_rows(watch.desk, "device_request.failed")  # each detail fits its contract
    assert watch.desk.rows("SELECT revoked_at, envelope FROM hub.dfx_key WHERE device_id = %s", device) == [
        (watch.now(), None)
    ]
    rows = watch.desk.rows(
        "SELECT actor_kind, actor_id, org_id, device_id, target_kind, target_id, result, detail FROM hub.audit"
        " WHERE action = 'device.retire'"
    )
    assert rows == [
        (
            "user",
            UUID(operator.id),
            UUID(watch.mine.id),
            UUID(device),
            "device",
            device,
            "ok",
            {"kind": "org", "state_before": "active", "vms": 2, "requests": 2, "dfx_keys": 1},
        )
    ]
    audit_rows(watch.desk, "device.retire")  # the detail fits its contract
    assert decertified_hints(published, device) == 1
    # every device whose key was revoked, and the issuer, once each (`models.jobs.keys_pass`)
    assert reconciled(published) == sorted([device, watch.shared.id])
    # the org's admins see it in the org's audit
    listed = watch.admin.browser.get(f"/v1/orgs/{watch.mine.id}/audit", params={"action": "device.retire"}).json()
    assert [row["target_id"] for row in listed["rows"]] == [device]


def test_the_issuer_learns_of_a_revoked_key_at_once(watch: Watch, published: MemoryPublisher) -> None:
    """Defect of Review 1: without the hint the issuer deletes the provider key only at its next fetch of the device
    state, and a key of another device revoked by the same statement would be revoked silently."""
    operator = admin(watch)
    device = own_device(watch)
    elected, _seq = watch.fleet.platform_device()
    watch.desk.online(elected)
    issuer(watch, elected)
    left = watch.world.device()  # an org device that is no member any more: its key is revoked by the same statement
    dfx_key(watch, watch.mine.id, device)
    dfx_key(watch, watch.mine.id, left.id)
    published.clear()
    retire(operator, device)
    assert reconciled(published) == [*sorted([device, left.id]), elected.id]
    assert [row[3]["dfx_keys"] for row in audit_rows(watch.desk, "device.retire")] == [1]


def test_without_an_issuer_only_the_revoked_devices_are_hinted(watch: Watch, published: MemoryPublisher) -> None:
    device = own_device(watch)
    dfx_key(watch, watch.mine.id, device)
    published.clear()
    retire(admin(watch), device)
    assert reconciled(published) == [device]


def test_without_a_revoked_key_nobody_is_hinted(watch: Watch, published: MemoryPublisher) -> None:
    """As the job: the issuer is hinted only when a key changed."""
    issuer(watch, watch.shared)
    device = own_device(watch)
    published.clear()
    retire(admin(watch), device)
    assert reconciled(published) == []
    # a repeat hints nothing either, also when a key is revoked meanwhile
    dfx_key(watch, watch.mine.id, device)
    published.clear()
    retire(admin(watch), device)
    assert reconciled(published) == []


def test_a_repeat_answers_the_stored_retirement_and_writes_nothing(watch: Watch, published: MemoryPublisher) -> None:
    first_operator = admin(watch)
    device = own_device(watch)
    first = retire(first_operator, device)
    watch.hub.clock.advance(60)
    published.clear()
    # another operator, another reason, and the device even shows a fresh heartbeat: the stored retirement answers
    watch.desk.online(watch.own)
    again = retire(admin(watch), device, "another reason")
    assert again == {**first, "changed": False}
    assert len(audit_rows(watch.desk, "device.retire")) == 1
    assert decertified_hints(published, device) == 0
    # what is owed is computed at every answer: once an admin removed it from the org nothing is owed any more
    leave(watch, device)
    assert retire(first_operator, device)["owed"] == {"platform_decertify": False, "org_removal": []}


def test_an_org_device_of_an_org_the_operator_is_no_member_of(watch: Watch) -> None:
    """The second case of ADR-1006: the operator reads nothing of the organization and retires its device."""
    operator = admin(watch)
    device, _seq = watch.fleet.platform_device()
    stranger = watch.world.device()
    watch.world.join(watch.other, stranger)
    watch.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", watch.other.id, stranger.id)
    answer = retire(operator, stranger.id)
    assert (answer["owner_org"], answer["owed"]["org_removal"]) == (watch.other.id, [watch.other.id])
    assert watch.desk.rows("SELECT org_id FROM hub.audit WHERE action = 'device.retire'") == [(UUID(watch.other.id),)]
    assert device.id != stranger.id


def test_a_platform_device_owes_its_decertification_and_stays_retired(watch: Watch) -> None:
    operator = admin(watch)
    device = watch.shared.id
    watch.desk.offline(watch.shared)
    answer = retire(operator, device)
    assert (answer["kind"], answer["owner_org"], answer["owed"]) == (
        "platform",
        None,
        {"platform_decertify": True, "org_removal": []},
    )
    assert watch.desk.rows("SELECT org_id, detail FROM hub.audit WHERE action = 'device.retire'") == [
        (None, {"kind": "platform", "state_before": "active", "vms": 0, "requests": 0, "dfx_keys": 0})
    ]
    # the root decertifies it: the projection leaves the retired row as it is, the log no longer certifies it
    watch.fleet.platform.post({"type": "device_decertify", "device": device})
    assert watch.desk.rows(RETIRED, device)[0][0] == "removed"
    assert retire(operator, device)["owed"] == {"platform_decertify": False, "org_removal": []}
    # a rebuild of the projections replays its certification and its decertification: it stays retired
    with watch.hub.pool.connection() as connection, connection.transaction():
        assert projections.rebuild(connection) == len(watch.fleet.platform.entries)
    assert watch.desk.rows(RETIRED, device) == [("removed", watch.now(), UUID(operator.id), REASON)]


def test_a_certification_replayed_for_a_retired_device_leaves_it_retired(watch: Watch) -> None:
    operator = admin(watch)
    device = watch.shared.id
    watch.desk.offline(watch.shared)
    retire(operator, device)
    with watch.hub.pool.connection() as connection, connection.transaction():
        assert projections.rebuild(connection) == len(watch.fleet.platform.entries)
    assert watch.desk.rows(RETIRED, device)[0][0] == "removed"


def test_a_pending_or_decertified_device_is_retired_with_its_state_before(watch: Watch) -> None:
    operator = admin(watch)
    pending, decertified = watch.world.device("platform"), watch.world.device("platform")
    watch.desk.execute("UPDATE hub.device SET state = 'pending_certification' WHERE id = %s", pending.id)
    watch.desk.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", decertified.id)
    for device in (pending, decertified):
        assert retire(operator, device.id)["owed"] == {"platform_decertify": False, "org_removal": []}
    found = [row[3]["state_before"] for row in audit_rows(watch.desk, "device.retire")]
    assert found == ["pending_certification", "decertified"]


def test_a_failing_hint_does_not_undo_the_retirement(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("stream down")

    monkeypatch.setattr(platform_routes, "publish", broken)
    device = own_device(watch)
    with caplog.at_level(logging.ERROR, logger="agent_hub.platform"):
        assert retire(admin(watch), device)["changed"] is True
    assert "the hints could not be published" in caplog.text
    assert watch.desk.rows(RETIRED, device)[0][0] == "removed"


# ------------------------------------------------------------------------------------------------ the lock order


def retire_in_thread(watch: Watch, operator: Actor, device: str) -> tuple[threading.Thread, dict[str, Any]]:
    """`retire` in a transaction of its own on another thread; its answer or its exception in the returned dict."""
    hub = watch.hub.app.state.hub
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            with transaction(hub.pool) as connection:
                outcome["done"] = retire_module.retire(
                    connection,
                    UUID(operator.id),
                    UUID(device),
                    reason=REASON,
                    confirm=device,
                    root=hub.config.platform_root_key,
                    now=watch.now(),
                    online_seconds=hub.config.device_online_seconds,
                )
        except Exception as error:
            outcome["error"] = error

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def wait_until_blocked(watch: Watch) -> None:
    """Until a lock request of another transaction waits (the retirement reached the lock the holder has)."""
    for _attempt in range(200):
        waiting = watch.desk.rows(
            "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
            " WHERE NOT l.granted AND a.datname = current_database()"
        )
        if waiting[0][0] > 0:
            return
        time.sleep(0.02)
    raise AssertionError("the retirement never waited for the held lock")


def test_a_retirement_and_a_presence_change_do_not_deadlock(watch: Watch) -> None:
    """Defect of Review 1: a connect, disconnect or expiry locks the device row and takes the audit lock afterwards
    (`agent_hub.stream.presence`). The retirement waits for the row and holds no audit lock meanwhile, so both end."""
    operator = admin(watch)
    device = own_device(watch)
    with watch.hub.pool.connection() as holder, holder.transaction():
        holder.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", (watch.now(), device))
        thread, outcome = retire_in_thread(watch, operator, device)
        wait_until_blocked(watch)
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["done"].answer["changed"] is True
    assert watch.desk.rows(RETIRED, device)[0][0] == "removed"


def test_a_retirement_and_a_device_request_change_do_not_deadlock(watch: Watch) -> None:
    """A device request's change locks its row and takes the audit lock afterwards (`agent_hub.requests.store`): the
    retirement changes the request rows before it takes the audit lock, so both end."""
    operator = admin(watch)
    device = own_device(watch)
    request = device_request(watch, device, "pending")
    with watch.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.device_request WHERE id = %s FOR UPDATE", (request,))
        thread, outcome = retire_in_thread(watch, operator, device)
        wait_until_blocked(watch)
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["done"].answer["changed"] is True
    assert watch.desk.rows("SELECT state FROM hub.device_request WHERE id = %s", request) == [("failed",)]


# ------------------------------------------------------------------------------------------------ final


def test_the_database_keeps_a_retired_device_retired(watch: Watch) -> None:
    """Migration `20261212091414_device_retirement`: the mark is whole and only on a removed row; once set, neither
    the mark nor the state changes again."""
    desk = watch.desk
    device = own_device(watch)
    at, by = watch.now(), UUID(admin(watch).id)
    mark = "UPDATE hub.device SET state = %s, retired_at = %s, retired_by = %s, retire_reason = %s WHERE id = %s"
    partial: tuple[tuple[Any, ...], ...] = (
        ("removed", at, by, None),
        ("removed", at, None, REASON),
        ("removed", None, by, REASON),
        ("removed", None, None, REASON),
        ("active", at, by, REASON),
        ("removed", at, by, ""),
        ("removed", at, by, "x" * 201),
    )
    for stored in partial:
        with pytest.raises(psycopg.errors.CheckViolation):
            desk.execute(mark, *stored, device)
    retire(admin(watch), device)
    changes = (
        ("UPDATE hub.device SET state = 'active' WHERE id = %s", device),
        ("UPDATE hub.device SET state = 'decertified' WHERE id = %s", device),
        ("UPDATE hub.device SET retire_reason = 'other' WHERE id = %s", device),
        ("UPDATE hub.device SET retired_at = retired_at + interval '1 second' WHERE id = %s", device),
        ("UPDATE hub.device SET retired_by = %s WHERE id = %s", UUID(new_id()), device),
        (
            "UPDATE hub.device SET state = 'active', retired_at = NULL, retired_by = NULL, retire_reason = NULL"
            " WHERE id = %s",
            device,
        ),
    )
    for query, *params in changes:
        with pytest.raises(psycopg.errors.CheckViolation, match="a retired device stays retired"):
            desk.execute(query, *params)
    # every other column of the row may still change (a heartbeat's capacity, a pause)
    desk.execute("UPDATE hub.device SET agent_version = '9.9.9', updated_at = updated_at WHERE id = %s", device)
    assert desk.rows(RETIRED, device)[0][0] == "removed"
    assert desk.rows("SELECT agent_version FROM hub.device WHERE id = %s", device) == [("9.9.9",)]
    # the trigger also holds for a session in replica mode (`ENABLE ALWAYS`)
    assert desk.rows("SELECT tgenabled FROM pg_trigger WHERE tgname = 'device_retired_final'") == [("A",)]


def test_a_retired_device_is_refused(watch: Watch) -> None:
    """C5: `401 key_revoked` for every signed device request from the commit on; a new enrollment under its ID is
    refused as for every known ID (the enrollment's own tests)."""
    device = own_device(watch)
    client = watch.fleet.client(watch.own)
    assert client.get("/v1/device/state").status_code == 200
    retire(admin(watch), device)
    refused = client.get("/v1/device/state")
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")


# ------------------------------------------------------------------------------------------------ lists


def test_a_retired_device_is_in_no_list(watch: Watch) -> None:
    operator = admin(watch)
    device = own_device(watch)
    wg = watch.mine.default_wg
    org_list = f"/v1/orgs/{watch.mine.id}/devices"

    def workgroup() -> set[str]:
        found = watch.admin.browser.get(f"/v1/workgroups/{wg}").json()["devices"]
        return {item["device_id"] for item in found}

    def overview() -> set[str]:
        found = watch.admin.browser.get("/v1/monitoring/overview", params={"org": watch.mine.id}).json()["devices"]
        return {item["device_id"] for item in found}

    assert device in workgroup()
    assert device in overview()
    assert device in {item["device_id"] for item in read(operator)["devices"]}
    retire(operator, device)
    assert device not in workgroup()
    assert overview() == {watch.shared.id}
    fleet_answer = read(operator)
    assert device not in {item["device_id"] for item in fleet_answer["devices"]}
    # the org's own list keeps the row of a member with the mark, so that the clients leave it out
    found = {item["device_id"]: item for item in watch.admin.browser.get(org_list).json()["devices"]}
    assert (found[device]["state"], found[device]["vms"], found[device]["online"]) == ("removed", [], False)
    assert found[device]["retired"] == {"at": format_time(watch.now()), "by": operator.id, "reason": REASON}
    assert found[watch.shared.id]["retired"] is None
    # once an admin removed it from the org it is in no list at all
    leave(watch, device)
    assert device not in {item["device_id"] for item in watch.admin.browser.get(org_list).json()["devices"]}


# ------------------------------------------------------------------------------------------------ the switch


@switched_off
def test_off_the_route_does_not_exist(watch: Watch) -> None:
    """ADR-1006 C1: with the feature off the path is answered like any unknown one, also for an operator; a stored
    retirement keeps its effect (the list filter and the refusal are not switched)."""
    operator = admin(watch)
    device = own_device(watch)
    response = post(operator, device, checked=False)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert watch.desk.rows(RETIRED, device) == [("active", None, None, None)]
    assert watch.hub.anon.get("/v1/config").json()["features"]["device_retirement"] is False
    watch.desk.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = %s WHERE id = %s",
        watch.now(),
        UUID(operator.id),
        REASON,
        device,
    )
    listed = watch.admin.browser.get(f"/v1/orgs/{watch.mine.id}/devices").json()["devices"]
    found = {item["device_id"]: item for item in listed}
    assert found[device]["retired"]["reason"] == REASON
    refused = watch.fleet.client(watch.own).get("/v1/device/state")
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
