"""U-HUB ADR-1914 addendum: the GitHub requests of a credential by caller, endpoint, outcome and task, per hour.

An executor's report carries, per budget, its requests by type of work, endpoint and outcome and the counted ones per
session; the hub adds them up per hour, maps each session to its task and answers the breakdown of one credential to
platform admins: the top endpoints, callers and tasks per hour and over the window, the counted requests of no task,
the share of background work and what the response cache saved. The hub tells the executor that it takes them
(`breakdown: true`). Red on the old state: the report had no such fields and the hub no such tables or route.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest

from agent_hub import github_calls
from agent_hub.github_budgets import breakdown, hub_meter, jobs
from agent_hub.http import timing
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


class _Counted:
    """A connection that keeps the text of every statement it runs."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, statement: str, params: Any = None) -> Any:
        self.statements.append(statement)
        return self.connection.execute(statement, params)


def test_the_breakdown_reads_the_call_rows_once_and_ranks_per_hour_and_over_the_window(watch: Watch) -> None:
    """V63 (release suites run 51277376431): `breakdown.read` reads `hub.github_call_hour` in one statement
    (`breakdown.CALL_ROWS`) and still answers the outcomes per hour and the top endpoints and callers per hour and over
    the window, ties broken by all requests. Red before: five statements read the same rows."""
    now = watch.now()
    end = now.replace(minute=0, second=0, microsecond=0)
    before = end - timedelta(hours=1)
    for hour, kind, endpoint, outcome, calls in (
        (before, "keeper", PULL, "counted", 5),
        (before, "keeper", PULL, "fresh", 9),
        (before, "github.get_checks", CHECKS, "counted", 5),
        (end, "github.comment", COMMENT, "counted", 7),
        (end, "keeper", PULL, "counted", 2),
    ):
        watch.desk.execute(
            "INSERT INTO hub.github_call_hour (identity, resource, hour, kind, endpoint, outcome, calls)"
            " VALUES ('installation:31', 'core', %s, %s, %s, %s, %s)",
            hour,
            kind,
            endpoint,
            outcome,
            calls,
        )
    with watch.hub.pool.connection() as connection:
        counted = _Counted(connection)
        found = breakdown.read(counted, "installation:31", "core", now=now, hours=2, top=1)
    assert sum("hub.github_call_hour" in statement for statement in counted.statements) == 1
    assert [hour for hour, _part in found.hours] == [before, end]
    first, last = found.hours[0][1], found.hours[1][1]
    assert (first.outcomes["counted"], first.outcomes["fresh"], last.outcomes["counted"]) == (10, 9, 9)
    # a tie of counted requests goes to the one with more requests in all
    assert (first.endpoints, first.callers) == ([breakdown.Ranked(PULL, 5, 14)], [breakdown.Ranked("keeper", 5, 14)])
    assert (last.endpoints, last.callers) == (
        [breakdown.Ranked(COMMENT, 7, 7)],
        [breakdown.Ranked("github.comment", 7, 7)],
    )
    assert (found.total.outcomes["counted"], found.total.outcomes["fresh"]) == (19, 9)
    assert found.total.endpoints == [breakdown.Ranked(PULL, 7, 16)]
    assert found.total.callers == [breakdown.Ranked("keeper", 7, 16)]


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


HUB = "installation:31"
HUB_HEAD = "a" * 40


def hub_request(calls: github_calls.Calls, path: str, status: str = "ok", *, identity: str | None = HUB) -> None:
    request = httpx.Request("GET", f"https://api.github.test{path}", extensions=github_calls.identified(identity))
    calls.count(github_calls.READER, request, status)


def test_the_hub_s_own_requests_are_kept_by_caller_and_endpoint_beside_the_executors(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gap G3 of ADR-1914: the job of the hub's meter adds what the hub's counter saw since its last pass to
    `hub.github_call_hour`, once per request, with callers that begin with `hub.`; a refused or unanswered request and
    one without a named credential are left out. Red before: only an executor's report filled the table."""
    _hour(watch, 0)
    executor = {**item(watch, 5000), "calls": [call("keeper", CHECKS, "counted", 2)]}
    assert report(watch, watch.shared, executor).status_code == 200
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    monkeypatch.setattr(github_calls, "caller", lambda: "job pulls.read")
    runs = f"/repos/o/n/commits/{HUB_HEAD}/check-runs"
    for status in ("ok", "not_modified", "not_modified", "rate_limited", "timeout"):
        hub_request(calls, runs, status)
    hub_request(calls, runs, identity=None)
    assert jobs.flush_hub_meter(watch.hub, meter) == 1
    assert jobs.flush_hub_meter(watch.hub, meter) == 0  # nothing new
    hub_request(calls, runs, "not_found")
    assert jobs.flush_hub_meter(watch.hub, meter) == 1
    rows = watch.desk.rows("SELECT kind, endpoint, outcome, calls FROM hub.github_call_hour ORDER BY kind, outcome")
    assert rows == [
        ("hub.pulls.read", CHECKS, "counted", 2),
        ("hub.pulls.read", CHECKS, "not_modified", 2),
        ("keeper", CHECKS, "counted", 2),
    ]
    shown = admin(watch).browser.get(BREAKDOWN, params={"identity": HUB}).json()["total"]
    assert {"kind": "hub.pulls.read", "counted": 2, "total": 4} in shown["callers"]


def test_a_failed_pass_keeps_the_hub_s_breakdown_for_the_next_one() -> None:
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    hub_request(calls, "/repos/o/n")
    meter.restore(meter.drain())
    hub_request(calls, "/repos/o/n")
    [taken] = meter.drain()
    assert taken.calls == (("hub.none", "GET /repos/{r}", "counted", 2),)


def test_the_app_s_own_requests_count_under_core() -> None:
    now = {
        ("app:1", "app", "hub.none", "GET /app", "counted"): 2,
        ("app:1", "core", "hub.none", "GET /app", "counted"): 1,
    }
    assert hub_meter.told_calls(now, {}) == ({("app:1", "core"): (("hub.none", "GET /app", "counted", 3),)}, now)


def test_a_pass_writes_the_most_requested_rows_and_leaves_the_rest_to_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hub_meter, "CALLS_PER_PASS", 1)
    calls = github_calls.Calls()
    meter = hub_meter.Meter(calls)
    for path in ("/repos/o/n", "/repos/o/n/pulls", "/repos/o/n/pulls"):
        hub_request(calls, path)
    passes = [[item.calls for item in meter.drain()] for _ in range(3)]
    pulls, repo = ("hub.none", "GET /repos/{r}/pulls", "counted", 2), ("hub.none", "GET /repos/{r}", "counted", 1)
    assert passes == [[(pulls,)], [(repo,)], []]


@pytest.mark.parametrize(
    ("caller", "kind"),
    [
        ("job pulls.read", "hub.pulls.read"),
        ("job pulls.ready.changed", "hub.pulls.ready.changed"),
        ("signal task", "hub.signal.task"),
        ("request GET /v1/x/{id}", "hub.request"),
        ("none", "hub.none"),
        ("task Some-Name", "hub.task.some_name"),
        ("job " + "a" * 100, "hub." + "a" * 60),
    ],
)
def test_the_type_of_a_caller_of_the_hub(caller: str, kind: str) -> None:
    assert github_calls.kind_of(caller) == kind


def test_every_kind_of_work_of_the_hub_has_a_type_the_table_takes(watch: Watch) -> None:
    kinds = [github_calls.kind_of(f"{kind} some.name") for kind in timing.OWNER_KINDS]
    checked = "SELECT bool_and(k ~ '^[a-z][a-z0-9_.]{0,63}$') FROM unnest(%s::text[]) AS k"
    assert watch.desk.rows(checked, kinds) == [(True,)]
