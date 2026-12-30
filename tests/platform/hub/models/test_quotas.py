"""U-HUB-models (quotas): the latest observed limit of an own subscription (`quota.limited`), the dropped snapshot of
an earlier runner's token files (`operator_quota`) and `GET /v1/orgs/{org}/quotas` (ADR-081 section 6, KOR-50; ADR-538
as amended on 2026-12-27)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time, parse_time
from agent_hub.models import limits, quotas
from agent_hub.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_hub.subscriptions.reported import by_owner
from tests.platform.hub.events.support import Json
from tests.platform.hub.kept import history
from tests.platform.hub.models.support import Keys
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import window
from tests.platform.hub.walking import refused, walk
from tests.platform.kind_cases import each_kind

NOTHING: Json = {"windows": [], "unreadable": None, "limited": None}


def test_the_binding_window_and_the_state_of_one_subscription() -> None:
    now = parse_time("2026-11-26T12:00:00.000Z")
    soon, later = format_time(now + timedelta(hours=1)), format_time(now + timedelta(days=2))
    passed = format_time(now - timedelta(minutes=1))

    def bound(*windows: Json) -> Json | None:
        return quotas.binding_window(list(windows), now)

    def name(*windows: Json) -> object:
        found = bound(*windows)
        return None if found is None else found["window"]

    def state(*windows: Json, **limit: Any) -> Any:
        return quotas.subscription_state(list(windows), now, **limit)

    # the highest use binds, a week per model never
    assert name(window("five_hour", 100, soon), window("seven_day", 13, later)) == "five_hour"
    assert name(window("five_hour", 4, soon), window("seven_day", 80), window("weekly:opus", 99)) == "seven_day"
    # the week on a tie
    assert name(window("five_hour", 50, soon), window("seven_day", 50, later)) == "seven_day"
    assert name(window("seven_day", 50, later), window("five_hour", 50, soon)) == "seven_day"
    # a window whose reset has passed counts 0
    assert bound(window("five_hour", 100, passed), window("seven_day", 40, later)) == window("seven_day", 40, later)
    assert bound(window("five_hour", 100, passed)) == {**window("five_hour", 100, passed), "used_percent": 0}
    assert name(window("weekly:opus", 100, soon)) is None
    assert name() is None
    # usable, or exhausted until the last full window resets; a passed reset does not exhaust, an unknown one exhausts
    # for an unknown time (`now`, 2026-12-15: one state for the decision, "My subscriptions" and an outage)
    assert state(window("five_hour", 100, soon), window("seven_day", 13, later)) == parse_time(soon)
    assert state(window("five_hour", 100, soon), window("seven_day", 100, later)) == parse_time(later)
    assert state(window("five_hour", 100, passed), window("seven_day", 50, None)) is None
    assert state(window("five_hour", 100, passed), window("seven_day", 100, None)) == now
    assert state(window("weekly:opus", 100, soon)) is None
    assert state(limited=True) == now
    assert state(limited=True, until=parse_time(soon)) == parse_time(soon)
    assert state(limited=True, until=now - timedelta(seconds=1)) is None
    assert quotas.subscription_usage([window("five_hour", 100, soon), window("seven_day", 13, later)], now) == {
        "usable": False,
        "binding": "five_hour",
        "release": soon,
    }
    assert quotas.subscription_usage([], now) == {"usable": True, "binding": None, "release": None}


def test_the_state_for_using_fable_only() -> None:
    """ADR-091 section 3a: for Fable the 5 hours, the week and the week of Fable count; without the switch the week
    of Fable never binds and never exhausts."""
    now = parse_time("2026-11-26T12:00:00.000Z")
    soon, later = format_time(now + timedelta(hours=1)), format_time(now + timedelta(days=2))
    passed = format_time(now - timedelta(minutes=1))
    assert all(quotas.is_fable(name) for name in ("weekly:Fable", "weekly:claude-fable-5-2"))
    assert not any(quotas.is_fable(name) for name in ("weekly:opus", "seven_day", "Fable"))

    def name(*windows: Json, fable: bool) -> object:
        found = quotas.binding_window(list(windows), now, fable=fable)
        return None if found is None else found["window"]

    fable_full = [window("five_hour", 20, soon), window("seven_day", 40, later), window("weekly:Fable", 100, later)]
    # the week of Fable used up: without Fable the week binds and it is usable, for Fable it is exhausted
    assert name(*fable_full, fable=False) == "seven_day"
    assert name(*fable_full, fable=True) == "weekly:Fable"
    assert quotas.subscription_usage(fable_full, now) == {"usable": True, "binding": "seven_day", "release": None}
    assert quotas.subscription_usage(fable_full, now, fable=True) == {
        "usable": False,
        "binding": "weekly:Fable",
        "release": later,
    }
    # Fable use counts in the 5 hours and the week too: the 5 hours used up exhaust both
    five_full = [window("five_hour", 100, soon), window("seven_day", 30, later), window("weekly:Fable", 50, later)]
    assert quotas.subscription_usage(five_full, now, fable=True) == {
        "usable": False,
        "binding": "five_hour",
        "release": soon,
    }
    # the week of Fable on a tie, then the week; a week of another model never binds; a passed reset counts 0
    assert name(window("seven_day", 60, later), window("weekly:Fable", 60, later), fable=True) == "weekly:Fable"
    assert name(window("five_hour", 60, soon), window("seven_day", 60, later), fable=True) == "seven_day"
    assert name(window("weekly:opus", 99, later), window("weekly:Fable", 10, later), fable=True) == "weekly:Fable"
    assert name(window("weekly:Fable", 100, passed), window("seven_day", 5, later), fable=True) == "seven_day"
    assert quotas.subscription_state([window("weekly:Fable", 100, passed)], now, fable=True) is None
    # a used-up week without a known reset blocks (release unknown), for Fable and without the switch alike
    open_week = [window("five_hour", 10, soon), window("seven_day", 100, None), window("weekly:Fable", 20, later)]
    unknown = {"usable": False, "binding": "seven_day", "release": None}
    assert quotas.subscription_usage(open_week, now, fable=True) == unknown
    assert quotas.subscription_usage(open_week, now) == unknown
    # also beside another used-up window with a known reset: the 5 hours' reset is no release, it stays unknown
    both = [window("five_hour", 100, soon), window("seven_day", 100, None), window("weekly:Fable", 20, later)]
    for fable in (True, False):
        assert quotas.subscription_usage(both, now, fable=fable)["release"] is None
        assert quotas.subscription_usage(both, now, fable=fable)["usable"] is False
    # without a week of Fable the 5 hours and the week count
    plain = [window("five_hour", 10, soon), window("seven_day", 20, later)]
    assert quotas.subscription_usage(plain, now, fable=True) == {
        "usable": True,
        "binding": "seven_day",
        "release": None,
    }


def test_whether_a_subscription_is_used_up_as_a_whole() -> None:
    """`whole_used_up`: used up until the reset of a used-up window of the whole subscription, with an unknown release
    while a used-up window has no known reset; a week per model and a passed reset change nothing."""
    now = parse_time("2026-12-14T20:34:00.000Z")
    reset, passed = format_time(now + timedelta(minutes=66)), format_time(now - timedelta(minutes=1))

    def used(*windows: Json) -> tuple[bool, str | None]:
        found, release = quotas.whole_used_up(list(windows), now)
        return found, None if release is None else format_time(release)

    assert used(window("five_hour", 100.0, reset), window("seven_day", 40, None)) == (True, reset)
    assert used(window("seven_day", 100, None)) == (True, None)
    assert used(window("five_hour", 100, reset), window("seven_day", 100, None)) == (True, None)
    assert used(window("five_hour", 99.9, reset)) == (False, None)
    assert used(window("five_hour", 100, passed)) == (False, None)
    assert used(window("weekly:opus", 100, None), window("weekly:Fable", 100, reset)) == (False, None)
    assert used() == (False, None)


def _quotas(keys: Keys, actor: Any = None) -> Json:
    response = (actor or keys.bill.scene.writer).browser.get(f"/v1/orgs/{keys.org}/quotas")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _subscription(name: str, state: str, **fields: Any) -> Json:
    """A token file as a runner of an earlier version names it in its `operator_quota` item."""
    found: Json = {
        "name": name,
        "state": state,
        "readable": True,
        "windows": [],
        "limited_at": None,
        "until": None,
        "fetched_at": None,
    }
    found.update(fields)
    return found


def _grant_operator_subscriptions(keys: Keys, *operators: str) -> PlatformLog:
    """The platform log grants the organization the operator's pool, and `operators` hold the platform role `operator`
    (what they release for the pool serves the organization, ADR-788)."""
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=keys.org, granted=True)
    for operator in operators:
        log.add("role_grant", subject=operator, role="operator")
    insert_platform_entries(keys.hub.pool, log.entries, keys.hub.clock())
    return log


STORED = (
    "operator_quota",
    "operator_sample",
    "operator_course",
    "operator_newest",
    "operator_step",
    "operator_step_gap",
    "access_limit",
    "access_pending",
)
"""The tables an `operator_quota` item wrote before the token files were no subscription any more."""


def test_a_snapshot_of_an_earlier_runner_is_accepted_and_dropped(keys: Keys) -> None:
    """A runner of an earlier version still reports the token files of its device: the item is answered as done, so the
    outbox of that runner goes on, and nothing of it is stored, read or decided. Only a platform device may send it."""
    device = keys.bill.platform(keys.issuer)
    _grant_operator_subscriptions(keys)
    full = [window("five_hour", 100, format_time(keys.hub.clock() + timedelta(hours=1)))]
    files = [
        _subscription("max-01", "usable", windows=full, fetched_at=keys.bill.meter.time(-1)),
        _subscription("max-02", "ignored", readable=False),
    ]
    body = {"at": keys.bill.meter.time(-1), "subscriptions": files}
    assert keys.status("operator_quota", body, keys.device) == ("rejected", "forbidden")
    assert keys.status("operator_quota", body) == ("ok", None)
    # a later one, an older one and one without a file are answered alike, and the items after it are taken
    assert keys.status("operator_quota", {**body, "at": keys.bill.meter.time()}) == ("ok", None)
    assert keys.status("operator_quota", {"at": keys.bill.meter.time(-60), "subscriptions": []}) == ("ok", None)
    assert keys.status("dfx_key_state", {"issuer": True}) == ("ok", None)
    assert keys.rows("SELECT dfx_issuer.device_id::text FROM hub.dfx_issuer") == [(device.id,)]
    for table in STORED:
        assert keys.rows(f"SELECT count(*) FROM hub.{table}") == [(0,)], table
    assert history(keys.hub.pool, "operator_quota") == []
    # the form is still the contract's: a name twice is refused
    twice = {
        "at": keys.bill.meter.time(),
        "subscriptions": [_subscription("a", "usable"), _subscription("a", "ignored")],
    }
    assert keys.status("operator_quota", twice) == ("rejected", "request_invalid")


def test_the_latest_limit_is_kept_and_released(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = keys.bill.scene.writer
    meter.subscribe(writer)
    limit_at = parse_time(format_time(keys.hub.clock() - timedelta(minutes=5)))
    until = parse_time(format_time(keys.hub.clock() + timedelta(hours=2)))
    body = meter.quota_body(writer.id, window("five_hour", 100, format_time(until)))
    body["limited"] = {"at": format_time(limit_at), "until": format_time(until), "readable": True}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    older = meter.quota_body(writer.id, window("five_hour", 100, format_time(until)))
    older["limited"] = {"at": format_time(limit_at - timedelta(minutes=1)), "until": None, "readable": False}
    assert meter.status("quota", older, meter.low) == ("ok", None)
    assert keys.rows("SELECT at, until, readable FROM hub.quota_limit") == [(limit_at, until, True)]
    # a later report without a limit releases it at its fetch time; the time of the limit stays
    fetched = parse_time(format_time(keys.hub.clock()))
    assert meter.quota(writer.id, window("five_hour", 3), fetched=format_time(fetched)) == ("ok", None)
    assert keys.rows("SELECT at, until FROM hub.quota_limit") == [(limit_at, fetched)]
    # an unreadable subscription reports its limit as well
    unreadable = {"owner_id": writer.id, "unavailable": True, "fetched_at": meter.time()}
    unreadable["limited"] = {"at": meter.time(), "until": None, "readable": False}
    assert meter.status("quota", unreadable, meter.low) == ("ok", None)
    assert keys.rows("SELECT until, readable FROM hub.quota_limit") == [(None, False)]
    # rule E-66: each replaced limit is kept in row_history (by its owner): the release, then the unreadable one
    kept = history(keys.hub.pool, "quota_limit")
    assert [row[0] for row in kept] == ["update", "update"]
    assert {(row[3], row[4]) for row in kept} == {("user", writer.id)}
    assert set(kept[0][2]) == {"until"}
    assert (set(kept[1][2]), kept[1][2]["readable"]) == ({"until", "readable"}, True)


def test_the_quotas_of_an_org_without_anything(keys: Keys) -> None:
    assert _quotas(keys) == {
        "own": {**NOTHING, "providers": [{"provider": entry.family, **NOTHING} for entry in SUBSCRIPTIONS]},
        "operator": {"granted": False, "subscriptions": []},
        "platform": {"available": False},
    }
    assert keys.bill.scene.stranger.browser.get(f"/v1/orgs/{keys.org}/quotas").status_code == 404
    assert keys.bill.scene.writer.browser.get(f"/v1/orgs/{new_id()}/quotas").status_code == 404
    assert audit_rows(keys.bill.meter.desk, "read.org.quotas")


def test_the_quotas_of_an_org_with_own_subscriptions_and_the_operators_pool(keys: Keys) -> None:
    now = keys.hub.clock()
    soon, later = now + timedelta(hours=1), now + timedelta(hours=3)
    writer = keys.bill.scene.writer
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, 'five_hour', 100, %s, 'critical', %s, %s), (%s, 'weekly:opus', 100, %s, NULL, %s, %s),"
        " (%s, 'seven_day', 100, %s, NULL, %s, %s)",
        writer.id,
        later,
        now,
        keys.device.id,
        writer.id,
        later + timedelta(hours=1),
        now,
        keys.device.id,
        writer.id,
        now - timedelta(hours=1),  # reset already
        now,
        keys.device.id,
    )
    keys.bill.platform(keys.issuer)
    keys.bill.meter.desk.online(keys.issuer, seen=now - timedelta(minutes=5))
    # a snapshot an earlier hub kept (a rollback fills the table again): no answer reads it
    left = [_subscription("max-01", "usable", windows=[window("five_hour", 20, format_time(soon))])]
    keys.execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s, %s)",
        keys.issuer.id,
        now,
        json.dumps(left),
        now,
    )
    found = _quotas(keys)
    assert [entry["window"] for entry in found["own"]["windows"]] == ["five_hour", "seven_day", "weekly:opus"]
    assert found["operator"] == {"granted": False, "subscriptions": []}  # not granted by the platform log
    assert found["platform"] == {"available": False}  # the platform device is offline
    # no count of its own: the one count is the provider line of "My subscriptions" (ADR-091 section 3b)
    assert set(found) == {"own", "operator", "platform"}
    _grant_operator_subscriptions(keys)
    keys.online(keys.issuer)
    found = _quotas(keys)
    # granted: what the operator releases for the pool serves the organization, and no token file is listed
    assert found["operator"] == {"granted": True, "subscriptions": []}
    assert found["platform"] == {"available": True}
    assert set(found) == {"own", "operator", "platform"}
    # a platform device whose connection ended is not available, also within the window of its last heartbeat
    keys.bill.meter.desk.offline(keys.issuer)
    assert _quotas(keys)["platform"] == {"available": False}
    keys.online(keys.issuer)
    assert _quotas(keys)["platform"] == {"available": True}
    # a platform device that left the org is not counted
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        keys.issuer.id,
    )
    found = _quotas(keys)
    assert (found["operator"]["granted"], found["platform"]) == (True, {"available": False})


def test_the_own_limit_and_the_unreadable_mark_are_shown(keys: Keys) -> None:
    now = keys.hub.clock()
    writer = keys.bill.scene.writer
    keys.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, NULL, false, %s, %s)",
        writer.id,
        now,
        keys.device.id,
        now,
    )
    found = _quotas(keys)
    assert found["own"]["limited"] == {"at": format_time(now), "until": None, "readable": False}
    keys.execute("UPDATE hub.quota_limit SET until = %s", now - timedelta(seconds=1))
    assert _quotas(keys)["own"]["limited"]["until"] == format_time(now - timedelta(seconds=1))
    keys.execute("DELETE FROM hub.quota_limit")
    keys.execute(
        "INSERT INTO hub.quota_unreadable (owner_id, since, device_id) VALUES (%s, %s, %s)",
        writer.id,
        now,
        keys.device.id,
    )
    found = _quotas(keys)
    assert found["own"]["unreadable"] == {"since": format_time(now)}
    assert found["own"]["limited"] is None


def test_a_held_key_makes_dfx_access_available(keys: Keys) -> None:
    keys.issuer_ready()
    keys.bill.add_prices()
    keys.issued()
    keys.bill.meter.desk.online(keys.issuer, seen=keys.hub.clock() - timedelta(minutes=5))
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        keys.issuer.id,
    )
    assert _quotas(keys)["platform"] == {"available": True}


def test_the_quotas_of_an_org_are_read_by_pages(keys: Keys) -> None:
    """The operator's list is empty on every page, also after a runner of an earlier version reported token files
    (ADR-538 as of 2026-12-27)."""
    writer, path = keys.bill.scene.writer, f"/v1/orgs/{keys.org}/quotas"
    meter = keys.bill.meter
    meter.subscribe(writer)
    assert meter.quota(writer.id, window("five_hour", 5), window("seven_day", 50)) == ("ok", None)
    keys.bill.platform(keys.issuer)
    _grant_operator_subscriptions(keys)
    snapshot = [_subscription(f"max-0{number}", "usable", fetched_at=meter.time(-1)) for number in (3, 1, 2)]
    assert keys.status("operator_quota", {"at": meter.time(-1), "subscriptions": snapshot}) == ("ok", None)
    whole = _quotas(keys)
    assert (whole["operator"]["subscriptions"], len(whole["own"]["windows"])) == ([], 2)
    cut = writer.browser.get(path, params={"limit": "1"}).json()
    assert cut == {
        **whole,
        "own": {**whole["own"], "windows": whole["own"]["windows"][:1], "windows_total": 2},
        "operator": {**whole["operator"], "subscriptions_total": 0},
    }
    assert walk(writer.browser, path, "subscriptions", limit=1, part="subscriptions") == ([], {0})
    assert refused(writer.browser, path, part="own") == ["/part"]
    assert refused(writer.browser, path, before="x") == ["/before"]
    assert refused(writer.browser, path, part="subscriptions", before="x") == ["/before"]


@each_kind()
def test_a_limit_of_an_own_subscription_is_named_at_its_provider(keys: Keys, subscription_kind: str) -> None:
    """`own.providers`: the central limit of the caller's own subscription is at the provider it is of, until its
    release, and at no other one."""
    now, entry = keys.hub.clock(), BY_KIND[subscription_kind]
    keys.bill.meter.login(keys.bill.scene.writer, subscription_kind)
    key = limits.own_key(UUID(keys.bill.scene.writer.id), None if by_owner(subscription_kind, True) else entry.family)
    until = now + timedelta(hours=1)
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
        new_id(),
        key,
        now,
        until,
        keys.org,
        new_id(),
        new_id(),
        now,
    )
    found = {row["provider"]: row for row in _quotas(keys)["own"]["providers"]}
    assert found.pop(entry.family) == {
        **NOTHING,
        "provider": entry.family,
        "limited": {"at": format_time(now), "until": format_time(until), "readable": True},
    }
    assert all(row["limited"] is None for row in found.values())
    # once it passed no provider names it, wherever it is kept; the field for older clients keeps the latest one
    passed = now - timedelta(seconds=1)
    keys.execute("UPDATE hub.access_limit SET at = %s, until = %s", now - timedelta(hours=1), passed)
    if by_owner(subscription_kind, True):
        keys.execute(
            "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
            " VALUES (%s, %s, %s, true, %s, %s)",
            keys.bill.scene.writer.id,
            now - timedelta(hours=1),
            passed,
            keys.device.id,
            now,
        )
    own = _quotas(keys)["own"]
    assert [row["limited"] for row in own["providers"]] == [None] * len(SUBSCRIPTIONS)
    assert (own["limited"] is None) is not by_owner(subscription_kind, True)


@each_kind()
def test_a_refused_reading_names_the_first_refusal_in_a_row(keys: Keys, subscription_kind: str) -> None:
    """`unreadable.since` is the start of the refusal for every kind: a further refused reading keeps it, a reading that
    worked ends it, and the next refusal starts anew."""
    meter, family = keys.bill.meter, BY_KIND[subscription_kind].family
    writer, now = meter.desk.scene.writer, keys.hub.clock()
    meter.login(writer, subscription_kind)

    def reading(seconds: int, *windows: Json) -> str:
        """The reading `seconds` before now, refused without a window; its time."""
        at = format_time(now - timedelta(seconds=seconds))
        body: Json = {"owner_id": writer.id, "fetched_at": at}
        body |= {} if by_owner(subscription_kind, True) else {"family": family}
        body |= {"windows": list(windows)} if windows else {"unavailable": True}
        meter.desk.online(meter.low)
        assert meter.status("quota", body, meter.low) == ("ok", None)
        return at

    def refused() -> Any:
        answer = writer.browser.get("/v1/me/quotas")
        assert answer.status_code == 200, answer.text
        [found] = [entry for entry in answer.json()["providers"] if entry["provider"] == family]
        return found["unreadable"]

    first = reading(50)
    assert refused() == {"since": first}
    reading(40)
    assert refused() == {"since": first}
    reading(30, window("five_hour", 10, format_time(now + timedelta(hours=2))))
    assert refused() is None
    again = reading(20)
    assert refused() == {"since": again}
    reading(10)
    assert refused() == {"since": again}


@each_kind()
def test_a_refused_reading_of_a_named_record_names_the_first_refusal_in_a_row(
    keys: Keys, subscription_kind: str
) -> None:
    """The same row of readings for a record its ID names: a further one of the first program (`UPSERT_READING`), one of
    the further program (`UPSERT_RECORD_READING`)."""
    meter, entry, now = keys.bill.meter, BY_KIND[subscription_kind], keys.hub.clock()
    owner = keys.bill.scene.writer.id
    meter.login(keys.bill.scene.writer, subscription_kind)
    keys.execute("UPDATE hub.credential SET is_primary = false WHERE owner_id = %s", owner)  # a further record
    [(record,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s", owner)

    def reading(seconds: int, *windows: Json) -> tuple[Any, ...]:
        """The refusal and its start the hub keeps after a reading `seconds` before now, refused without a window."""
        at = format_time(now - timedelta(seconds=seconds))
        body: Json = {"owner_id": owner, "subscription_id": record, "fetched_at": at}
        body |= {} if by_owner(subscription_kind, True) else {"family": entry.family}
        body |= {"windows": list(windows)} if windows else {"unavailable": True}
        meter.desk.online(meter.low)
        assert meter.status("quota", body, meter.low) == ("ok", None)
        [found] = keys.rows(
            "SELECT unreadable, unreadable_since, fetched_at FROM hub.subscription_quota WHERE credential_id = %s",
            record,
        )
        assert found[2] == now - timedelta(seconds=seconds)
        return found[:2]

    assert reading(50) == (True, now - timedelta(seconds=50))
    assert reading(40) == (True, now - timedelta(seconds=50))
    assert reading(30, window("five_hour", 10, format_time(now + timedelta(hours=2)))) == (False, None)
    assert reading(20) == (True, now - timedelta(seconds=20))


@each_kind()
@pytest.mark.parametrize("refused_reading", [False, True], ids=["read", "refused"])
def test_a_deleted_subscription_leaves_nothing_at_its_provider(
    keys: Keys, subscription_kind: str, refused_reading: bool
) -> None:
    """The owner deletes the subscription: `providers` names no window, no refusal and no limit of it any more, wherever
    they were kept; the fields beside it, for older clients, stay as they were."""
    meter, entry, now = keys.bill.meter, BY_KIND[subscription_kind], keys.hub.clock()
    writer = meter.desk.scene.writer
    meter.login(writer, subscription_kind)
    body: Json = {"owner_id": writer.id, "fetched_at": format_time(now - timedelta(seconds=5))}
    body |= {} if by_owner(subscription_kind, True) else {"family": entry.family}
    shown = window("five_hour", 10, format_time(now + timedelta(hours=2)))
    body |= {"unavailable": True} if refused_reading else {"windows": [shown]}
    meter.desk.online(meter.low)
    assert meter.status("quota", body, meter.low) == ("ok", None)

    def named() -> tuple[list[Json], list[Any]]:
        """The provider's entry in both answers, and the fields for older clients of both."""
        answer = writer.browser.get("/v1/me/quotas")
        assert answer.status_code == 200, answer.text
        mine, own = answer.json(), _quotas(keys)["own"]
        entries = [next(row for row in each["providers"] if row["provider"] == entry.family) for each in (mine, own)]
        return entries, [mine["quotas"], mine["unreadable"], own["windows"], own["unreadable"]]

    entries, older = named()
    assert all(bool(row["windows"]) is not refused_reading for row in entries)
    assert all((row["unreadable"] is not None) is refused_reading for row in entries)
    deleted = writer.browser.delete(f"/v1/me/credentials/{subscription_kind}")
    assert deleted.status_code == 200, deleted.text
    assert named() == ([{**NOTHING, "provider": entry.family}] * 2, older)


def test_a_refusal_from_before_the_column_stays_usable(keys: Keys) -> None:
    """A row the previous hub code refused has no start of its own: the reading it holds is the start, also after the
    next refusal."""
    meter = keys.bill.meter
    writer, now = meter.desk.scene.writer, keys.hub.clock()
    [entry] = [entry for entry in SUBSCRIPTIONS if not by_owner(entry.kind, True)]
    meter.login(writer, entry.kind)
    before, after = format_time(now - timedelta(seconds=50)), format_time(now - timedelta(seconds=10))
    keys.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " SELECT id, owner_id, NULL, true, %s, %s FROM hub.credential WHERE owner_id = %s AND kind = %s",
        parse_time(before),
        meter.low.id,
        writer.id,
        entry.kind,
    )

    def since() -> Any:
        providers = writer.browser.get("/v1/me/quotas").json()["providers"]
        return next(item["unreadable"] for item in providers if item["provider"] == entry.family)

    assert since() == {"since": before}
    body = {"owner_id": writer.id, "family": entry.family, "unavailable": True, "fetched_at": after}
    meter.desk.online(meter.low)
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert since() == {"since": before}
