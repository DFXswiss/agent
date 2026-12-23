"""U-HUB ADR-1914 addendum: the GitHub requests of a credential by caller, endpoint, outcome and task, per hour.

An executor's report carries, per budget, its requests by type of work, endpoint and outcome and the counted ones per
session; the hub adds them up per hour, maps each session to its task and answers the breakdown of one credential to
platform admins: the top endpoints, callers and tasks per hour and over the window, the counted requests of no task,
the share of background work and what the response cache saved. The hub tells the executor that it takes them
(`breakdown: true`). Red on the old state: the report had no such fields and the hub no such tables or route.
"""

from __future__ import annotations

from typing import Any

from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import PATH, item
from tests.platform.hub.monitoring.test_github_capacity import _hour, report

BREAKDOWN = "/v1/platform/github-capacity/breakdown"
NO_CONTRACT = {"contract": False}
COMMENT = "POST /repos/{r}/issues/*/comments"
PULL = "GET /repos/{r}/pulls/*"
CHECKS = "GET /repos/{r}/commits/*/check-runs"
UNKNOWN_SESSION = "01930099-0000-7000-8000-0000000000ff"


def call(kind: str, endpoint: str, outcome: str, count: int) -> dict[str, Any]:
    return {"kind": kind, "endpoint": endpoint, "outcome": outcome, "count": count}


def test_a_report_s_breakdown_is_kept_per_hour_and_shown_by_endpoint_caller_and_task(watch: Watch) -> None:
    _hour(watch, 0)
    task_a, session_a = watch.session(watch.shared, watch.mine.default_wg)
    task_b, session_b = watch.session(watch.shared, watch.mine.default_wg)
    first = {
        **item(watch, 5000, counted={"write": 4, "read": 30, "background": 10}),
        "calls": [
            call("github.comment", COMMENT, "counted", 4),
            call("github.get_checks", CHECKS, "counted", 20),
            call("github.get_checks", CHECKS, "fresh", 60),
            call("keeper", PULL, "counted", 10),
            call("keeper", PULL, "not_modified", 30),
        ],
        "session_calls": [
            {"session": session_a, "count": 20},
            {"session": session_b, "count": 4},
            {"session": UNKNOWN_SESSION, "count": 2},
        ],
    }
    answer = report(watch, watch.shared, first)
    assert answer.status_code == 200, answer.text
    assert answer.json()["breakdown"] is True
    again = {**item(watch, 4900), "calls": [call("github.comment", COMMENT, "counted", 1)]}
    again["session_calls"] = [{"session": session_b, "count": 1}]
    assert report(watch, watch.shared, again).status_code == 200
    rows = watch.desk.rows(
        "SELECT kind, endpoint, outcome, calls FROM hub.github_call_hour ORDER BY kind, endpoint, outcome"
    )
    assert rows == [
        ("github.comment", COMMENT, "counted", 5),
        ("github.get_checks", CHECKS, "counted", 20),
        ("github.get_checks", CHECKS, "fresh", 60),
        ("keeper", PULL, "counted", 10),
        ("keeper", PULL, "not_modified", 30),
    ]
    tasks = watch.desk.rows("SELECT task_id::text, calls FROM hub.github_task_hour ORDER BY calls DESC")
    assert tasks == [(task_a, 20), (task_b, 5)]  # the unknown session counts for no task
    found = admin(watch).browser.get(BREAKDOWN, params={"identity": "installation:31", "hours": "2", "top": "2"})
    assert found.status_code == 200, found.text
    shown = found.json()
    assert (shown["identity"], shown["resource"], shown["hours"], shown["top"]) == ("installation:31", "core", 2, 2)
    total = shown["total"]
    assert total["outcomes"] == {
        "counted": 35,
        "not_modified": 30,
        "cached": 0,
        "fresh": 60,
        "coalesced": 0,
        "batched": 0,
    }
    assert (total["saved"], total["saved_share"]) == (90, round(90 / 125, 4))
    assert total["endpoints"] == [
        {"endpoint": CHECKS, "counted": 20, "total": 80},
        {"endpoint": PULL, "counted": 10, "total": 40},
    ]
    assert total["callers"] == [
        {"kind": "github.get_checks", "counted": 20, "total": 80},
        {"kind": "keeper", "counted": 10, "total": 40},
    ]
    assert total["tasks"] == [{"task_id": task_a, "counted": 20}, {"task_id": task_b, "counted": 5}]
    assert total["untasked"] == 10
    assert total["background_share"] == round(10 / 44, 4)
    [hour] = shown["by_hour"]
    assert hour["outcomes"] == total["outcomes"]
    assert [entry["kind"] for entry in hour["callers"]] == ["github.get_checks", "keeper"]


def test_session_counts_of_only_unknown_sessions_keep_the_calls_and_count_for_no_task(watch: Watch) -> None:
    """`_Pass._breakdown` with session counts whose sessions the hub does not know: the calls are kept, no task row is
    written, and every counted request is `untasked`."""
    _hour(watch, 0)
    only = {
        **item(watch, 5000, counted={"read": 7}),
        "calls": [
            call("github.get_pull_request", PULL, "counted", 7),
            call("github.get_pull_request", PULL, "fresh", 3),
        ],
        "session_calls": [{"session": UNKNOWN_SESSION, "count": 7}],
    }
    assert report(watch, watch.shared, only).status_code == 200
    assert watch.desk.rows("SELECT count(*) FROM hub.github_task_hour") == [(0,)]
    assert watch.desk.rows("SELECT outcome, calls FROM hub.github_call_hour ORDER BY outcome") == [
        ("counted", 7),
        ("fresh", 3),
    ]
    found = admin(watch).browser.get(BREAKDOWN, params={"identity": "installation:31", "hours": "1"})
    assert found.status_code == 200, found.text
    total = found.json()["total"]
    assert (total["tasks"], total["untasked"], total["outcomes"]["counted"]) == ([], 7, 7)


def test_only_platform_admins_read_the_breakdown_and_its_query_is_checked(watch: Watch) -> None:
    query = {"identity": "installation:31"}
    assert watch.world.user().browser.get(BREAKDOWN, params=query).status_code == 403
    reader = admin(watch).browser
    empty = reader.get(BREAKDOWN, params=query).json()
    assert (empty["hours"], empty["top"], empty["by_hour"], empty["total"]["untasked"]) == (24, 10, [], 0)
    for bad in ({}, {"identity": "Bob"}, {**query, "hours": "25"}, {**query, "top": "26"}, {**query, "resource": "X"}):
        refused = reader.get(BREAKDOWN, params=bad, extensions=NO_CONTRACT)
        assert refused.status_code == 400, (bad, refused.text)


def test_a_breakdown_outside_the_contract_is_refused(watch: Watch) -> None:
    client = watch.fleet.client(watch.shared)
    base = item(watch, 100)
    for bad in (
        {**base, "calls": [call("Bad Kind", COMMENT, "counted", 1)]},
        {**base, "calls": [call("keeper", "GET no-slash", "counted", 1)]},
        {**base, "calls": [call("keeper", PULL, "guessed", 1)]},
        {**base, "calls": [call("keeper", PULL, "counted", 0)]},
        {**base, "calls": [call("keeper", PULL, "counted", 1)] * 401},
        {**base, "session_calls": [{"session": "not-a-session", "count": 1}]},
    ):
        refused = client.post(PATH, json={"budgets": [bad]}, extensions=NO_CONTRACT)
        assert refused.status_code == 400, refused.text
    # the bounds hold for the whole report (Review 2 of 4ac0b44): 2 x 201 labels, 2 x 101 session counts
    two = [
        {**item(watch, 100, identity=f"installation:{n}"), "calls": [call("keeper", PULL, "counted", 1)] * 201}
        for n in (1, 2)
    ]
    assert client.post(PATH, json={"budgets": two}, extensions=NO_CONTRACT).status_code == 400
    session = watch.session(watch.shared, watch.mine.default_wg)[1]
    counts = [{"session": session, "count": 1}] * 101
    two = [{**item(watch, 100, identity=f"installation:{n}"), "session_calls": counts} for n in (1, 2)]
    assert client.post(PATH, json={"budgets": two}, extensions=NO_CONTRACT).status_code == 400
    assert watch.desk.rows("SELECT count(*) FROM hub.github_call_hour") == [(0,)]
