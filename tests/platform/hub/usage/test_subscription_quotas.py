"""U-HUB-usage (subscriptions, KOR-69, ADR-090 section 4): `quota` items with `subscription_id` keep the newest reading
of the subscription they name (only from the polling device, never for a gone record), those without it the reading of
the primary one, `GET /v1/me/subscriptions` shows each record's reading and the device state
announces `subscriptions.api`."""

from __future__ import annotations

import secrets
from datetime import timedelta
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.subscriptions import store
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import Meter, window


def _further(meter: Meter, owner: Actor) -> str:
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, %s, false)",
        record,
        owner.id,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
    )
    seen(meter.hub)
    return record


def _reading(meter: Meter, owner: Actor, subscription: str, *windows: object, fetched: str | None = None) -> object:
    body = meter.quota_body(owner.id, *windows, fetched=fetched)  # type: ignore[arg-type]
    return meter.status("quota", {**body, "subscription_id": subscription}, meter.low)


def _listed(owner: Actor) -> dict[str, object]:
    response = owner.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {item["id"]: item["reading"] for item in response.json()["subscriptions"]}


def test_the_device_state_announces_the_subscriptions_api(meter: Meter) -> None:
    # 11: the test hub has the switch multi_agent on (the renewal of the second program's login, the readings of its
    # quota, an organization's records by ID and the `account_ref` of either provider, `api_of`)
    assert meter.state(meter.low)["subscriptions"] == {
        "api": 11,
        "family_elected": True,  # the readings of the second program are taken from whatever device is elected
        "shared": [],
        "duplicates": [],
        "outcomes": True,  # ADR-1892 section 6d: the hub takes failures and the addresses, for both programs
        "addresses": True,  # ADR-1892 section 6e: no subscription without its address
        "usage_unknown": True,  # `usage.subscription_unknown` (ADR-103 section 1)
        "primary_renewal": True,  # the renewal of a person's own first-program login, whatever the switches
        "renewal_claims": True,  # the hub gives the claims of the renewals (`agent_hub.credentials.claims`)
        "read_copies": True,  # the hub takes the record a device measured (`quota.read_copy`)
        "admin_private": True,  # ADR-1907: the switch `admin_private_accesses` is on in the tests' feature file
    }


def test_an_owner_with_only_further_subscriptions_is_polled(meter: Meter) -> None:
    writer = meter.scene.writer
    _further(meter, writer)
    assert meter.poll_owners(meter.low) == [writer.id]


def test_a_reading_of_a_further_subscription_is_kept_per_record(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    first, second = _further(meter, writer), _further(meter, writer)
    early, late = meter.time(-10), meter.time(-5)
    assert _reading(meter, writer, first, window("seven_day", 12.5), fetched=early) == ("ok", None)
    unreadable = {"owner_id": writer.id, "subscription_id": second, "unavailable": True, "fetched_at": late}
    assert meter.status("quota", unreadable, meter.low) == ("ok", None)
    readings = _listed(writer)
    assert readings[first] == {
        "fetched_at": early,
        "device_id": meter.low.id,
        "unreadable": False,
        "windows": [window("seven_day", 12.5)],
    }
    assert readings[second] == {
        "fetched_at": late,
        "device_id": meter.low.id,
        "unreadable": True,
        "windows": [],
    }
    # the owner's own record has the outcome of `Meter.subscribe`, a failure: listed without a reading (section 6d)
    assert {record for record, found in readings.items() if found is not None} == {first, second}
    # an older report than the stored one changes nothing; a newer one replaces it
    assert _reading(meter, writer, first, window("seven_day", 99), fetched=meter.time(-20)) == ("ok", None)
    assert _listed(writer)[first]["windows"] == [window("seven_day", 12.5)]  # type: ignore[index]
    assert _reading(meter, writer, first, window("five_hour", 3), fetched=meter.time(-1)) == ("ok", None)
    assert _listed(writer)[first]["windows"] == [window("five_hour", 3)]  # type: ignore[index]
    # rule E-66: the replaced reading is kept in row_history (by its owner); the list shows the newest
    [(op, key, old, kind, sel)] = history(meter.hub.pool, "subscription_quota")
    assert (op, key, kind, sel) == ("update", {"credential_id": first}, "user", writer.id)
    assert [entry["window"] for entry in old["windows"]] == ["seven_day"]
    # the reading goes with its record
    meter.execute("DELETE FROM hub.credential WHERE id = %s", first)
    assert meter.rows("SELECT count(*) FROM hub.subscription_quota WHERE credential_id = %s", first) == [(0,)]


def test_readings_of_a_gone_record_are_dropped_and_other_devices_refused(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(writer)
    meter.subscribe(reader)
    primary = str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", writer.id)[0][0])
    assert _reading(meter, writer, primary, window("seven_day", 1)) == ("ok", None)  # like every other record
    assert _reading(meter, writer, new_id(), window("seven_day", 1)) == ("ok", None)
    theirs = _further(meter, reader)
    assert _reading(meter, writer, theirs, window("seven_day", 1)) == ("ok", None)  # not the writer's record
    assert meter.rows("SELECT credential_id::text FROM hub.subscription_quota") == [(primary,)]
    further = _further(meter, writer)
    body = {**meter.quota_body(writer.id, window("seven_day", 1)), "subscription_id": further}
    assert meter.status("quota", body, meter.high) == ("rejected", "forbidden")


def test_a_reading_without_an_id_is_the_primary_records(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    primary = str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", writer.id)[0][0])
    meter.execute("DELETE FROM hub.subscription_failure")
    assert _listed(writer) == {}  # listed with its first outcome only (ADR-1892 section 6d)
    windows = (window("seven_day", 40), window("five_hour", 90))
    first, second = meter.time(-3), meter.time(-2)
    assert meter.quota(writer.id, *windows, fetched=first) == ("ok", None)
    assert _listed(writer)[primary] == {
        "fetched_at": first,
        "device_id": meter.low.id,
        "unreadable": False,
        "windows": list(windows),
    }
    gone = {"owner_id": writer.id, "unavailable": True, "fetched_at": second}
    assert meter.status("quota", gone, meter.low) == ("ok", None)
    assert _listed(writer)[primary] == {
        "fetched_at": second,
        "device_id": meter.low.id,
        "unreadable": True,
        "windows": [],
    }


def _aged(meter: Meter) -> None:
    """Every record was stored an hour ago: a row by owner from before its creation is about the record before it."""
    meter.execute("UPDATE hub.credential SET created_at = created_at - interval '1 hour'")


def test_the_primary_reading_names_the_newest_device_only(meter: Meter) -> None:
    """Of the rows a hub from before ADR-1892 section 6g writes by window and owner."""
    writer = meter.scene.writer
    meter.subscribe(writer)
    _aged(meter)
    rows = [
        ("five_hour", 10.0, meter.low.id, -9),
        ("seven_day", 20.0, meter.high.id, -4),
    ]
    for name, used, device, seconds in rows:
        meter.execute(
            'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, fetched_at, device_id)'
            " VALUES (%s, %s, %s, NULL, %s, %s)",
            writer.id,
            name,
            used,
            meter.time(seconds),
            device,
        )
    with meter.hub.pool.connection() as connection:
        found = store.rows_for(connection, UUID(writer.id), meter.hub.clock())
    assert found[0]["reading"]["device_id"] == meter.high.id
    assert [item["window"] for item in found[0]["reading"]["windows"]] == ["seven_day"]


def _states(owner: Actor) -> dict[str, object]:
    response = owner.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {item["id"]: item["state"] for item in response.json()["subscriptions"]}


def test_every_subscription_names_its_state_by_the_rule_of_the_org_summary(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    primary = str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", writer.id)[0][0])
    used_up, free, unread = _further(meter, writer), _further(meter, writer), _further(meter, writer)
    soon, later = meter.hub.clock() + timedelta(hours=1), meter.hub.clock() + timedelta(days=2)
    failed = {"owner_id": writer.id, "subscription_id": used_up, "failure": "unreachable"}
    assert meter.status("quota", {**failed, "fetched_at": meter.time(-30)}, meter.low) == ("ok", None)
    assert _states(writer) == dict.fromkeys((primary, used_up, free, unread))  # a failure is no reading: no state
    # 5 hours used up, the week nearly free: exhausted until the 5 hours reset
    five = window("five_hour", 100, format_time(soon))
    assert _reading(meter, writer, used_up, five, window("seven_day", 13, format_time(later))) == ("ok", None)
    # 5 hours used up but already reset: free again, the week binds
    past = window("five_hour", 100, format_time(meter.hub.clock() - timedelta(minutes=1)))
    assert _reading(meter, writer, free, past, window("seven_day", 40, format_time(later))) == ("ok", None)
    gone = {"owner_id": writer.id, "subscription_id": unread, "unavailable": True, "fetched_at": meter.time(-1)}
    assert meter.status("quota", gone, meter.low) == ("ok", None)
    # the primary one: by the rule of the summary of the org quotas over its shown windows (both at 100 %, the later
    # reset)
    windows = (window("five_hour", 100, format_time(soon)), window("seven_day", 100, format_time(later)))
    assert meter.quota(writer.id, *windows, fetched=meter.time(-2)) == ("ok", None)
    states = _states(writer)
    assert states[used_up] == {"usable": False, "binding": "five_hour", "release": format_time(soon)}
    assert states[free] == {"usable": True, "binding": "seven_day", "release": None}
    assert states[unread] == {"usable": False, "binding": None, "release": None}  # refused (ADR-1892 section 6f)
    assert states[primary] == {"usable": False, "binding": "seven_day", "release": format_time(later)}


def _fable_states(owner: Actor) -> dict[str, object]:
    response = owner.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {item["id"]: item["fable_state"] for item in response.json()["subscriptions"]}


def test_every_subscription_names_its_state_for_using_fable_only(meter: Meter) -> None:
    """ADR-091 section 3a: `fable_state` counts the 5 hours, the week and the week of Fable; `state` stays without
    the week of Fable."""
    writer = meter.scene.writer
    meter.subscribe(writer)
    primary = str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", writer.id)[0][0])
    fable_up, free = _further(meter, writer), _further(meter, writer)
    soon, later = meter.hub.clock() + timedelta(hours=1), meter.hub.clock() + timedelta(days=2)
    failed = {"owner_id": writer.id, "subscription_id": fable_up, "failure": "unreachable"}
    assert meter.status("quota", {**failed, "fetched_at": meter.time(-30)}, meter.low) == ("ok", None)
    assert _fable_states(writer) == dict.fromkeys((primary, fable_up, free))  # a failure is no reading: no state
    fable = window("weekly:Fable", 100, format_time(later))
    five = window("five_hour", 20, format_time(soon))
    assert _reading(meter, writer, fable_up, five, window("seven_day", 40, format_time(later)), fable) == ("ok", None)
    assert _reading(meter, writer, free, five, window("weekly:Fable", 30, format_time(later))) == ("ok", None)
    windows = (window("five_hour", 90, format_time(soon)), window("weekly:Fable", 60, format_time(later)))
    assert meter.quota(writer.id, *windows, fetched=meter.time(-2)) == ("ok", None)
    states, fables = _states(writer), _fable_states(writer)
    assert states[fable_up] == {"usable": True, "binding": "seven_day", "release": None}
    assert fables[fable_up] == {"usable": False, "binding": "weekly:Fable", "release": format_time(later)}
    assert fables[free] == {"usable": True, "binding": "weekly:Fable", "release": None}
    assert fables[primary] == {"usable": True, "binding": "five_hour", "release": None}


def test_the_primary_state_comes_from_the_windows_its_reading_shows(meter: Meter) -> None:
    """With two measuring devices the primary record's state, binding window and release follow the newest device's
    windows - the ones its reading shows - never a stale row of the older device."""
    writer = meter.scene.writer
    meter.subscribe(writer)
    _aged(meter)
    primary = str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", writer.id)[0][0])
    soon, later = meter.hub.clock() + timedelta(hours=1), meter.hub.clock() + timedelta(days=2)

    def snapshot(*rows: tuple[str, float, object, str, int]) -> None:
        meter.execute("DELETE FROM hub.quota_snapshot WHERE owner_id = %s", writer.id)
        for name, used, resets, device, seconds in rows:
            meter.execute(
                'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, fetched_at, device_id)'
                " VALUES (%s, %s, %s, %s, %s, %s)",
                writer.id,
                name,
                used,
                resets,
                meter.time(seconds),
                device,
            )

    # the older device's week at 90 % does not bind: the newest device's 5 hours at 50 % do
    snapshot(("seven_day", 90.0, later, meter.low.id, -9), ("five_hour", 50.0, soon, meter.high.id, -4))
    response = writer.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    entry = next(item for item in response.json()["subscriptions"] if item["id"] == primary)
    assert [item["window"] for item in entry["reading"]["windows"]] == ["five_hour"]
    assert entry["state"] == {"usable": True, "binding": "five_hour", "release": None}
    # the older device's used-up 5 hours do not make it "not usable": the shown week reads 10 %
    snapshot(("five_hour", 100.0, soon, meter.low.id, -9), ("seven_day", 10.0, later, meter.high.id, -4))
    assert _states(writer)[primary] == {"usable": True, "binding": "seven_day", "release": None}
    # the latest limit still counts, as in the summary of the org quotas
    meter.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, %s, true, %s, %s)",
        writer.id,
        meter.hub.clock(),
        soon,
        meter.high.id,
        meter.time(-1),
    )
    assert _states(writer)[primary] == {"usable": False, "binding": "seven_day", "release": format_time(soon)}
