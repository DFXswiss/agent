"""U-HUB-usage (quotas): `quota_poll_owners` of `GET /v1/device/state` (one online eligible device per subscription
owner, the smallest ID), the move of the duty when that device goes offline, `quota` items only from the polling device
(else `rejected` and audited) and `GET /v1/me/quotas` (own rows only, read log) - 03-api.md sections 4.1, 6.1;
05-runner.md section 10.6; KONZEPT section 6."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import cast
from uuid import UUID

from agent_hub.credentials.eligibility import eligible_device_ids
from agent_hub.device.access import DeviceView
from agent_hub.device.state import StateRequest
from agent_hub.stream.presence import online_devices
from agent_hub.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_hub.subscriptions import device_state as subscriptions_state
from agent_hub.subscriptions.reported import by_owner
from agent_hub.usage import binding, polling
from agent_hub.usage import device_state as usage_state
from tests.platform.hub.conftest import SWITCHED_OFF, contracts_registry
from tests.platform.hub.events.support import Json
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.walking import refused, walk
from tests.platform.kind_cases import KINDS, each_kind


def _expected_owners(meter: Meter, device: str, owners: list[str]) -> list[str]:
    """The rule written out with the eligibility and presence functions of the other areas."""
    now, found = meter.hub.clock(), []
    with meter.hub.pool.connection() as connection:
        for owner in owners:
            online = online_devices(connection, eligible_device_ids(connection, owner), now, 30)
            if online and min(str(item) for item in online) == device:
                found.append(owner)
    return sorted(found)


@each_kind()
def test_the_smallest_online_eligible_device_polls(meter: Meter, subscription_kind: str) -> None:
    meter.kind = subscription_kind
    scene = meter.scene
    # no stored subscription: nobody polls
    assert meter.poll_owners(meter.low) == []
    for owner in (scene.writer, scene.reader, scene.stranger):
        meter.subscribe(owner)
    # writer (write access) and reader (read access) are served by both devices; the stranger by none of them
    assert meter.poll_owners(meter.low) == sorted([scene.writer.id, scene.reader.id])
    assert meter.poll_owners(meter.high) == []
    subscribed = [scene.writer.id, scene.reader.id, scene.stranger.id]
    for device in (meter.low, meter.high):
        assert meter.poll_owners(device) == _expected_owners(meter, device.id, subscribed)
    # the admin may use both devices as well, but has no subscription
    assert _expected_owners(meter, meter.low.id, [scene.admin.id]) == [scene.admin.id]
    # an API-key credential is no subscription
    meter.execute(
        "UPDATE hub.credential SET kind = 'anthropic_api_key', address = NULL, address_epoch = NULL"
        " WHERE owner_id = %s",
        scene.reader.id,
    )
    assert meter.poll_owners(meter.low) == [scene.writer.id]


@each_kind()
def test_the_duty_moves_when_the_polling_device_goes_offline(meter: Meter, subscription_kind: str) -> None:
    meter.kind = subscription_kind
    writer = meter.scene.writer
    meter.subscribe(writer)
    assert (meter.poll_owners(meter.low), meter.poll_owners(meter.high)) == ([writer.id], [])
    assert meter.quota(writer.id, window("five_hour", 10), device=meter.low) == ("ok", None)
    # the heartbeat of the low device is older than the online window (30 s): the high device takes over
    meter.desk.online(meter.low, seen=meter.hub.clock() - timedelta(seconds=30))
    assert (meter.poll_owners(meter.low), meter.poll_owners(meter.high)) == ([], [writer.id])
    assert meter.quota(writer.id, window("five_hour", 20), device=meter.low) == ("rejected", "forbidden")
    assert meter.quota(writer.id, window("five_hour", 30), device=meter.high) == ("ok", None)
    # the low device disconnects completely; then it comes back and polls again
    meter.desk.offline(meter.low)
    assert meter.poll_owners(meter.high) == [writer.id]
    meter.desk.online(meter.low)
    assert (meter.poll_owners(meter.low), meter.poll_owners(meter.high)) == ([writer.id], [])
    assert meter.quota(writer.id, window("five_hour", 40), device=meter.high) == ("rejected", "forbidden")
    # both offline: nobody polls
    meter.desk.offline(meter.low)
    meter.desk.offline(meter.high)
    assert (meter.poll_owners(meter.low), meter.poll_owners(meter.high)) == ([], [])
    assert meter.rows(
        'SELECT used_percent, device_id::text FROM hub.quota_snapshot WHERE "window" = %s', "five_hour"
    ) == [(30.0, meter.high.id)]


@each_kind()
def test_unassigned_or_disabled_devices_do_not_poll(meter: Meter, subscription_kind: str) -> None:
    meter.kind = subscription_kind
    writer = meter.scene.writer
    meter.subscribe(writer)
    meter.execute("UPDATE hub.principal SET disabled_at = %s WHERE id = %s", meter.hub.clock(), meter.low.id)
    with meter.hub.pool.connection() as connection:
        now = meter.hub.clock()
        assert polling.poll_owners(connection, meter.high.id, now, 30) == [UUID(writer.id)]
        assert polling.polls_for(connection, meter.high.id, writer.id, now, 30)
        assert not polling.polls_for(connection, meter.low.id, writer.id, now, 30)
        assert not polling.polls_for(connection, meter.high.id, new_id(), now, 30)
    meter.execute("UPDATE hub.principal SET disabled_at = NULL WHERE id = %s", meter.low.id)
    meter.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE device_id = %s", meter.low.id)
    with meter.hub.pool.connection() as connection:
        assert polling.poll_owners(connection, meter.high.id, meter.hub.clock(), 30) == [UUID(writer.id)]


@each_kind()
def test_an_owner_of_one_subscription_has_one_measuring_device(meter: Meter, subscription_kind: str) -> None:
    """The owner decision of 2026-12-14: an owner whose only subscription login is of any registered kind gets one
    measuring device - the one renewing party of that login (`agent_hub.credentials.renewal`); an owner without one
    gets none."""
    meter.kind = subscription_kind
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(writer)
    assert sorted(polling.SUBSCRIPTION_KINDS) == sorted(KINDS)
    with meter.hub.pool.connection() as connection:
        now = meter.hub.clock()
        found = {
            device.id: polling.polls_for(connection, device.id, writer.id, now, 30)
            for device in (meter.low, meter.high)
        }
        assert sorted(found.values()) == [False, True]
        assert not any(
            polling.polls_for(connection, device.id, reader.id, now, 30) for device in (meter.low, meter.high)
        )


# The two tests of the switch `multi_agent` are about the kinds it turns on, so they name one of each side.


def _second_program_owner(meter: Meter) -> tuple[str, str]:
    """The writer holds only the second program's subscription login (stored directly: while `multi_agent` is off the
    hub takes no such record), the reader the first program's: their IDs."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'openai_subscription', 1, 1, 'h', %s, %s, %s, %s, true)",
        new_id(),
        writer.id,
        b"ct",
        bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
    )
    meter.subscribe(reader)
    return writer.id, reader.id


def test_with_multi_agent_on_the_second_programs_owner_is_measured_and_renewal_announced(meter: Meter) -> None:
    """The switch `multi_agent` on (the test hub's own state): the owner of the second program's login alone is one
    the device measures, its `quota` item is taken, and the hub announces `subscriptions.api` 11 (7: the renewal
    without a request; 8: the readings of that login's quota; 9: an organization's records by ID; 10: a reading of each
    record; 11: the account behind a reading)."""
    writer, reader = _second_program_owner(meter)
    state = meter.state(meter.low)
    assert state["quota_poll_owners"] == sorted([writer, reader])
    assert state["subscriptions"]["api"] == 11
    assert meter.quota(writer, window("five_hour", 10), device=meter.low) == ("ok", None)


def test_with_multi_agent_off_the_second_programs_owner_is_not_measured(meter: Meter) -> None:
    """Condition 3 of the owner decision of 2026-12-14: while `multi_agent` is off the second program's login makes
    nobody an owner (`polling.subscription_kinds`) - the device state elects no device for it, its `quota` item is
    refused - and the hub announces `subscriptions.api` 6, so no runner renews such a login towards it; the first
    program's owner is measured as before. The sections run with the hub's configuration switched off."""
    writer, reader = _second_program_owner(meter)
    off = replace(meter.hub.config, features=SWITCHED_OFF, platform_budget_usd_per_org_day=None)
    view = cast(DeviceView, SimpleNamespace(assigned=list))  # the sections read only the assigned workgroups
    try:
        with meter.hub.pool.connection() as connection:
            request = StateRequest(
                connection=connection, device_id=UUID(meter.low.id), view=view, now=meter.hub.clock(), config=off
            )
            assert usage_state.provide(request)["quota_poll_owners"] == [reader]
            assert subscriptions_state.provide(request)["subscriptions"]["api"] == 6
        # the outbox reads the switches the hub bound (`usage.binding`): switched off, as the section above bound them
        assert meter.quota(writer, window("five_hour", 10), device=meter.low) == ("rejected", "forbidden")
        assert meter.quota(reader, window("five_hour", 10), device=meter.low) == ("ok", None)
    finally:
        binding.bind(meter.hub.config)
    assert polling.subscription_kinds(SWITCHED_OFF) == ("claude_subscription",)


@each_kind()
def test_quota_snapshots_keep_the_newest_fetch(meter: Meter, subscription_kind: str) -> None:
    meter.kind = subscription_kind
    writer = meter.scene.writer.id
    meter.subscribe(meter.scene.writer)
    resets = meter.time(3600)
    first = (window("five_hour", 12.5, resets), window("weekly:opus", 85))
    assert meter.quota(writer, *first, fetched=meter.time(-2)) == ("ok", None)
    assert meter.rows(
        'SELECT "window", used_percent, resets_at IS NULL, severity, device_id::text FROM hub.quota_snapshot'
        ' WHERE owner_id = %s ORDER BY "window"',
        writer,
    ) == [("five_hour", 12.5, False, None, meter.low.id), ("weekly:opus", 85.0, True, "warning", meter.low.id)]
    # a newer fetch replaces the windows, an older one (a late retry, the previous polling device) none, and it brings
    # back none that a newer complete one left out
    newer = (window("five_hour", 40, resets), window("weekly:opus", 85))
    assert meter.quota(writer, *newer, fetched=meter.time()) == ("ok", None)
    older = (window("five_hour", 1, resets), window("seven_day", 3))
    assert meter.quota(writer, *older, fetched=meter.time(-60)) == ("ok", None)
    assert meter.rows(
        'SELECT "window", used_percent FROM hub.quota_snapshot WHERE owner_id = %s ORDER BY "window"', writer
    ) == [("five_hour", 40.0), ("weekly:opus", 85.0)]
    # rule E-66: the replaced reading is kept in row_history (the older fetch replaced nothing)
    assert meter.rows(
        "SELECT op, row_key ->> 'window', old_values, sel_kind, sel_id::text FROM hub.row_history"
        " WHERE table_name = 'quota_snapshot'"
    ) == [("update", "five_hour", {"used_percent": 12.5}, "user", writer)]


@each_kind()
def test_a_quota_of_the_wrong_device_or_owner_is_rejected_and_audited(meter: Meter, subscription_kind: str) -> None:
    meter.kind = subscription_kind
    scene = meter.scene
    for owner in (scene.writer, scene.stranger):
        meter.subscribe(owner)
    assert meter.quota(scene.writer.id, window("five_hour", 1), device=meter.high) == ("rejected", "forbidden")
    assert meter.quota(scene.stranger.id, window("five_hour", 1)) == ("rejected", "forbidden")
    assert meter.quota(meter.low.id, window("five_hour", 1)) == ("rejected", "forbidden")
    assert meter.quota(scene.reader.id, window("five_hour", 1)) == ("rejected", "forbidden")  # no subscription
    assert meter.rows("SELECT count(*) FROM hub.quota_snapshot") == [(0,)]
    rejected = audit_rows(meter.desk, "outbox.rejected")
    assert [(row[0], row[1], row[3]["item_kind"], row[3]["code"]) for row in rejected] == [
        ("device", UUID(meter.high.id), "quota", "forbidden"),
        ("device", UUID(meter.low.id), "quota", "forbidden"),
        ("device", UUID(meter.low.id), "quota", "forbidden"),
        ("device", UUID(meter.low.id), "quota", "forbidden"),
    ]
    # a window listed twice breaks the contract
    twice = meter.quota_body(scene.writer.id, window("five_hour", 1), window("five_hour", 2))
    response = meter.push("quota", twice, meter.low, extensions={"contract": False})
    assert response.json()["results"][0]["status"] == "rejected"
    assert response.json()["results"][0]["error"] == "request_invalid"


@each_kind()
def test_me_quotas_shows_only_own_rows_newest_first(meter: Meter, subscription_kind: str) -> None:
    meter.kind = subscription_kind
    scene = meter.scene
    for owner in (scene.writer, scene.reader):
        meter.subscribe(owner)
    assert meter.quota(scene.writer.id, window("seven_day", 50), window("weekly:opus", 90)) == ("ok", None)
    meter.execute(  # a window only an earlier reading named, which no complete one left out since
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, fetched_at, device_id)'
        " VALUES (%s, 'five_hour', 5, %s, %s, %s)",
        scene.writer.id,
        meter.time(600),
        meter.time(-5),
        meter.low.id,
    )
    assert meter.quota(scene.reader.id, window("five_hour", 77)) == ("ok", None)
    response = scene.writer.browser.get("/v1/me/quotas")
    assert response.status_code == 200, response.text
    body = response.json()
    contracts_registry().validate("api/me-quotas.response.json", body)
    assert [(row["window"], row["used_percent"], row["device_id"]) for row in body["quotas"]] == [
        ("seven_day", 50, meter.low.id),
        ("weekly:opus", 90, meter.low.id),
        ("five_hour", 5, meter.low.id),
    ]
    assert body["quotas"][2]["resets_at"] is not None
    assert body["quotas"][0]["resets_at"] is None
    assert body["quotas"][1]["severity"] == "warning"
    assert scene.admin.browser.get("/v1/me/quotas").json() == {
        "quotas": [],
        "unreadable": None,
        "providers": [
            {"provider": entry.family, "windows": [], "unreadable": None, "limited": None} for entry in SUBSCRIPTIONS
        ],
    }
    meter.hub.flush_read_log()
    reads = meter.rows("SELECT actor_id::text, result FROM hub.audit WHERE action = 'read.me.quotas' ORDER BY seq")
    assert reads == [(scene.writer.id, "ok"), (scene.admin.id, "ok")]


def test_me_quotas_needs_a_signed_in_user(meter: Meter) -> None:
    assert meter.hub.anon.get("/v1/me/quotas").status_code == 401
    response = meter.ops.fleet.client(meter.low).get("/v1/me/quotas")
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    assert (
        meter.scene.writer.browser.get(
            "/v1/me/quotas", params={"owner": meter.scene.reader.id}, extensions={"contract": False}
        ).status_code
        == 400
    )


def test_an_unavailable_quota_drops_the_older_windows_of_the_owner(meter: Meter) -> None:
    """KOR-05 (B-18): the usage endpoint refused the owner's token; the web then shows "not available", not an old
    snapshot. Windows fetched later than the report stay (and a later fetch brings them back)."""
    writer = meter.scene.writer.id
    meter.subscribe(meter.scene.writer)
    assert meter.quota(writer, window("five_hour", 12), window("seven_day", 3), fetched=meter.time(-120)) == (
        "ok",
        None,
    )
    assert meter.quota(writer, window("weekly:opus", 5), fetched=meter.time(-10)) == ("ok", None)
    unavailable = {"owner_id": writer, "unavailable": True, "fetched_at": meter.time(-60)}
    assert meter.status("quota", unavailable, meter.low) == ("ok", None)
    assert meter.rows('SELECT "window" FROM hub.quota_snapshot WHERE owner_id = %s', writer) == [("weekly:opus",)]
    # KOR-40: a window read after the refusal means the subscription was readable then: no marker
    assert meter.rows("SELECT count(*) FROM hub.quota_unreadable WHERE owner_id = %s", writer) == [(0,)]
    # only the polling device may report it
    assert meter.status("quota", {**unavailable, "fetched_at": meter.time()}, meter.high) == ("rejected", "forbidden")
    assert meter.rows("SELECT count(*) FROM hub.quota_snapshot WHERE owner_id = %s", writer) == [(1,)]
    assert meter.status("quota", {**unavailable, "fetched_at": meter.time()}, meter.low) == ("ok", None)
    assert meter.rows("SELECT count(*) FROM hub.quota_snapshot WHERE owner_id = %s", writer) == [(0,)]
    # rule E-66: every dropped window is kept in row_history, the readers no longer see it
    dropped = meter.rows(
        "SELECT row_key ->> 'window' FROM hub.row_history WHERE table_name = 'quota_snapshot' AND op = 'delete'"
        " ORDER BY 1"
    )
    assert dropped == [("five_hour",), ("seven_day",), ("weekly:opus",)]
    # the newest report is a refusal: the web says "not readable"
    assert len(meter.rows("SELECT since FROM hub.quota_unreadable WHERE owner_id = %s", writer)) == 1
    answer = meter.scene.writer.browser.get("/v1/me/quotas").json()
    contracts_registry().validate("api/me-quotas.response.json", answer)
    assert answer["unreadable"] is not None
    assert meter.quota(writer, window("five_hour", 20), fetched=meter.time(1)) == ("ok", None)
    assert meter.rows('SELECT "window", used_percent FROM hub.quota_snapshot WHERE owner_id = %s', writer) == [
        ("five_hour", 20.0)
    ]
    assert meter.rows("SELECT count(*) FROM hub.quota_unreadable WHERE owner_id = %s", writer) == [(0,)]
    # rule E-66: the cleared marker is kept in row_history (by its owner); the web reads "readable" again
    [(op, key, _old, kind, sel)] = history(meter.hub.pool, "quota_unreadable")
    assert (op, key, kind, sel) == ("delete", {"owner_id": writer}, "user", writer)
    assert meter.scene.writer.browser.get("/v1/me/quotas").json()["unreadable"] is None
    # a late report of a refusal older than that read leaves no marker
    late = {"owner_id": writer, "unavailable": True, "fetched_at": meter.time(0)}
    assert meter.status("quota", late, meter.low) == ("ok", None)
    assert meter.rows("SELECT count(*) FROM hub.quota_unreadable WHERE owner_id = %s", writer) == [(0,)]
    # windows and the marker together break the contract (and the hub's own body check)
    both = {**meter.quota_body(writer, window("five_hour", 1)), "unavailable": True}
    response = meter.push("quota", both, meter.low, extensions={"contract": False})
    assert response.json()["results"][0]["error"] == "request_invalid"
    # every other body the contract refuses is refused by the hub as well
    refused = [
        meter.quota_body(writer),
        {"owner_id": writer, "unavailable": True, "windows": [], "fetched_at": meter.time(2)},
        {**meter.quota_body(writer, window("five_hour", 1)), "unavailable": None},
        {"owner_id": writer, "unavailable": None, "fetched_at": meter.time(2)},
        {"owner_id": writer, "fetched_at": meter.time(2)},
    ]
    for body in refused:
        response = meter.push("quota", body, meter.low, extensions={"contract": False})
        assert response.json()["results"][0]["error"] == "request_invalid", body
    assert meter.rows("SELECT count(*) FROM hub.quota_snapshot WHERE owner_id = %s", writer) == [(1,)]


def test_the_own_quotas_are_read_by_pages(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    windows = [window("five_hour", 5), window("seven_day", 50), window("weekly:opus", 90)]
    assert meter.quota(writer.id, *windows) == ("ok", None)
    whole = writer.browser.get("/v1/me/quotas").json()
    assert (len(whole["quotas"]), sorted(whole)) == (3, ["providers", "quotas", "unreadable"])
    for limit in (1, 2, 3):
        assert walk(writer.browser, "/v1/me/quotas", "quotas", limit=limit) == (whole["quotas"], {3})
    assert walk(meter.scene.admin.browser, "/v1/me/quotas", "quotas", limit=1) == ([], {0})
    assert refused(writer.browser, "/v1/me/quotas", before="x") == ["/before"]


@each_kind()
def test_the_quotas_of_every_provider_have_the_same_fields(meter: Meter, subscription_kind: str) -> None:
    """`providers` of `GET /v1/me/quotas`: the reading of the kind the user has is at its provider, with every field,
    and every other provider has none. A refused reading keeps the last windows out or in as the hub stores them, and
    names since when; the fields of older clients name the one kind they know."""
    writer, entry = meter.scene.writer, BY_KIND[subscription_kind]
    older = by_owner(subscription_kind, True)
    family = None if older else entry.family
    meter.kind = subscription_kind
    meter.subscribe(writer)
    fetched = meter.time(-5)
    resets = meter.time(600)
    windows = [window("five_hour", 5, resets), window("seven_day", 50)]
    assert meter.quota(writer.id, *windows, fetched=fetched, family=family) == ("ok", None)
    body = writer.browser.get("/v1/me/quotas").json()
    contracts_registry().validate("api/me-quotas.response.json", body)
    found = {row.pop("provider"): row for row in body["providers"]}
    assert list(found) == [item.family for item in SUBSCRIPTIONS]
    nothing: Json = {"windows": [], "unreadable": None, "limited": None}
    at = {"fetched_at": fetched, "device_id": meter.low.id}
    mine = found.pop(entry.family)
    assert mine == {**nothing, "windows": [{**item, **at} for item in windows]}
    assert all(row == nothing for row in found.values())
    assert body["quotas"] == (mine["windows"] if older else [])
    refused_body = {"owner_id": writer.id, "unavailable": True, "fetched_at": meter.time()}
    if family is not None:
        refused_body["family"] = family
    assert meter.status("quota", refused_body, meter.low) == ("ok", None)
    [row] = [
        item for item in writer.browser.get("/v1/me/quotas").json()["providers"] if item["provider"] == entry.family
    ]
    assert row["unreadable"] is not None
