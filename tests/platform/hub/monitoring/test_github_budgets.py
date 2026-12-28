"""U-HUB ADR-1051: the GitHub budgets the central executors report, the hub's shared view and its alarms.

Each platform device reports its budgets; the hub stores them, merges every executor's newest word into one view per
identity and resource (the window of the newest reading, the limit and remaining of its word with the most used, the
sessions of all) and answers it
with the floors of the lanes. Only platform devices report; only platform admins read the view; the textfile carries
the figures the operator's rules alarm on. Red on the old state: there was no such route, store or view - every
executor scheduled on its own figures.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CommitStatus
from agent_hub.github_budgets import routes, store, view
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from agent_hub.webhooks.deliveries import EVENTS
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import create, repo, secret_of, send

PATH = "/v1/device/github-budgets"
VIEW = "/v1/platform/github-budgets"
NO_CONTRACT = {"contract": False}
SESSION_A = "01930099-0000-7000-8000-0000000000a1"
SESSION_B = "01930099-0000-7000-8000-0000000000b2"
LANES = {"write": 0, "read": 0, "background": 0}


def item(
    watch: Watch,
    remaining: int,
    *,
    identity: str = "installation:31",
    resource: str = "core",
    reset_in: int = 1800,
    counted: dict[str, int] | None = None,
    held: dict[str, int] | None = None,
    longest: dict[str, int] | None = None,
    sessions: list[str] | None = None,
) -> dict[str, Any]:
    now = int(watch.now().timestamp())
    return {
        "identity": identity,
        "resource": resource,
        "limit": 6750,
        "remaining": remaining,
        "reset": now + reset_in,
        "seen": now,
        "counted": {**LANES, **(counted or {})},
        "held": {**LANES, **(held or {})},
        "longest": {**LANES, **(longest or {})},
        "sessions": sessions or [],
    }


def report(watch: Watch, device: Any, *items: dict[str, Any]) -> Any:
    return watch.fleet.client(device).post(PATH, json={"budgets": list(items)})


def test_the_executors_report_and_get_one_view_of_each_budget(watch: Watch) -> None:
    first = watch.shared
    second, _ = watch.fleet.platform_device()
    watch.desk.online(second)
    answer = report(
        watch,
        first,
        item(watch, 4000, counted={"write": 60, "read": 120}, sessions=[SESSION_A]),
        item(watch, 4990, resource="graphql"),
    )
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert (found["valid_for"], found["next"]) == (view.VALID_FOR_S, view.NEXT_S)
    core = next(entry for entry in found["budgets"] if entry["resource"] == "core")
    assert (core["remaining"], core["sessions"], core["low"]) == (4000, 1, False)
    # another executor saw the budget lower and spent for another session: both get the lower word, both sessions
    later = report(watch, second, item(watch, 3500, sessions=[SESSION_B, SESSION_A]))
    assert later.status_code == 200, later.text
    shared = later.json()["budgets"]
    assert [(entry["identity"], entry["resource"], entry["remaining"], entry["sessions"]) for entry in shared] == [
        ("installation:31", "core", 3500, 2)
    ]
    again = report(watch, first, item(watch, 3900)).json()["budgets"][0]
    assert again["remaining"] == 3500  # the lowest word of the window wins
    rates = {"write": 60 * 60.0, "read": 120 * 60.0, "background": 0.0}  # one minute of counts so far
    reset = float(int(watch.now().timestamp()) + 1800)
    assert again["floors"] == view.floors(6750, reset, rates, watch.now().timestamp())
    assert again["following"] == view.floors(6750, reset + 3600, rates, reset)
    rows = watch.desk.rows("SELECT counted_write, counted_read, remaining_min FROM hub.github_budget_count")
    assert sorted(rows) == [(0, 0, 4990), (60, 120, 3500)]


def test_the_window_of_the_newest_reading_sets_the_view_and_its_sessions(watch: Watch) -> None:
    """2026-12-22: two windows of the same installation were reported at once (resets 16:19 and 16:57) and the earliest
    reset set the floors. The view and its sessions are those of the word GitHub gave last (`seen`). Red before: the
    older reading's window won; red too when the store does not pass `seen_at`, since every word then counts as heard
    now and the earliest reset wins again."""
    first, now = watch.shared, int(watch.now().timestamp())
    second, _ = watch.fleet.platform_device()
    watch.desk.online(second)
    stale = {**item(watch, 120, reset_in=780, sessions=[SESSION_A]), "seen": now - 2400}
    assert report(watch, first, stale).status_code == 200
    newest = {**item(watch, 5200, reset_in=3060, sessions=[SESSION_B]), "seen": now}
    answer = report(watch, second, newest)
    assert answer.status_code == 200, answer.text
    [core] = answer.json()["budgets"]
    assert (core["reset"], core["remaining"], core["sessions"]) == (now + 3060, 5200, 1)
    [shown] = admin(watch).browser.get(VIEW).json()["budgets"]
    assert (shown["remaining"], shown["sessions"], shown["devices"]) == (5200, 1, 2)


def word(watch: Watch) -> list[Any]:
    return watch.desk.rows(
        "SELECT remaining, extract(epoch FROM reset_at)::bigint, extract(epoch FROM seen_at)::bigint"
        " FROM hub.github_budget_word"
    )


def test_an_older_higher_word_of_the_same_device_never_replaces_a_newer_lower_one(watch: Watch) -> None:
    """Review 2: the CI controller and its runner's daemon report the same App installation under one device. The
    controller's newer, lower word (900) stays when the daemon's older, higher one (1 200, seen a minute before)
    arrives after it in the same window; a word of the next window replaces it, one of an earlier window does not."""
    device, now = watch.shared, int(watch.now().timestamp())
    reset = now + 1800
    assert report(watch, device, {**item(watch, 900), "reset": reset, "seen": now}).status_code == 200
    older = report(watch, device, {**item(watch, 1200), "reset": reset, "seen": now - 60})
    assert older.status_code == 200, older.text
    assert word(watch) == [(900, reset, now)]
    assert older.json()["budgets"][0]["remaining"] == 900
    lower = report(watch, device, {**item(watch, 700), "reset": reset, "seen": now - 30})
    assert lower.json()["budgets"][0]["remaining"] == 700  # a lower word of the window always counts
    assert word(watch) == [(700, reset, now)]
    following = reset + 3600
    report(watch, device, {**item(watch, 6000), "reset": following, "seen": now})
    assert word(watch) == [(6000, following, now)]  # the next window: GitHub's new word
    report(watch, device, {**item(watch, 100), "reset": reset, "seen": now})
    assert word(watch) == [(6000, following, now)]  # a word of the window before changes nothing


class Statements:
    """A connection that keeps the text of every statement it runs."""

    def __init__(self, connection: Any) -> None:
        self.connection, self.seen = connection, list[str]()

    def execute(self, query: str, values: Any = None) -> Any:
        self.seen.append(query)
        return self.connection.execute(query, values)


def test_the_words_of_a_report_are_one_statement_and_a_budget_named_twice_one_more(watch: Watch) -> None:
    """ADR-1191: a report's words were one round trip per budget. A budget named again is judged against the row its
    first word left: an older word of the same window with less used changes nothing."""
    now = watch.now()
    seen, device = int(now.timestamp()), UUID(watch.shared.id)

    def named(resource: str, remaining: int, at: int = 0) -> store.Item:
        return store.Item("installation:31", resource, 6750, remaining, seen + 1800, seen + at)

    items = [named("search", 30), named("core", 900), named("core", 1200, -60), named("graphql", 4000)]
    with watch.hub.pool.connection() as connection, connection.transaction():
        counted = Statements(connection)
        store.record(counted, device, items[:2], now)
        assert counted.seen.count(store.WORD_UPSERT) == 1
        counted.seen.clear()
        store.record(counted, device, items, now)
        assert counted.seen.count(store.WORD_UPSERT) == 2
    rows = watch.desk.rows("SELECT resource, remaining FROM hub.github_budget_word ORDER BY resource")
    assert rows == [("core", 900), ("graphql", 4000), ("search", 30)]


def test_the_apps_and_owners_of_a_report_are_one_statement_each_and_none_without_one(watch: Watch) -> None:
    """The last word on an App or owner named twice counts, an event named `null` stays a name, and a report without
    Apps and owners, as most are, reads and writes nothing for them."""
    now, device = watch.now(), UUID(watch.shared.id)
    create(admin(watch), "DFX-Org", watch)
    with watch.hub.pool.connection() as connection, connection.transaction():
        counted = Statements(connection)
        store.record_apps(counted, device, [], now)
        store.record_owners(counted, device, [], now)
        assert (store.apps(counted, now, []), store.owners(counted, now, [])) == ([], [])
        assert counted.seen == []
        store.record_apps(counted, device, [("one", ("push",)), ("two", ()), ("one", ("null", "status"))], now)
        store.record_owners(counted, device, [("dfx-org", 3), ("no-hook", 5), ("dfx-org", 1)], now)
        assert len(counted.seen) == 2
    assert watch.desk.rows("SELECT slug, events FROM hub.github_app_word ORDER BY slug") == [
        ("one", ["null", "status"]),
        ("two", []),
    ]
    assert watch.desk.rows("SELECT owner, open_changes FROM hub.github_owner_word") == [("dfx-org", 1)]


def test_a_limit_raised_within_a_window_keeps_its_own_remaining_in_the_store_and_the_view(watch: Watch) -> None:
    """An App installation's limit grows with its repositories (the DFX App's 7 850 is 5 000 and 57 repositories at
    50); GitHub keeps what was used. Red on the old state: the device's row kept the old word's remaining (200) next to
    the new limit (7 850), the minute's row did the same, and the view held every read below its read floor."""
    device, now = watch.shared, int(watch.now().timestamp())
    reset = now + 1800
    before = {**item(watch, 200), "limit": 5000, "reset": reset, "seen": now - 5}  # 4 800 used
    assert report(watch, device, before).status_code == 200
    after = report(watch, device, {**item(watch, 3040), "limit": 7850, "reset": reset, "seen": now})  # 4 810 used
    assert after.status_code == 200, after.text
    [core] = after.json()["budgets"]
    assert (core["limit"], core["remaining"]) == (7850, 3040)
    assert core["remaining"] >= core["floors"]["read"]
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_budget_word") == [(7850, 3040)]
    assert watch.desk.rows("SELECT rate_limit, remaining_min FROM hub.github_budget_count") == [(7850, 3040)]
    # an older word of the old limit that arrives late changes nothing: less was used then
    late = report(watch, device, {**item(watch, 250), "limit": 5000, "reset": reset, "seen": now - 9})
    assert (late.json()["budgets"][0]["limit"], late.json()["budgets"][0]["remaining"]) == (7850, 3040)
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_budget_word") == [(7850, 3040)]


def test_an_equally_used_word_after_a_raise_wins_in_the_store_also_when_the_older_one_arrives_late(
    watch: Watch,
) -> None:
    """A 304 counts nothing, so the first word after a raise shows the used of the last one before it (4 800). Review 1
    of #2099: on a tie the store kept whichever arrived last and the view the lower limit, so the older word held every
    read."""
    device, now = watch.shared, int(watch.now().timestamp())
    reset = now + 1800
    after = {**item(watch, 3050), "limit": 7850, "reset": reset, "seen": now}
    assert report(watch, device, after).status_code == 200
    late = report(watch, device, {**item(watch, 200), "limit": 5000, "reset": reset, "seen": now - 9})
    assert late.status_code == 200, late.text
    [core] = late.json()["budgets"]
    assert (core["limit"], core["remaining"]) == (7850, 3050)
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_budget_word") == [(7850, 3050)]
    assert watch.desk.rows("SELECT rate_limit, remaining_min FROM hub.github_budget_count") == [(7850, 3050)]


def test_an_organization_s_device_is_refused_and_a_report_is_checked(watch: Watch) -> None:
    org_device = watch.own
    watch.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", watch.mine.id, org_device.id)
    refused = report(watch, org_device, item(watch, 10))
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_word") == [(0,)]
    client = watch.fleet.client(watch.shared)
    bad = client.post(PATH, json={"budgets": [{**item(watch, 10), "identity": "Bob"}]}, extensions=NO_CONTRACT)
    assert bad.status_code == 400
    upper = client.post(PATH, json={"budgets": [], "owners": [{"owner": "DFX", "open": 1}]}, extensions=NO_CONTRACT)
    assert upper.status_code == 400
    many = [{"slug": f"app-{n}", "events": []} for n in range(21)]
    assert client.post(PATH, json={"budgets": [], "apps": many}, extensions=NO_CONTRACT).status_code == 400


def test_a_reset_or_seen_beyond_the_plausible_dates_is_refused_as_a_bad_request(watch: Watch) -> None:
    """Review 2: a `reset` of 2**40 passed the model and failed the store (`503`). `reset` and `seen` end at
    `routes.TIMESTAMP_MAX` (2100-01-01), in the model and the contract: a later one is refused like any request outside
    the contract, and the store never sees it."""
    client = watch.fleet.client(watch.shared)
    for field_name in ("reset", "seen"):
        for value in (routes.TIMESTAMP_MAX + 1, 2**40):
            bad = {**item(watch, 10), field_name: value}
            refused = client.post(PATH, json={"budgets": [bad]}, extensions=NO_CONTRACT)
            assert refused.status_code == 400, (field_name, value, refused.text)
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_word") == [(0,)]
    edge = {**item(watch, 10), "reset": routes.TIMESTAMP_MAX}
    assert client.post(PATH, json={"budgets": [edge]}).status_code == 200  # the bound itself is a date the store holds


def test_a_word_of_an_ended_window_or_a_silent_executor_gives_no_view(watch: Watch) -> None:
    ended = report(watch, watch.shared, item(watch, 10, reset_in=-1))
    assert ended.status_code == 200, ended.text
    assert ended.json()["budgets"] == []
    report(watch, watch.shared, item(watch, 3000))
    watch.hub.clock.advance(view.FRESH_S + 1)
    with watch.hub.pool.connection() as connection:
        assert store.views(connection, watch.now()) == []


def test_the_platform_view_and_the_textfile_carry_the_alarms(watch: Watch, tmp_path: Path) -> None:
    report(
        watch,
        watch.shared,
        item(watch, 1500, held={"write": 1, "background": 4}, longest={"write": 171, "background": 1700}),
        item(watch, 4900, identity="account:7"),
    )
    listed = admin(watch).browser.get(VIEW)
    assert listed.status_code == 200, listed.text
    budgets = {entry["identity"]: entry for entry in listed.json()["budgets"]}
    held = budgets["installation:31"]
    assert (held["low"], held["person_held"], held["remaining"], held["devices"]) == (True, True, 1500, 1)
    assert held["held"] == {"write": 1, "read": 0, "background": 4}
    assert held["longest"] == {"write": 171, "read": 0, "background": 1700}
    quiet = budgets["account:7"]
    assert (quiet["low"], quiet["person_held"]) == (False, False)
    assert watch.world.user().browser.get(VIEW).status_code == 403
    with watch.hub.pool.connection() as connection:
        found = store.views(connection, watch.now())
    body = textfile.render(Sizes(1, ()), 1, watch.now().timestamp(), budgets=found)
    assert 'agent_hub_github_budget_remaining{identity="installation:31",resource="core"} 1500' in body
    assert 'agent_hub_github_budget_limit{identity="account:7",resource="core"} 6750' in body
    assert 'agent_hub_github_budget_held{identity="installation:31",resource="core",lane="write"} 1' in body
    assert (
        'agent_hub_github_budget_held_longest_seconds{identity="installation:31",resource="core",lane="write"} 171'
        in body
    )
    assert 'agent_hub_github_budget_floor{identity="installation:31",resource="core",lane="read"}' in body
    assert 'agent_hub_github_budget_rate{identity="account:7",resource="core",lane="background"} 0' in body
    assert "agent_hub_github_budget_reset_timestamp_seconds" in body
    assert "agent_hub_github_budget" not in textfile.render(Sizes(1, ()), 1, 0.0)
    with watch.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, watch.now().timestamp())
    assert "agent_hub_github_budget_remaining" in written.read_text(encoding="utf-8")


# -- the webhook alarms (2026-12-10: the DFX App's webhook lost its events and nothing noticed) ----------------------


def alarms(watch: Watch, apps: list[dict[str, Any]], owners: list[dict[str, Any]]) -> dict[str, Any]:
    answer = watch.fleet.client(watch.shared).post(PATH, json={"budgets": [], "apps": apps, "owners": owners})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_an_app_without_every_routed_event_is_named_with_what_it_lacks(watch: Watch) -> None:
    found = alarms(watch, [{"slug": "dfx-agent", "events": ["push"]}, {"slug": "full", "events": sorted(EVENTS)}], [])
    assert found["apps"] == [
        {"slug": "dfx-agent", "missing": sorted(view.WANTED_EVENTS - {"push"})},
        {"slug": "full", "missing": []},
    ]
    assert alarms(watch, [], [])["apps"] == []  # only the Apps of the report
    with watch.hub.pool.connection() as connection:
        assert [slug for slug, _missing in store.apps(connection, watch.now())] == ["dfx-agent", "full"]
    watch.hub.clock.advance(view.APP_FRESH_S + 1)
    with watch.hub.pool.connection() as connection:
        assert store.apps(connection, watch.now()) == []  # an executor that stopped naming it


def test_a_hook_silent_for_30_minutes_while_its_owner_has_open_changes_is_named(watch: Watch, tmp_path: Path) -> None:
    hook = create(admin(watch), "DFX-Org", watch)
    owners = [{"owner": "dfx-org", "open": 3}, {"owner": "no-hook", "open": 5}, {"owner": "dfx-org", "open": 1}]
    assert alarms(watch, [], owners)["owners"] == [{"owner": "dfx-org", "silent_s": 0, "silent": False}]
    assert watch.desk.rows("SELECT owner, open_changes FROM hub.github_owner_word") == [("dfx-org", 1)]  # no-hook: none
    watch.hub.clock.advance(view.HOOK_SILENT_S + 1)
    silent = alarms(watch, [], [{"owner": "dfx-org", "open": 3}])["owners"]
    assert silent == [{"owner": "dfx-org", "silent_s": int(view.HOOK_SILENT_S) + 1, "silent": True}]
    listed = admin(watch).browser.get(VIEW).json()
    assert listed["owners"] == [{"owner": "dfx-org", "open": 3, "silent_s": 1801, "silent": True}]
    with watch.hub.pool.connection() as connection:
        body = textfile.render(
            Sizes(1, ()),
            1,
            0.0,
            apps=store.apps(connection, watch.now()),
            owners=store.owners(connection, watch.now()),
        )
    assert 'agent_hub_github_hook_silent_seconds{owner="dfx-org"} 1801' in body
    delivery = gh.deliver(
        "status", gh.status(repo(), CommitStatus(1, "a" * 40, "ci", "success"), 1000), secret_of(hook)
    )
    assert send(watch, delivery).status_code == 200
    assert alarms(watch, [], [{"owner": "dfx-org", "open": 3}])["owners"] == [
        {"owner": "dfx-org", "silent_s": 0, "silent": False}
    ]
    assert alarms(watch, [], [{"owner": "dfx-org", "open": 0}])["owners"] == []  # no open pull request: no alarm
    watch.hub.clock.advance(view.FRESH_S + 1)
    with watch.hub.pool.connection() as connection:
        assert store.owners(connection, watch.now()) == []  # an executor that stopped counting


def test_the_textfile_names_an_app_s_missing_events() -> None:
    body = textfile.render(Sizes(1, ()), 1, 0.0, apps=[("dfx-agent", ["push", "status"]), ("full", [])])
    assert 'agent_hub_github_app_events_missing{app="dfx-agent"} 2' in body
    assert 'agent_hub_github_app_events_missing{app="full"} 0' in body
    assert "agent_hub_github_hook_silent_seconds" not in body
    assert view.missing_events(["push"]) == sorted(view.WANTED_EVENTS - {"push"})
    assert "ping" not in view.WANTED_EVENTS
    assert view.silent(0.0, view.HOOK_SILENT_S + 0.5)
    assert not view.silent(0.0, view.HOOK_SILENT_S)
