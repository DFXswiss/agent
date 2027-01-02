"""U-RUN-github ADR-1051: the executor's budgets to the hub and the hub's shared view back (`github.budgets`).

Red on the old state: no executor told the hub its budgets, none went by a view across the executors, and a step a
person waited for raised no alarm. A hub out of reach or refusing never blocks anything and loses no count.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Mapping
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import budgets, events, quota
from agent_runner.github.client import GitHubClient, GitHubError, GitHubSettings, RateGate
from agent_runner.sync.http import HubRefusal, HubTransportError

SESSION = "01930099-0000-7000-8000-0000000000a1"
NOW = 1000.0


class Conn:
    @asynccontextmanager
    async def transaction(self) -> Any:
        yield self


class Pool:
    def __init__(self, broken: bool = False) -> None:
        self.broken = broken

    @asynccontextmanager
    async def connection(self) -> Any:
        if self.broken:
            raise OSError("store down")
        yield Conn()


class Hub:
    """The hub's device route as the executor sees it: the reports it got, its next answer or refusal."""

    def __init__(self) -> None:
        self.reports: list[Mapping[str, Any]] = []
        self.answer: Mapping[str, Any] | Exception = {"budgets": [], "valid_for": 60, "next": 10}
        self.audits: list[Mapping[str, Any]] = []

    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        assert (method, target) == ("POST", budgets.TARGET)
        self.reports.append(body)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def enqueue(self, _conn: Any, kind: str, body: Mapping[str, Any]) -> int:
        assert kind == "audit"
        self.audits.append(body)
        return 1


def context(hub: Hub | None, *, broken: bool = False) -> Any:
    settings = GitHubSettings(
        api_url="https://api.example", web_url="https://example", client_id=None, wall=lambda: NOW, sleep=asyncio.sleep
    )
    made = SimpleNamespace(
        log=io.StringIO(), pool=Pool(broken), stopping=asyncio.Event(), github_settings=settings, hub=hub
    )
    return made


@pytest.fixture(autouse=True)
def runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    def found(ctx: Any) -> Any:
        hub = ctx.hub
        return None if hub is None else SimpleNamespace(client=hub, enqueue=hub.enqueue)

    monkeypatch.setattr(budgets, "runtime", found)


def gate(ctx: Any, key: str = "installation:31") -> RateGate:
    settings: GitHubSettings = ctx.github_settings
    return settings.gate(key)


def seen(budget: quota.Budget, remaining: int = 4000, *, reset: float = 3600.0) -> quota.Budget:
    budget.limit, budget.remaining, budget.reset, budget.seen = 6750, remaining, reset, 990.0
    return budget


def answer(identity: str = "installation:31", **fields: Any) -> dict[str, Any]:
    entry = {
        "identity": identity,
        "resource": "core",
        "limit": 6750,
        "remaining": 3000,
        "reset": 3600,
        "sessions": 4,
        "floors": {"read": 1500, "background": 4000},
        "following": {"read": 3000, "background": 6000},
        "low": False,
        **fields,
    }
    return {"budgets": [entry], "valid_for": 60, "next": 5}


def test_an_identity_is_named_by_number_or_by_a_digest() -> None:
    assert budgets.identity_of("installation:31") == "installation:31"
    assert budgets.identity_of("account:7") == "account:7"
    assert budgets.identity_of("app:9") == "app:9"
    hidden = budgets.identity_of("label:Alice's token")
    assert hidden.startswith("key:")
    assert len(hidden) == 36
    assert "Alice" not in hidden
    assert budgets.identity_of("account:x") != "account:x"


def test_a_report_names_every_budget_github_named_and_what_was_counted() -> None:
    ctx = context(Hub())
    budget = seen(gate(ctx).budget("core"))
    budget.spend("github.comment", SESSION, "write")
    budget.spend("github.get_checks", "not-a-uuid", "read")
    budget.waited("read", 12.6)
    gate(ctx).budget("graphql")  # GitHub named nothing of it: not reported
    items, taken = budgets.collect(ctx.github_settings.gates)
    assert items == [
        {
            "identity": "installation:31",
            "resource": "core",
            "limit": 6750,
            "remaining": 4000,
            "reset": 3600,
            "seen": 990,
            "counted": {"write": 1, "read": 1, "background": 0},
            "held": {"write": 0, "read": 1, "background": 0},
            "longest": {"write": 0, "read": 12, "background": 0},
            "sessions": [],  # a session that only wrote shares no reads (`quota.Budget.spend`)
        }
    ]
    assert [(item.key, item.resource) for item in taken] == [("installation:31", "core")]
    budget.spend("github.get_checks", SESSION, "read")
    assert budgets.collect(ctx.github_settings.gates)[0][0]["sessions"] == [SESSION]
    assert budget.drained() == ({}, {}, {})  # taken by the report
    nameless = seen(gate(ctx, "account:8").budget("core"))
    nameless.seen = None
    assert budgets.collect(ctx.github_settings.gates)[0][0]["seen"] == 3600


def test_a_report_takes_at_most_64_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budgets, "MAX_BUDGETS", 2)
    ctx = context(Hub())
    for number in range(3):
        seen(gate(ctx, f"installation:{number}").budget("core"))
    assert len(budgets.collect(ctx.github_settings.gates)[0]) == 2


def test_the_answer_is_kept_and_the_scheduler_goes_by_it() -> None:
    hub = Hub()
    hub.answer = answer(remaining=900)
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    assert asyncio.run(budgets.report(ctx)) == 5.0
    assert budget.shared is not None
    assert (budget.shared.remaining, budget.shared.sessions, budget.shared.until) == (900, 4, NOW + 60)
    assert budget.shared.floors == {"read": 1500, "background": 4000}
    assert budget.shared.following == {"read": 3000, "background": 6000}
    # 900 left, the hub's read floor is 1 500: held until the view runs out, then the next view decides
    assert budget.hold("read", SESSION, NOW) == 60.0
    assert budget.hold("write", SESSION, NOW) is None
    assert ctx.log.getvalue() == ""


def test_the_hub_s_floor_of_the_fair_share_is_kept_and_an_older_hub_s_answer_still_holds() -> None:
    """ADR-1051 addendum of 2026-12-23: the hub names `fair` in its floors; an older hub does not, and an executor
    older than the floor ignores it (it reads `read` and `background`). A `fair` that is no number is left out: the
    fair share then holds as before, the rest of the view is kept."""
    hub = Hub()
    hub.answer = answer(
        floors={"read": 1500, "fair": 2600, "background": 4000},
        following={"read": 3000, "fair": 5000, "background": 6000},
    )
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    asyncio.run(budgets.report(ctx))
    assert budget.shared is not None
    assert budget.shared.floors == {"read": 1500, "fair": 2600, "background": 4000}
    assert budget.shared.following == {"read": 3000, "fair": 5000, "background": 6000}
    found = budget.basis(NOW)
    assert found is not None
    assert found.floors == {"read": 1500.0, "fair": 2600.0, "background": 4000.0}
    for broken in (-1, "2600", None, True):
        hub.answer = answer(floors={"read": 1500, "fair": broken, "background": 4000})
        asyncio.run(budgets.report(ctx))
        assert budget.shared is not None
        assert budget.shared.floors == {"read": 1500, "background": 4000}, broken
        again = budget.basis(NOW)
        assert again is not None
        assert again.floors == {"read": 1500.0, "background": 4000.0}


def test_the_hub_s_floor_of_the_writes_is_kept_and_holds_a_session_s_write() -> None:
    """ADR-1051 addendum of 2027-01-02: the hub names `write`; without it, from an older hub or as no number, a write
    never waits."""
    hub = Hub()
    hub.answer = answer(remaining=299, floors={"write": 300, "read": 1500, "background": 4000})
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    asyncio.run(budgets.report(ctx))
    assert budget.shared is not None
    assert budget.shared.floors == {"read": 1500, "background": 4000, "write": 300}
    assert budget.hold("write", SESSION, NOW) == 60.0  # until the view runs out
    for broken in (-1, "300", None, True):
        hub.answer = answer(remaining=299, floors={"write": broken, "read": 1500, "background": 4000})
        asyncio.run(budgets.report(ctx))
        assert budget.shared is not None
        assert budget.shared.floors == {"read": 1500, "background": 4000}, broken
        assert budget.hold("write", SESSION, NOW) is None


@pytest.mark.parametrize(
    "entry",
    [
        {"identity": "installation:99"},
        {"limit": "6750"},
        {"remaining": -1},
        {"reset": True},
        {"sessions": None},
        {"floors": {"read": 1}},
        {"floors": None},
        {"following": {"read": 1, "background": -2}},
        {"low": "no"},
    ],
)
def test_an_item_of_the_answer_that_breaks_the_form_is_left_out(entry: dict[str, Any]) -> None:
    hub = Hub()
    hub.answer = answer(**entry)
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    asyncio.run(budgets.report(ctx))
    assert budget.shared is None
    assert "answer_partial taken=1 kept=0" in ctx.log.getvalue()


@pytest.mark.parametrize(
    "found",
    [
        {"budgets": [], "next": 7},
        {"budgets": {}, "valid_for": 60},
        {"budgets": ["x"], "valid_for": 60, "next": 0},
        {"budgets": [], "valid_for": 60, "next": 900},
        {"budgets": answer()["budgets"], "next": 7},  # a view without how long it holds is no view
    ],
)
def test_an_answer_without_its_form_keeps_nothing_and_bounds_the_period(found: dict[str, Any]) -> None:
    hub = Hub()
    hub.answer = found
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    period = asyncio.run(budgets.report(ctx))
    assert budget.shared is None
    assert 1.0 <= period <= 300.0
    expected = {7: 7.0, 0: 1.0, 900: 300.0}.get(found.get("next"), budgets.PERIOD_S)  # type: ignore[arg-type]
    assert period == expected


@pytest.mark.parametrize(
    ("failure", "line"),
    [
        (HubRefusal(403, "forbidden"), "report_refused status=403"),
        (HubTransportError("hub_unreachable"), "report_failed"),
    ],
)
def test_a_hub_out_of_reach_or_refusing_loses_no_count_and_blocks_nothing(failure: Exception, line: str) -> None:
    hub = Hub()
    hub.answer = failure
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    budget.spend("github.comment", SESSION, "write")
    budget.waited("write", 3.0)
    budget.waited("write", 1.0)
    assert asyncio.run(budgets.report(ctx)) == budgets.PERIOD_S
    assert line in ctx.log.getvalue()
    budget.waited("write", 2.0)
    assert budget.drained() == ({"write": 1}, {"write": 3}, {"write": 3.0})  # given back, the next report carries them
    assert budget.shared is None
    assert budget.hold("read", SESSION, NOW) is None  # the daemon's own word: 4 000 of 6 750


@pytest.mark.parametrize(
    "failure",
    [
        HubTransportError("hub_unreachable", cause="DeadlineExceeded", sent=True),
        HubTransportError("hub_unreachable", cause="ReadError", sent=True),
        HubTransportError("response_signature_invalid", status=200),
        HubTransportError("response_invalid", status=200),
    ],
)
def test_a_report_that_went_out_without_an_answer_is_not_counted_twice(failure: HubTransportError) -> None:
    """The hub adds every report's counts to its minutes (`agent_hub.github_budgets.store.record`). Red on the old
    state: a report the hub had counted but whose answer was lost gave its counts back, and the next report carried
    them again - the hub counted the write twice, and the write reserve grew with it."""
    hub = Hub()
    hub.answer = failure
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    budget.spend("github.comment", SESSION, "write")
    assert asyncio.run(budgets.report(ctx)) == budgets.PERIOD_S
    hub.answer = answer()
    asyncio.run(budgets.report(ctx))
    assert [report["budgets"][0]["counted"]["write"] for report in hub.reports] == [1, 0]  # before: [1, 1]
    assert f"report_unconfirmed reason={failure.reason}" in ctx.log.getvalue()


def test_a_report_that_never_went_out_gives_its_counts_back() -> None:
    hub = Hub()
    hub.answer = HubTransportError("hub_unreachable", cause="ConnectError", sent=False)
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    budget.spend("github.comment", SESSION, "write")
    asyncio.run(budgets.report(ctx))
    hub.answer = answer()
    asyncio.run(budgets.report(ctx))
    assert [report["budgets"][0]["counted"]["write"] for report in hub.reports] == [1, 1]  # the hub counted the second


def test_a_hub_that_refuses_the_device_is_not_asked_again_for_the_event_feed_s_back_off() -> None:
    """Review 2: a `403` (an organization's own device) stops the reports for `events.REFUSED_S`, as the event feed's
    `403` does; the counts wait in the budget meanwhile. Any other refusal is asked again at the next period."""
    clock = [NOW]
    hub = Hub()
    hub.answer = HubRefusal(403, "forbidden")
    ctx = context(hub)
    ctx.github_settings.wall = lambda: clock[0]
    budget = seen(gate(ctx).budget("core"))
    budget.spend("github.comment", SESSION, "write")
    assert asyncio.run(budgets.report(ctx)) == budgets.PERIOD_S
    hub.answer = answer()
    clock[0] += events.REFUSED_S - 1
    assert asyncio.run(budgets.exchange(ctx, {"budgets": [], "apps": [], "owners": []})) is None
    assert asyncio.run(budgets.report(ctx)) == budgets.PERIOD_S
    assert len(hub.reports) == 1  # not asked again within the back-off
    assert budget.counted == {"write": 1}  # carried by the next report
    clock[0] += 1
    assert asyncio.run(budgets.report(ctx)) == 5
    assert len(hub.reports) == 2
    assert hub.reports[1]["budgets"][0]["counted"]["write"] == 1
    hub.answer = HubRefusal(503, "unavailable")
    asyncio.run(budgets.report(ctx))
    hub.answer = answer()
    asyncio.run(budgets.report(ctx))
    assert len(hub.reports) == 4  # a refusal other than 403 is asked again at once


def test_a_hold_shorter_than_a_second_is_given_back_as_it_was() -> None:
    hub = Hub()
    hub.answer = HubTransportError("hub_unreachable")
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    budget.waited("read", 0.4)
    asyncio.run(budgets.report(ctx))
    assert budget.drained() == ({}, {"read": 1}, {"read": 0.4})


def test_the_alarms_raised_are_named_and_a_new_hour_raises_the_app_s_again() -> None:
    hub = Hub()
    ctx = context(hub)
    sync = SimpleNamespace(client=hub, enqueue=hub.enqueue)
    held = {"identity": "installation:31", "resource": "core", "reset": 3600, "held": {"read": 1}, "longest": {}}
    body = {"budgets": [held]}  # a hold without its seconds alarms with 0
    found = webhooks(
        budgets=answer(remaining=0, limit=0, low=True)["budgets"],  # a budget without a limit is 0 % left
        apps=[{"slug": "dfx-agent", "missing": ["push"]}],
    )
    raised = asyncio.run(budgets.alarm(ctx, sync, body, found, 7199.0))
    assert raised == [
        "github_person_held installation:31.core",
        "github_budget_low installation:31.core",
        "github_app_events dfx-agent",
    ]
    assert [audit["detail"]["value"] for audit in hub.audits] == [0, 0, 1]
    assert asyncio.run(budgets.alarm(ctx, sync, {"budgets": []}, found, 7200.0)) == ["github_app_events dfx-agent"]


def test_nothing_to_report_and_no_hub_send_nothing() -> None:
    hub = Hub()
    assert asyncio.run(budgets.report(context(hub))) == budgets.PERIOD_S
    assert hub.reports == []
    unenrolled = context(None)
    seen(gate(unenrolled).budget("core"))
    assert asyncio.run(budgets.report(unenrolled)) == budgets.PERIOD_S


def test_a_held_step_a_person_waits_for_raises_the_alarm_once_per_window() -> None:
    hub = Hub()
    hub.answer = answer()
    ctx = context(hub)
    budget = seen(gate(ctx).budget("core"))
    budget.waited("background", 900.0)
    asyncio.run(budgets.report(ctx))
    assert hub.audits == []  # background work waited: no person did
    budget.waited("write", 171.7)
    budget.waited("read", 30.0)
    asyncio.run(budgets.report(ctx))
    assert hub.audits == [
        {
            "action": "runner.alert",
            "result": "failed",
            "target_kind": "github_budget",
            "target_id": "installation:31.core",
            "detail": {"alert": "github_person_held", "value": 171},
        }
    ]
    assert "runner.alert github_person_held identity=installation:31 resource=core lanes=write,read seconds=171" in (
        ctx.log.getvalue()
    )
    budget.waited("read", 50.0)
    asyncio.run(budgets.report(ctx))
    assert len(hub.audits) == 1  # once per window
    seen(budget, reset=7200.0)
    budget.waited("read", 5.0)
    asyncio.run(budgets.report(ctx))
    assert [audit["detail"] for audit in hub.audits] == [
        {"alert": "github_person_held", "value": 171},
        {"alert": "github_person_held", "value": 5},
    ]


GRAPHQL_FLOORS = {"read": 1500, "background": 4000}


def refusing(ctx: Any, refusal: str) -> GitHubClient:
    """A client of `installation:31` whose `graphql` budget refuses a read: by the scheduler below the hub's read floor,
    by the rate gate closed beyond `RATE_WAIT_MAX_S`, or by GitHub's own `403` for the used-up budget."""
    budget = seen(gate(ctx).budget("graphql"))
    if refusal == "scheduler":
        budget.shared = quota.Shared(
            limit=6750,
            remaining=1000,  # below the hub's read floor of 1 500
            reset=3600.0,
            sessions=1,
            floors=GRAPHQL_FLOORS,
            low=False,
            until=NOW + 60,
            following=GRAPHQL_FLOORS,
        )
    elif refusal == "gate":
        budget.blocked_until = NOW + 2400

    async def answer_of(_request: httpx.Request) -> httpx.Response:
        headers = {
            "x-ratelimit-resource": "graphql",
            "x-ratelimit-limit": "6750",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": str(int(NOW + 2400)),
        }
        return httpx.Response(403, json={"message": "API rate limit exceeded"}, headers=headers)

    async def no_sleep(_seconds: float) -> None:
        raise AssertionError("a query with a REST fallback never waits")

    return GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token="double-token",  # not a secret: the mock answers every token alike
        wall=lambda: NOW,
        sleep=no_sleep,
        gate=gate(ctx),
        transport=httpx.MockTransport(answer_of),
    )


@pytest.mark.parametrize("refusal", ["scheduler", "gate", "github"])
def test_a_query_with_a_rest_fallback_that_fails_at_once_is_no_hold_and_alarms_nobody(refusal: str) -> None:
    """Review 1 of the merge with #1052: a `graphql_try` refused for its budget - by the scheduler (the hub's read
    floor), the rate gate or GitHub - fails at once and its caller reads with REST now: nobody waited, so it counts no
    hold of its lane, the report names none and no `github_person_held` alarm is raised (ADR-1051 section 5)."""
    hub = Hub()
    hub.answer = answer()
    ctx = context(hub)
    client = refusing(ctx, refusal)

    async def main() -> None:
        async with client:
            with pytest.raises(GitHubError, match="rate_limited"):
                await client.graphql_try("query Q { x }", {})

    asyncio.run(main())
    budget = gate(ctx).budget("graphql")
    assert (budget.held, budget.longest) == ({}, {})
    asyncio.run(budgets.report(ctx))
    (item,) = [item for item in hub.reports[0]["budgets"] if item["resource"] == "graphql"]
    assert set(item["held"].values()) == {0}
    assert set(item["longest"].values()) == {0}
    assert hub.audits == []
    assert "github_person_held" not in ctx.log.getvalue()


def background_client(ctx: Any, status: int, remaining: int = 4000) -> tuple[GitHubClient, list[str]]:
    """A client of `installation:31` whose `graphql` budget has `remaining` of 6 750 left and whose GitHub answers
    every query with `status`: `200` and an empty repository, or `403` with the budget used up for 2 400 s."""
    seen(gate(ctx).budget("graphql"), remaining)
    sent: list[str] = []

    async def answer_of(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        if status == 200:
            return httpx.Response(200, json={"data": {"repository": {}}})
        headers = {
            "x-ratelimit-resource": "graphql",
            "x-ratelimit-limit": "6750",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": str(int(NOW + 2400)),
        }
        return httpx.Response(403, json={"message": "API rate limit exceeded"}, headers=headers)

    async def no_sleep(_seconds: float) -> None:
        raise AssertionError("background work at a used-up budget is held, not waited for here")

    made = GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token="double-token",  # not a secret: the mock answers every token alike
        wall=lambda: NOW,
        sleep=no_sleep,
        gate=gate(ctx),
        transport=httpx.MockTransport(answer_of),
    )
    return made, sent


@pytest.mark.parametrize("case", ["counted", "floor", "github"])
def test_background_graphql_queries_are_background_work_and_alarm_nobody(case: str) -> None:
    """A GraphQL read of a type of work of `quota.BACKGROUND_KINDS` (the branch keeper's, `keeper`) on the shared
    budget is background work - counted in the background lane, held below the background floor (40 %, while reads
    still go above 15 %), and a hold of it, the scheduler's or GitHub's own, raises no `github_person_held` alarm:
    nobody waits for it."""
    hub = Hub()
    hub.answer = answer()
    ctx = context(hub)
    status, remaining = {"counted": (200, 4000), "floor": (200, 2000), "github": (403, 4000)}[case]
    client, sent = background_client(ctx, status, remaining)

    async def query() -> Any:
        caller = quota.CALLER.set(("keeper", None))
        try:
            return await client.graphql_read("query RepoFacts { x }", {})
        finally:
            quota.CALLER.reset(caller)

    async def main() -> None:
        async with client:
            if case == "counted":
                assert await query() == ({"repository": {}}, [])
            else:
                with pytest.raises(GitHubError, match="rate_limited"):
                    await query()

    asyncio.run(main())
    budget = gate(ctx).budget("graphql")
    if case == "counted":
        assert (budget.counted, budget.held) == ({"background": 1}, {})
    else:
        assert budget.held == {"background": 1}
        assert sent == ([] if case == "floor" else ["POST"])  # held before it was sent; GitHub refused it once
        assert budget.hold("read", SESSION, NOW) is None or case == "github"  # a read still goes above its floor
    asyncio.run(budgets.report(ctx))
    assert hub.audits == []
    assert "github_person_held" not in ctx.log.getvalue()


def test_the_hub_s_low_alarm_is_raised_once_per_window() -> None:
    hub = Hub()
    hub.answer = answer(remaining=1350, low=True)
    ctx = context(hub)
    seen(gate(ctx).budget("core"))
    asyncio.run(budgets.report(ctx))
    asyncio.run(budgets.report(ctx))
    assert [audit["detail"] for audit in hub.audits] == [{"alert": "github_budget_low", "value": 20}]
    assert "runner.alert github_budget_low identity=installation:31 resource=core remaining=1350 limit=6750" in (
        ctx.log.getvalue()
    )
    hub.answer = answer(remaining=0, limit=1, low=True, reset=7200)
    seen(gate(ctx).budget("core"), reset=7200.0)
    asyncio.run(budgets.report(ctx))
    assert hub.audits[-1]["detail"] == {"alert": "github_budget_low", "value": 0}
    hub.answer = answer(remaining=1, limit=1, low=True, reset=10800)  # the value is the hub's share, in percent
    seen(gate(ctx).budget("core"), reset=10800.0)
    asyncio.run(budgets.report(ctx))
    assert hub.audits[-1]["detail"] == {"alert": "github_budget_low", "value": 100}


def test_an_alarm_the_store_cannot_take_is_logged() -> None:
    hub = Hub()
    hub.answer = answer(low=True)
    ctx = context(hub, broken=True)
    seen(gate(ctx).budget("core"))
    asyncio.run(budgets.report(ctx))
    assert "runner.alert github_budget_low_unrecorded error=OSError" in ctx.log.getvalue()


def test_the_daemon_task_reports_until_it_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context(Hub())
    periods: list[float] = []
    calls = 0

    async def report(_ctx: Any) -> float:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("boom")
        if calls == 3:
            ctx.stopping.set()
        return 0.0

    async def until(_ctx: Any, _event: asyncio.Event, seconds: float) -> bool:
        periods.append(seconds)
        return False

    monkeypatch.setattr(budgets, "report", report)
    monkeypatch.setattr(events, "until", until)
    asyncio.run(budgets.run(ctx))
    assert calls == 3
    assert periods == [0.0, budgets.PERIOD_S, 0.0]
    assert "report_crashed error=RuntimeError" in ctx.log.getvalue()
    assert budgets.reporter_for(ctx) is budgets.reporter_for(ctx)


# -- the webhook alarms (2026-12-10: the DFX App's webhook lost its events and nothing noticed) ----------------------


def webhooks(**fields: Any) -> dict[str, Any]:
    return {"budgets": [], "apps": [], "owners": [], "valid_for": 60, "next": 10, **fields}


def test_an_app_without_every_routed_event_and_a_silent_hook_are_alarmed_once_an_hour() -> None:
    hub = Hub()
    hub.answer = webhooks(
        apps=[{"slug": "dfx-agent", "missing": ["check_run", "push"]}, {"slug": "fine-app", "missing": []}],
        owners=[
            {"owner": "dfxswiss", "silent_s": 7200, "silent": True},
            {"owner": "quiet-org", "silent_s": 60, "silent": False},
        ],
    )
    ctx = context(hub)
    reporter = budgets.reporter_for(ctx)
    reporter.events = {"dfx-agent": ["pull_request"]}
    reporter.apps_read = NOW  # read at this start already
    asyncio.run(budgets.report(ctx))
    assert hub.reports == [{"budgets": [], "apps": [{"slug": "dfx-agent", "events": ["pull_request"]}], "owners": []}]
    assert [(audit["target_kind"], audit["target_id"], audit["detail"]) for audit in hub.audits] == [
        ("github_app", "dfx-agent", {"alert": "github_app_events", "value": 2}),
        ("github_hook", "dfxswiss", {"alert": "github_webhook_silent", "value": 7200}),
    ]
    log = ctx.log.getvalue()
    assert "runner.alert github_app_events app=dfx-agent missing=check_run,push" in log
    assert "runner.alert github_webhook_silent owner=dfxswiss silent_s=7200" in log
    asyncio.run(budgets.report(ctx))
    assert len(hub.audits) == 2  # once an hour


@pytest.mark.parametrize(
    "found",
    [
        {"apps": [{"slug": "Bad Slug", "missing": ["push"]}]},
        {"apps": [{"slug": "dfx-agent", "missing": "push"}]},
        {"apps": ["dfx-agent"]},
        {"apps": {}},
        {"owners": [{"owner": "dfxswiss", "silent_s": 10, "silent": "yes"}]},
        {"owners": [{"owner": "DFXswiss", "silent_s": 10, "silent": True}]},
        {"owners": [{"owner": 7, "silent": True}]},
    ],
)
def test_an_alarm_entry_without_its_form_raises_nothing(found: dict[str, Any]) -> None:
    hub = Hub()
    hub.answer = webhooks(**found)
    ctx = context(hub)
    budgets.reporter_for(ctx).events = {"dfx-agent": []}
    budgets.reporter_for(ctx).apps_read = NOW
    asyncio.run(budgets.report(ctx))
    assert hub.audits == []


def test_a_silent_hook_without_its_seconds_alarms_with_0() -> None:
    hub = Hub()
    hub.answer = webhooks(owners=[{"owner": "dfxswiss", "silent": True}])
    ctx = context(hub)
    budgets.reporter_for(ctx).events = {"dfx-agent": []}
    budgets.reporter_for(ctx).apps_read = NOW
    asyncio.run(budgets.report(ctx))
    assert hub.audits[0]["detail"] == {"alert": "github_webhook_silent", "value": 0}


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data


@pytest.mark.parametrize(
    ("data", "found"),
    [
        ({"slug": "dfx-agent", "events": ["push", "check_run", "push"]}, ("dfx-agent", ["check_run", "push"])),
        ({"slug": "dfx-agent", "events": []}, ("dfx-agent", [])),
        ({"slug": "DFX", "events": []}, None),
        ({"slug": "dfx-agent", "events": "push"}, None),
        ({"slug": "dfx-agent", "events": ["Push"]}, None),
        ({"events": []}, None),
        ([], None),
    ],
)
def test_the_events_of_an_app_are_read_from_get_app(data: Any, found: Any) -> None:
    assert budgets.app_events(Answer(data)) == found


def test_the_apps_the_daemon_acted_through_are_read_at_its_start_and_hourly(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_runner.github import ops  # noqa: PLC0415

    asked: list[int] = []
    answers: dict[int, Any] = {
        1: {"slug": "dfx-agent", "events": ["pull_request"]},
        2: RuntimeError("no key"),
        3: {"slug": "Bad"},
    }

    class Client:
        def __init__(self, app_id: int) -> None:
            self.app_id = app_id

        async def request(self, method: str, path: str) -> Answer:
            assert (method, path) == ("GET", "/app")
            asked.append(self.app_id)
            found = answers[self.app_id]
            if isinstance(found, Exception):
                raise found
            return Answer(found)

    @asynccontextmanager
    async def jwt_client(_ctx: Any, found: Any) -> Any:
        yield Client(found.app_id)

    monkeypatch.setattr(ops, "jwt_client", jwt_client)
    ctx = context(Hub())
    settings: GitHubSettings = ctx.github_settings
    asyncio.run(budgets.read_apps(ctx, NOW))
    assert asked == []  # the daemon acted through no App yet
    settings.apps.update({1: SimpleNamespace(app_id=1), 2: SimpleNamespace(app_id=2), 3: SimpleNamespace(app_id=3)})
    asyncio.run(budgets.read_apps(ctx, NOW))
    reporter = budgets.reporter_for(ctx)
    assert reporter.events == {"dfx-agent": ["pull_request"]}
    assert "app_unread app_id=2 error=RuntimeError" in ctx.log.getvalue()
    assert "app_invalid app_id=3" in ctx.log.getvalue()
    assert reporter.apps_read == float("-inf")  # incomplete: asked again at the next report
    answers.update({2: {"slug": "other", "events": []}, 3: {"slug": "third", "events": []}})
    asyncio.run(budgets.read_apps(ctx, NOW + 10))
    assert reporter.apps_read == NOW + 10
    asked.clear()
    asyncio.run(budgets.read_apps(ctx, NOW + 10 + budgets.APPS_S - 1))
    assert asked == []  # within the hour
    asyncio.run(budgets.read_apps(ctx, NOW + 10 + budgets.APPS_S))
    assert asked == [1, 2, 3]


@pytest.mark.parametrize("failure", [RuntimeError("no key"), {"slug": "Bad"}])
def test_a_single_app_whose_read_fails_is_asked_again(monkeypatch: pytest.MonkeyPatch, failure: Any) -> None:
    from agent_runner.github import ops  # noqa: PLC0415

    class Client:
        async def request(self, _method: str, _path: str) -> Answer:
            if isinstance(failure, Exception):
                raise failure
            return Answer(failure)

    @asynccontextmanager
    async def jwt_client(_ctx: Any, _found: Any) -> Any:
        yield Client()

    monkeypatch.setattr(ops, "jwt_client", jwt_client)
    ctx = context(Hub())
    ctx.github_settings.apps[1] = SimpleNamespace(app_id=1)
    asyncio.run(budgets.read_apps(ctx, NOW))
    assert budgets.reporter_for(ctx).apps_read == float("-inf")
