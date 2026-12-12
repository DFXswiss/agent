"""U-HUB ADR-1051: the GitHub budgets the central executors report, the hub's shared view and its alarms.

Each platform device reports its budgets; the hub stores them, merges every executor's newest word into one view per
identity and resource (the lowest remaining, the earliest reset, the sessions of all) and answers it with the floors
of the lanes. Only platform devices report; only platform admins read the view; the textfile carries the figures the
operator's rules alarm on. Red on the old state: there was no such route, store or view - every executor scheduled on
its own figures.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_hub.github_budgets import store, view
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin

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


def test_an_organization_s_device_is_refused_and_a_report_is_checked(watch: Watch) -> None:
    org_device = watch.own
    watch.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", watch.mine.id, org_device.id)
    refused = report(watch, org_device, item(watch, 10))
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_word") == [(0,)]
    client = watch.fleet.client(watch.shared)
    bad = client.post(PATH, json={"budgets": [{**item(watch, 10), "identity": "Bob"}]}, extensions=NO_CONTRACT)
    assert bad.status_code == 400
    empty = client.post(PATH, json={"budgets": []}, extensions=NO_CONTRACT)
    assert empty.status_code == 400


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
