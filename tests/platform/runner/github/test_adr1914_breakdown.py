"""U-RUNNER ADR-1914 addendum: the executor reports each budget's requests by caller, endpoint and outcome and the
counted ones per session, once the hub took them.

The client counts every request on the budget of its identity and resource (`quota.Budget.tally`) besides the daemon's
meter; a report carries them only after an answer that named `breakdown: true` (an older hub refuses unknown fields),
in the order counted and in the contract's form, and before that every collect drops them, so the first report with them
names only its own interval; a report the hub did not take gives them back. Red on the old state: the meter counted
them per daemon only, without identity, for the local textfile.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from agent_runner.github import budgets, quota
from agent_runner.github.client import GitHubClient, RateGate

from .test_adr1051_report import (
    NOW,
    SESSION,
    Hub,
    context,
    gate,
    runtime,  # noqa: F401 - the autouse fixture: the hub of `context` serves the report
    seen,
)

OTHER_SESSION = "01930099-0000-7000-8000-0000000000b2"
THIRD_SESSION = "01930099-0000-7000-8000-0000000000c3"


def _tally(
    budget: quota.Budget, kind: str, session: str | None, endpoint: str, outcome: str, *, times: int = 1
) -> None:
    token = quota.CALLER.set((kind, session))
    try:
        for _ in range(times):
            budget.tally(endpoint, outcome)
    finally:
        quota.CALLER.reset(token)


def test_a_budget_counts_by_caller_endpoint_and_outcome_and_counted_per_session() -> None:
    budget = quota.Budget()
    _tally(budget, "github.comment", SESSION, "POST /repos/{r}/issues/*/comments", "counted", times=2)
    _tally(budget, "keeper", None, "GET /repos/{r}/pulls/*", "not_modified")
    _tally(budget, "github.get_checks", SESSION, "GET /repos/{r}/commits/*/check-runs", "fresh")
    assert budget.calls == {
        ("github.comment", "POST /repos/{r}/issues/*/comments", "counted"): 2,
        ("keeper", "GET /repos/{r}/pulls/*", "not_modified"): 1,
        ("github.get_checks", "GET /repos/{r}/commits/*/check-runs", "fresh"): 1,
    }
    assert budget.session_calls == {SESSION: 2}  # only what asked GitHub counts for the session
    calls, sessions = budget.drained_calls()
    assert (len(calls), sessions) == (3, {SESSION: 2})
    assert (budget.calls, budget.session_calls) == ({}, {})


def test_a_new_session_beyond_the_kept_ones_gets_no_count_but_its_calls_do(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Budget.tally` keeps the counted requests of at most `SESSIONS_KEPT` sessions per report: a further session gets
    no entry, a session it keeps still adds, and the requests by type, endpoint and outcome count every one."""
    monkeypatch.setattr(quota, "SESSIONS_KEPT", 2)
    budget = quota.Budget()
    endpoint = "GET /repos/{r}/pulls/*"
    _tally(budget, "github.get_pull_request", SESSION, endpoint, "counted")
    _tally(budget, "github.get_pull_request", OTHER_SESSION, endpoint, "counted")
    _tally(budget, "github.get_pull_request", THIRD_SESSION, endpoint, "counted", times=2)  # beyond the cap
    _tally(budget, "github.get_pull_request", SESSION, endpoint, "counted")  # a kept session still adds
    assert budget.session_calls == {SESSION: 2, OTHER_SESSION: 1}
    assert budget.calls == {("github.get_pull_request", endpoint, "counted"): 5}


def test_the_client_counts_on_the_budget_of_its_identity() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        headers = {"x-ratelimit-limit": "6750", "x-ratelimit-remaining": "6000", "x-ratelimit-reset": "4000"}
        headers["x-ratelimit-resource"] = "core"
        return httpx.Response(200, json={"id": 1}, headers=headers)

    rate = RateGate()
    client = GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token="t",
        wall=lambda: NOW,
        sleep=asyncio.sleep,
        gate=rate,
        transport=httpx.MockTransport(answer),
    )

    async def run() -> None:
        token = quota.CALLER.set(("github.get_issue", SESSION))
        try:
            await client.request("GET", "/repos/o/r/issues/5")
        finally:
            quota.CALLER.reset(token)
            await client.aclose()

    asyncio.run(run())
    assert rate.budget("core").calls == {("github.get_issue", "GET /repos/{r}/issues/*", "counted"): 1}
    assert rate.budget("core").session_calls == {SESSION: 1}
    assert client.meter.calls == {("github.get_issue", "GET /repos/{r}/issues/*", "counted"): 1}


def test_a_report_carries_the_breakdown_only_once_the_hub_took_it() -> None:
    hub = Hub()
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    _tally(budget, "github.comment", SESSION, "POST /repos/{r}/issues/*/comments", "counted", times=3)
    _tally(budget, "outcomes", OTHER_SESSION, "GET /repos/{r}/pulls/*", "counted")
    _tally(budget, "other", None, "GET /bad path", "counted")  # outside the contract's form: left out
    items, _taken = budgets.collect(ctx.github_settings.gates)
    assert "calls" not in items[0]
    assert "session_calls" not in items[0]
    # dropped, not kept (review finding 3): the first report with the breakdown carries only its own interval, never
    # everything since the process started - red before, when a hub without `breakdown: true` let them pile up
    assert (budget.calls, budget.session_calls) == ({}, {})
    _tally(budget, "github.comment", SESSION, "POST /repos/{r}/issues/*/comments", "counted", times=3)
    _tally(budget, "outcomes", OTHER_SESSION, "GET /repos/{r}/pulls/*", "counted")
    items, taken = budgets.collect(ctx.github_settings.gates, breakdown=True)
    assert items[0]["calls"] == [
        {"kind": "github.comment", "endpoint": "POST /repos/{r}/issues/*/comments", "outcome": "counted", "count": 3},
        {"kind": "outcomes", "endpoint": "GET /repos/{r}/pulls/*", "outcome": "counted", "count": 1},
    ]
    assert items[0]["session_calls"] == [{"session": SESSION, "count": 3}, {"session": OTHER_SESSION, "count": 1}]
    assert budget.calls == {}
    budgets.give_back(taken)  # a report the hub did not take
    assert budget.calls[("github.comment", "POST /repos/{r}/issues/*/comments", "counted")] == 3
    assert budget.session_calls == {SESSION: 3, OTHER_SESSION: 1}


def test_a_report_cuts_at_the_hub_s_bounds_and_carries_the_rest_without_ranking() -> None:
    """Review 2 of 4ac0b44: the hub writes a report's breakdown in one statement, so a report carries at most
    `MAX_CALLS` labels and `MAX_SESSION_CALLS` session counts in all its budgets together. The device ranks nothing
    (E-76, ADR-820): the first ones in the report's order go, whatever their counts, and the rest stays on its budget
    for the next report - red before, when the device kept the largest and dropped the others."""
    hub = Hub()
    ctx = context(hub)
    first = seen(gate(ctx).budget("core"))
    second = seen(gate(ctx).budget("graphql"))
    for number in range(300):
        _tally(first, "keeper", None, f"GET /repos/{{r}}/a{number}", "counted", times=1)
        _tally(second, "keeper", None, f"GET /repos/{{r}}/b{number}", "counted", times=2)
    items, taken = budgets.collect(ctx.github_settings.gates, breakdown=True)
    lengths = [len(item["calls"]) for item in items]
    assert sum(lengths) == budgets.MAX_CALLS == 400
    assert lengths == [300, 100]  # the order of the report, not the larger counts of the second budget
    assert [call["endpoint"] for call in items[1]["calls"]] == [f"GET /repos/{{r}}/b{n}" for n in range(100)]
    assert first.calls == {}
    assert second.calls == {("keeper", f"GET /repos/{{r}}/b{n}", "counted"): 2 for n in range(100, 300)}
    assert len(taken[1].calls) == 100  # a report the hub does not take gives back only what it carried
    items, _taken = budgets.collect(ctx.github_settings.gates, breakdown=True)
    assert [len(item["calls"]) for item in items] == [0, 200]  # the next report carries the rest
    assert second.calls == {}


def test_the_daemon_sends_the_breakdown_after_an_answer_that_names_it() -> None:
    hub = Hub()
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    _tally(budget, "github.comment", SESSION, "POST /repos/{r}/issues/*/comments", "counted", times=50)
    hub.answer = {"budgets": [], "valid_for": 60, "next": 10}
    asyncio.run(budgets.report(ctx))
    assert "calls" not in hub.reports[-1]["budgets"][0]
    hub.answer = {"budgets": [], "valid_for": 60, "next": 10, "breakdown": True}
    asyncio.run(budgets.report(ctx))
    assert "calls" not in hub.reports[-1]["budgets"][0]  # this answer names it: the next report carries it
    _tally(budget, "github.comment", SESSION, "POST /repos/{r}/issues/*/comments", "counted")
    asyncio.run(budgets.report(ctx))
    sent: Any = hub.reports[-1]["budgets"][0]
    assert [(call["kind"], call["count"]) for call in sent["calls"]] == [("github.comment", 1)]
    assert sent["session_calls"] == [{"session": SESSION, "count": 1}]
