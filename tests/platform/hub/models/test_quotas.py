"""U-HUB-models (quotas): the latest observed limit of an own subscription (`quota.limited`), the operator
subscriptions of a platform device (`operator_quota`) and `GET /v1/orgs/{org}/quotas` (ADR-081 section 6, KOR-50)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.crypto.encoding import b64u_encode, format_time, parse_time
from agent_hub.models import quotas
from tests.platform.hub.events.support import Json
from tests.platform.hub.kept import history
from tests.platform.hub.models.support import Keys
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import window
from tests.platform.hub.walking import refused, walk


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


def test_the_hub_reads_a_used_up_token_file_from_its_windows() -> None:
    """A token file the device calls usable at 100 % of a window of the whole subscription is exhausted until that
    window's reset, with an unknown release while the used-up window has no known reset; a week per model, a passed
    reset and a state other than usable change nothing (2026-12-14: a file at 100 % read `usable`)."""
    now = parse_time("2026-12-14T20:34:00.000Z")
    reset, passed = format_time(now + timedelta(minutes=66)), format_time(now - timedelta(minutes=1))

    def state(entry_state: str, *windows: Json) -> tuple[str, str | None]:
        found = quotas.used_up_file(_subscription("herni", entry_state, windows=list(windows)), now)
        return found["state"], found["until"]

    assert state("usable", window("five_hour", 100.0, reset), window("seven_day", 40, None)) == ("exhausted", reset)
    assert state("usable", window("seven_day", 100, None)) == ("exhausted", None)
    assert state("usable", window("five_hour", 100, reset), window("seven_day", 100, None)) == ("exhausted", None)
    assert state("usable", window("five_hour", 99.9, reset)) == ("usable", None)
    assert state("usable", window("five_hour", 100, passed)) == ("usable", None)
    assert state("usable", window("weekly:opus", 100, None), window("weekly:Fable", 100, reset)) == ("usable", None)
    assert state("ignored", window("five_hour", 100, reset)) == ("ignored", None)
    entry = _subscription("herni", "usable", windows=[window("five_hour", 3, reset)])
    assert quotas.used_up_file(entry, now) is entry


def _quotas(keys: Keys, actor: Any = None) -> Json:
    response = (actor or keys.bill.scene.writer).browser.get(f"/v1/orgs/{keys.org}/quotas")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _subscription(name: str, state: str, **fields: Any) -> Json:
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


def _grant_operator_subscriptions(keys: Keys) -> None:
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=keys.org, granted=True)
    insert_platform_entries(keys.hub.pool, log.entries, keys.hub.clock())


def test_the_operator_snapshot_comes_from_platform_devices_only(keys: Keys) -> None:
    body = {"at": keys.bill.meter.time(-1), "subscriptions": [_subscription("max-01", "usable")]}
    assert keys.status("operator_quota", body, keys.device) == ("rejected", "forbidden")
    keys.bill.platform(keys.issuer)
    assert keys.status("operator_quota", body) == ("ok", None)
    older = {"at": keys.bill.meter.time(-60), "subscriptions": []}
    assert keys.status("operator_quota", older) == ("ok", None)  # an older snapshot changes nothing
    stored = keys.rows("SELECT snapshot FROM hub.operator_quota WHERE device_id = %s", keys.issuer.id)
    assert [entry["name"] for entry in stored[0][0]] == ["max-01"]
    assert history(keys.hub.pool, "operator_quota") == []  # the older one changed nothing
    # rule E-66: a newer snapshot replaces it; the replaced one is kept in row_history (by the device)
    newer = {"at": keys.bill.meter.time(), "subscriptions": [_subscription("max-02", "usable")]}
    assert keys.status("operator_quota", newer) == ("ok", None)
    [(op, _key, old, kind, sel)] = history(keys.hub.pool, "operator_quota")
    assert (op, [entry["name"] for entry in old["snapshot"]], kind, sel) == (
        "update",
        ["max-01"],
        "device",
        keys.issuer.id,
    )
    stored = keys.rows("SELECT snapshot FROM hub.operator_quota WHERE device_id = %s", keys.issuer.id)
    assert [entry["name"] for entry in stored[0][0]] == ["max-02"]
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
        "own": {"windows": [], "unreadable": None, "limited": None},
        "operator": {"granted": False, "subscriptions": []},
        "platform": {"available": False},
    }
    assert keys.bill.scene.stranger.browser.get(f"/v1/orgs/{keys.org}/quotas").status_code == 404
    assert keys.bill.scene.writer.browser.get(f"/v1/orgs/{new_id()}/quotas").status_code == 404
    assert audit_rows(keys.bill.meter.desk, "read.org.quotas")


def test_the_quotas_of_an_org_with_own_and_operator_subscriptions(keys: Keys) -> None:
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
    snapshot = [
        _subscription(
            "max-02",
            "usable",
            windows=[
                window("five_hour", 20, format_time(soon)),
                window("seven_day", 55, None),
                window("weekly:opus", 99, None),
                window("weekly:Fable", 70, format_time(later)),
            ],
            fetched_at=format_time(now),
        ),
        _subscription(
            "max-05",
            "usable",
            windows=[window("five_hour", 10, format_time(soon)), window("weekly:Fable", 100, format_time(later))],
            fetched_at=format_time(now),
        ),
        # the week fuller than the week of Fable: it limits Fable too (the week of Fable is a cap inside the week)
        _subscription(
            "max-06",
            "usable",
            windows=[
                window("five_hour", 0, format_time(soon)),
                window("seven_day", 90, format_time(later)),
                window("weekly:Fable", 10, format_time(later + timedelta(hours=2))),
            ],
            fetched_at=format_time(now),
        ),
        # the week used up: it blocks Fable (also without a known reset) and is the fullest window for Fable
        _subscription(
            "max-07",
            "usable",
            windows=[
                window("five_hour", 30, format_time(soon)),
                window("seven_day", 100, format_time(later)),
                window("weekly:Fable", 20, format_time(later)),
            ],
            fetched_at=format_time(now),
        ),
        _subscription(
            "max-08",
            "usable",
            windows=[window("five_hour", 30, format_time(soon)), window("seven_day", 100, None)],
            fetched_at=format_time(now),
        ),
        # the 5 hours used up too, with a known reset: the release stays the time of the answer, not that reset
        _subscription(
            "max-09",
            "usable",
            windows=[
                window("five_hour", 100, format_time(soon)),
                window("seven_day", 100, None),
                window("weekly:Fable", 20, format_time(later)),
            ],
            fetched_at=format_time(now),
        ),
        _subscription("max-01", "exhausted", readable=False, limited_at=format_time(now), until=format_time(soon)),
        _subscription("max-03", "exhausted", readable=False, limited_at=format_time(now)),
        _subscription("max-04", "blocked"),
    ]
    assert keys.status("operator_quota", {"at": keys.bill.meter.time(-1), "subscriptions": snapshot}) == ("ok", None)
    found = _quotas(keys)
    assert [entry["window"] for entry in found["own"]["windows"]] == ["five_hour", "seven_day", "weekly:opus"]
    assert found["operator"] == {"granted": False, "subscriptions": []}  # not granted by the platform log
    assert found["platform"] == {"available": False}  # the platform device is offline
    # no count of its own: the one count is the provider line of "My subscriptions" (ADR-091 section 3b)
    assert set(found) == {"own", "operator", "platform"}
    _grant_operator_subscriptions(keys)
    keys.online(keys.issuer)
    found = _quotas(keys)
    assert found["platform"] == {"available": True}
    # a platform device whose connection ended is not available, also within the window of its last heartbeat
    keys.bill.meter.desk.offline(keys.issuer)
    assert _quotas(keys)["platform"] == {"available": False}
    keys.online(keys.issuer)
    # every entry names its provider (ADR-1882)
    assert (found["operator"]["granted"], {entry["provider"] for entry in found["operator"]["subscriptions"]}) == (
        True,
        {"claude"},
    )
    assert [
        (entry["label"], entry["state"], entry["used_percent"]) for entry in found["operator"]["subscriptions"]
    ] == [
        ("max-01", "exhausted", None),
        ("max-02", "usable", 55),
        ("max-03", "exhausted", None),
        ("max-04", "blocked", None),
        ("max-05", "usable", 10),
        ("max-06", "usable", 90),
        # a window of the whole subscription at 100 %: exhausted by the hub's reading of the windows, whatever the
        # device calls it (it knows only usable and ignored)
        ("max-07", "exhausted", 100),
        ("max-08", "exhausted", 100),
        ("max-09", "exhausted", 100),
    ]
    assert found["operator"]["subscriptions"][1]["resets_at"] is None  # the seven-day window is the fullest
    # for using Fable only (ADR-091 section 3a, 2026-12-02): the fullest of the 5 hours, the week and the week of Fable
    # - never freer than the general value - and the release of the last used-up one of them
    fable = {entry["label"]: entry["fable"] for entry in found["operator"]["subscriptions"]}
    # the week of Fable fuller than the week (70 > 55): it binds Fable
    assert fable["max-02"] == {"used_percent": 70, "resets_at": format_time(later), "release": None}
    assert fable["max-05"] == {"used_percent": 100, "resets_at": format_time(later), "release": format_time(later)}
    # the week fuller than the week of Fable (90 > 10): the week binds Fable as well, as in the general value (was 10)
    assert fable["max-06"] == {"used_percent": 90, "resets_at": format_time(later), "release": None}
    assert all(
        entry["fable"]["used_percent"] >= entry["used_percent"]
        for entry in found["operator"]["subscriptions"]
        if entry["used_percent"] is not None
    )
    assert fable["max-07"] == {"used_percent": 100, "resets_at": format_time(later), "release": format_time(later)}
    # a used-up week without a known reset blocks too: its release is unknown, given as the time of the answer
    open_week = fable["max-08"]
    assert (open_week["used_percent"], open_week["resets_at"]) == (100, None)
    assert now <= parse_time(open_week["release"]) <= keys.hub.clock()
    # beside a used-up 5 hours with a known reset: still the time of the answer, never that reset
    both = fable["max-09"]
    assert (both["used_percent"], both["resets_at"]) == (100, None)
    assert both["release"] != format_time(soon)
    assert now <= parse_time(both["release"]) <= keys.hub.clock()
    assert fable["max-01"] == {"used_percent": None, "resets_at": None, "release": None}
    # every token file brings its state and release for the one count of the browser (ADR-091 section 3b)
    files = {entry["label"]: (entry["state"], entry["until"]) for entry in found["operator"]["subscriptions"]}
    assert files["max-01"] == ("exhausted", format_time(soon))
    # until the reset of the used-up window; a used-up window without a known reset leaves the release unknown, also
    # beside a used-up window with one
    assert [files[label] for label in ("max-06", "max-07", "max-08", "max-09")] == [
        ("usable", None),
        ("exhausted", format_time(later)),
        ("exhausted", None),
        ("exhausted", None),
    ]
    # what the page shows of each is the hub's (owner rule 2026-12-10): what is left of the fullest window and the time
    # it names - an exhausted one's release, else the reset of its fullest window
    entries = found["operator"]["subscriptions"]
    shown = {entry["label"]: (entry["free_percent"], entry["release_at"]) for entry in entries}
    assert shown["max-01"] == (None, format_time(soon))
    assert shown["max-02"] == (45.0, None)
    assert shown["max-05"] == (90.0, format_time(soon))
    assert shown["max-07"] == (0.0, format_time(later))
    assert set(found) == {"own", "operator", "platform"}
    # a platform device that left the org is not counted
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        keys.issuer.id,
    )
    found = _quotas(keys)
    assert (found["operator"]["subscriptions"], found["platform"]) == ([], {"available": False})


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
    writer, path = keys.bill.scene.writer, f"/v1/orgs/{keys.org}/quotas"
    meter = keys.bill.meter
    meter.subscribe(writer)
    assert meter.quota(writer.id, window("five_hour", 5), window("seven_day", 50)) == ("ok", None)
    keys.bill.platform(keys.issuer)
    _grant_operator_subscriptions(keys)
    snapshot = [_subscription(f"max-0{number}", "usable", fetched_at=meter.time(-1)) for number in (3, 1, 2)]
    assert keys.status("operator_quota", {"at": meter.time(-1), "subscriptions": snapshot}) == ("ok", None)
    whole = _quotas(keys)
    listed = whole["operator"]["subscriptions"]
    assert (len(listed), len(whole["own"]["windows"])) == (3, 2)
    cut = writer.browser.get(path, params={"limit": "1"}).json()
    assert cut == {
        **whole,
        "own": {**whole["own"], "windows": whole["own"]["windows"][:1], "windows_total": 2},
        "operator": {**whole["operator"], "subscriptions": listed[:1], "subscriptions_total": 3},
    }
    for limit in (1, 2, 3):
        assert walk(writer.browser, path, "subscriptions", limit=limit, part="subscriptions") == (listed, {3})
    assert refused(writer.browser, path, part="own") == ["/part"]
    assert refused(writer.browser, path, before="x") == ["/before"]
