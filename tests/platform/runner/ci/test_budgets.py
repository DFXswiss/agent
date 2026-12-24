"""U-RUN-ci ADR-1051: the CI controller is the fourth consumer of the App installation's budget.

It polls every repository every minute with rate gates of its own; on 2026-12-12 nothing of that reached the shared
view. Red on the old state: one gate for every installation and the JWT, no type of work (every poll a read a person
waits for), no report, no events of the App and no open pull requests per owner for the hub's webhook alarms.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from agent_runner.ci import budgets as ci_budgets
from agent_runner.ci import controller
from agent_runner.ci.area import Area
from agent_runner.ci.github import APP_PENDING, CI_KIND, CI_SESSION, GitHubUnavailable
from agent_runner.ci.link import LinkDown, LinkRefused, LinkTimeout, LinkUnreached
from agent_runner.github import budgets as github_budgets
from agent_runner.github import quota
from agent_runner.github.client import RateGate

from .kit import REPO, SHA, config
from .test_github import _app, _github

ANSWER = {
    "budgets": [
        {
            "identity": "installation:11",
            "resource": "core",
            "limit": 6750,
            "remaining": 900,
            "reset": 9999999999,
            "sessions": 3,
            "floors": {"read": 1500, "background": 4000},
            "following": {"read": 3000, "background": 6000},
            "low": True,
        }
    ],
    "apps": [],
    "owners": [],
    "valid_for": 60,
    "next": 10,
}


def seen(budget: quota.Budget) -> None:
    budget.limit, budget.remaining, budget.reset = 6750, 4000, 9999999999.0


APP_ID = 4242
"""The App's numeric ID (`agent_doubles.ci.github` answers it to `GET /app`)."""


def with_app_id() -> dict[str, Any]:
    return {"client_id": "Iv23-test", "app_id": APP_ID, "key_file": "/nonexistent/app.pem"}


def test_the_controller_counts_against_the_installation_and_its_polls_are_reads() -> None:
    assert CI_KIND not in quota.BACKGROUND_KINDS  # ADR-1051 addendum of 2026-12-15
    double = _github()
    app = _app(double, app=with_app_id())
    repository = config().repositories[0]
    asyncio.run(app.open_pulls(repository))
    asyncio.run(app.status(repository, SHA, state="pending", context="agent/unit", description="queued"))
    installation = app.gates["installation:11"]
    # the poll is one GraphQL query on the installation's `graphql` budget (ADR-1052), a read like REST's pages; the
    # status write goes on `core`, both under the executors' key of the installation
    assert installation.budget("graphql").counted == {"read": 1}
    assert installation.budget("core").counted == {"write": 1}
    assert app.gates[f"app:{APP_ID}"].budget("core").counted == {"write": 1}  # the token's mint, by the numeric ID
    assert quota.CALLER.get() == ("other", None)  # the type of work ends with the call
    assert app.owners() == [{"owner": REPO.split("/")[0].lower(), "open": 2}]


def test_the_controller_polls_while_github_has_quota_above_the_write_reserve() -> None:
    """2026-12-15: the hub's view held the controller's polls for 25 minutes - 5 490 of 7 850 left, the background
    floor (the read floor plus the reads' demand of the hour) above it - and no check of any repository started. The
    polls are reads: they go while the remaining is above the read floor (the write reserve), whatever the background
    floor says, and wait only below the read floor. Red before: the read of the definition failed `rate_limited`."""
    double = _github()
    app = _app(double, app=with_app_id())
    repository = config().repositories[0]
    assert asyncio.run(app.definition(repository, SHA)) is not None
    budget = app.gates["installation:11"].budget("core")
    budget.counted.clear()

    def view(remaining: int) -> None:
        budget.limit, budget.remaining, budget.reset = 7850, remaining, 9999999999.0
        budget.shared = quota.Shared(
            limit=7850,
            remaining=remaining,
            reset=9999999999.0,
            sessions=40,
            floors={"read": 1200, "background": 6700},
            low=False,
            until=9999999999.0,
        )

    view(5490)
    asyncio.run(app.definition(repository, "c" * 40))  # above the read floor: it goes (another commit, not cached)
    assert budget.counted == {"read": 1}
    assert budget.held == {}
    assert set(budget.spent.get(budget.reset, {})) == {CI_SESSION}  # the fair share bounds it like a session
    view(1000)
    with pytest.raises(GitHubUnavailable) as held:  # below the write reserve: it waits, as a session's read does
        asyncio.run(app.definition(repository, "d" * 40))
    assert held.value.kind == "rate_limited"
    assert budget.held == {"read": 1}


def test_the_controller_s_keys_are_the_executors_keys_of_the_same_app_and_installation() -> None:
    """The hub adds the controller's requests to the executors' only under the same identity: the executors key an
    App's JWT `app:<numeric App ID>` and its tokens `installation:<numeric ID>` (`github.ops`, `quota.app_gate`,
    `quota.installation_gate`), never the App's client ID, which `identity_of` would only report as a digest."""
    double = _github()
    app = _app(double, app=with_app_id())
    repository = config().repositories[0]
    asyncio.run(app.open_pulls(repository))
    asyncio.run(app.app_slug())
    executors = {quota.app_gate(APP_ID), quota.installation_gate(11)}
    assert set(app.gates) == executors
    assert {github_budgets.identity_of(key) for key in app.gates} == executors  # plain, not `key:<digest>`
    assert all(not key.startswith("key:") for key in map(github_budgets.identity_of, app.gates))
    assert str(config().client_id) not in "".join(app.gates)


def test_without_the_app_id_in_its_configuration_the_controller_learns_it_from_get_app() -> None:
    """An older configuration names only the client ID: the JWT's gate waits as `APP_PENDING` and moves, with its
    counts, to `app:<numeric App ID>` once `GET /app` named the ID; a later answer changes nothing."""
    double = _github()
    app = _app(double)
    asyncio.run(app.open_pulls(config().repositories[0]))  # the token's mint before the ID is known
    assert app.gates[APP_PENDING].budget("core").counted == {"write": 1}
    asyncio.run(app.app_slug())
    assert APP_PENDING not in app.gates
    assert app.gates[quota.app_gate(APP_ID)].budget("core").counted == {"write": 1, "read": 1}
    double.faults["/app"] = [(200, {"id": 7, "slug": "dfx-agent"})]
    asyncio.run(app.app_slug())
    assert set(app.gates) == {quota.app_gate(APP_ID), quota.installation_gate(11)}


def test_an_app_id_that_is_no_number_is_not_learnt_and_one_without_a_pending_gate_moves_nothing() -> None:
    """`_learn_app_id`: an ID that is no positive integer leaves the JWT's gate pending; a valid ID learnt before any
    JWT request (no `APP_PENDING` gate yet) is kept and creates no gate - the next JWT request counts on `app:<ID>`."""
    app = _app(_github())
    pending = app.gates.setdefault(APP_PENDING, RateGate())
    for value in (None, "4242", True, 0, -1):
        app._learn_app_id(value)
    assert (app.app_id, app.gates) == (None, {APP_PENDING: pending})
    fresh = _app(_github())
    fresh._learn_app_id(APP_ID)
    assert (fresh.app_id, fresh.gates) == (APP_ID, {})
    assert fresh._app_gate() == quota.app_gate(APP_ID)


def test_the_owners_add_up_their_repositories() -> None:
    app = _app(_github())
    app.open_by_repo.update({"dfxswiss/agent": 3, "dfxswiss/api": 2, "other/x": 0})
    assert app.owners() == [{"owner": "dfxswiss", "open": 5}, {"owner": "other", "open": 0}]


def test_get_app_names_the_events_of_the_app() -> None:
    double = _github()
    app = _app(double)
    asyncio.run(app.app_slug())
    assert (app.slug, app.events) == ("agent-ci", None)  # the double names no events: none known
    double.faults["/app"] = [(200, {"slug": "dfx-agent", "events": ["push", "check_run"]})]
    asyncio.run(app.app_slug())
    assert (app.slug, app.events) == ("dfx-agent", ["check_run", "push"])


class Link:
    def __init__(self, answer: Mapping[str, Any] | Exception) -> None:
        self.answer = answer
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, op: str, **body: Any) -> Mapping[str, Any]:
        self.calls.append((op, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def reporter(answer: Mapping[str, Any] | Exception) -> tuple[ci_budgets.Budgets, Link, list[str], Any]:
    app = _app(_github())
    budget = app.gates.setdefault("installation:11", RateGate()).budget("core")
    seen(budget)
    budget.spend(CI_KIND, None, "background")
    app.slug, app.events = "dfx-agent", ["push"]
    app.open_by_repo["dfxswiss/agent"] = 4
    lines: list[str] = []
    link = Link(answer)
    found = ci_budgets.Budgets(app, link, lines.append)
    found.events_at = app.wall()  # read at this start already
    return found, link, lines, budget


def test_the_report_goes_through_the_runner_and_the_view_is_kept() -> None:
    found, link, lines, budget = reporter(ANSWER)
    assert asyncio.run(found.report()) == ANSWER
    ((op, body),) = link.calls
    assert op == "budgets"
    assert [(item["identity"], item["counted"]) for item in body["budgets"]] == [
        ("installation:11", {"write": 0, "read": 0, "background": 1})
    ]
    assert body["apps"] == [{"slug": "dfx-agent", "events": ["push"]}]
    assert body["owners"] == [{"owner": "dfxswiss", "open": 4}]
    assert budget.shared is not None
    assert budget.hold("background", None, found.github.wall()) is not None  # 900 left, the hub's floor is 4 000
    assert budget.hold("write", None, found.github.wall()) is None
    assert lines == []


def test_the_pending_app_gate_is_never_reported_and_gets_no_view_of_the_hub() -> None:
    """`APP_PENDING` names no App: as `key:<digest>` it would be the same identity for every controller whose App ID is
    not known yet, and the hub would merge their budgets and hand the mixed view back. It is left out of the report,
    a view the hub names for its digest is not kept, and its counts stay on the gate (they move to the numeric key)."""
    found, link, _lines, installation = reporter(ANSWER)
    pending = found.github.gates.setdefault(APP_PENDING, RateGate()).budget("core")
    seen(pending)
    pending.spend(CI_KIND, None, "write")
    digest = github_budgets.identity_of(APP_PENDING)
    assert digest.startswith("key:")  # what the hub would have merged
    answer: dict[str, Any] = dict(ANSWER)
    answer["budgets"] = [*answer["budgets"], {**answer["budgets"][0], "identity": digest}]
    found.link = Link(answer)
    asyncio.run(found.report())
    ((_op, body),) = found.link.calls
    assert [item["identity"] for item in body["budgets"]] == ["installation:11"]
    assert pending.shared is None
    assert pending.counted == {"write": 1}
    assert installation.shared is not None
    assert link.calls == []


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (LinkRefused("unknown_op"), "unknown_op"),
        (LinkRefused("request_invalid"), "request_invalid"),
        (LinkRefused("hub_unavailable"), "hub_unavailable"),
        (LinkUnreached("FileNotFoundError"), "link_down"),
    ],
)
def test_a_report_the_runner_did_not_take_gives_its_counts_back(failure: Exception, code: str) -> None:
    found, _link, lines, budget = reporter(failure)
    assert asyncio.run(found.report()) is None
    assert asyncio.run(found.report()) is None
    assert lines == [f"ci.budgets unanswered={code}"]  # one line per change
    assert budget.counted == {"background": 1}
    assert budget.shared is None
    found.link = Link(ANSWER)
    asyncio.run(found.report())
    assert lines[-1] == "ci.budgets answered"


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (LinkRefused("hub_unconfirmed"), "hub_unconfirmed"),
        (LinkRefused("internal"), "internal"),  # any exception of the runner's handler, also after the hub counted it
        (LinkDown("ConnectionResetError"), "link_down"),
        (LinkTimeout("TimeoutError"), "link_down"),
    ],
)
def test_a_report_the_hub_may_have_counted_gives_nothing_back(failure: Exception, code: str) -> None:
    """Red on the old state: the runner had sent the report (or went on with it) and the hub had counted it, but the
    controller gave its counts back and the next report carried them again."""
    found, _link, lines, budget = reporter(failure)
    assert asyncio.run(found.report()) is None
    assert lines == [f"ci.budgets unanswered={code}"]
    assert budget.counted == {}
    found.link = Link(ANSWER)
    asyncio.run(found.report())
    ((_op, body),) = found.link.calls
    assert body["budgets"][0]["counted"] == {"write": 0, "read": 0, "background": 0}


def test_the_runner_answers_hub_unconfirmed_for_a_report_that_went_out_without_an_answer() -> None:
    async def exchange(_body: Mapping[str, Any]) -> Mapping[str, Any] | None:
        raise github_budgets.Unconfirmed("response_invalid")

    body: dict[str, list[Any]] = {"budgets": [], "apps": [], "owners": []}
    with pytest.raises(LinkRefused, match="hub_unconfirmed"):
        asyncio.run(area(exchange).handle("budgets", body))
    assert ci_budgets.UNCONFIRMED == "hub_unconfirmed"


def test_nothing_to_report_sends_nothing() -> None:
    app = _app(_github())
    link = Link(ANSWER)
    lines: list[str] = []
    found = ci_budgets.Budgets(app, link, lines.append)
    found.events_at = app.wall()
    assert asyncio.run(found.report()) is None
    assert link.calls == []


def test_only_open_pull_requests_are_reported_and_an_app_without_known_events_is_left_out() -> None:
    app = _app(_github())
    app.slug, app.events = "dfx-agent", None  # GitHub named no events yet
    app.open_by_repo["dfxswiss/agent"] = 2
    link = Link(ANSWER)
    lines: list[str] = []
    found = ci_budgets.Budgets(app, link, lines.append)
    found.events_at = app.wall()
    asyncio.run(found.report())
    assert link.calls == [("budgets", {"budgets": [], "apps": [], "owners": [{"owner": "dfxswiss", "open": 2}]})]


def test_the_events_of_the_app_are_read_at_the_start_and_hourly() -> None:
    clock = [1000.0]
    double = _github()
    app = _app(double, clock)
    lines: list[str] = []
    found = ci_budgets.Budgets(app, Link(ANSWER), lines.append)
    double.faults["/app"] = [(404, {"message": "Not Found"}), (200, {"slug": "dfx-agent", "events": []})]
    asyncio.run(found.read_events())
    assert lines == ["ci.github_failed call=app_events error=not_found"]
    asyncio.run(found.read_events())  # asked again at the next tick
    assert (app.events, found.events_at) == ([], 1000.0)
    asked = len(double.journal)
    clock[0] += github_budgets.APPS_S - 1
    asyncio.run(found.read_events())
    assert len(double.journal) == asked  # within the hour
    clock[0] += 1
    asyncio.run(found.read_events())
    assert ("GET", "/app") in double.journal[asked:]


def area(budgets: Any) -> Area:
    return Area(workvms=None, enqueue_audit=None, log=[].append, budgets=budgets)  # type: ignore[arg-type]


def test_the_runner_s_ci_area_sends_the_controller_s_report_to_the_hub() -> None:
    sent: list[Mapping[str, Any]] = []

    async def exchange(body: Mapping[str, Any]) -> Mapping[str, Any] | None:
        sent.append(body)
        return None if body["owners"] else ANSWER

    found = area(exchange)
    body: dict[str, list[Any]] = {"budgets": [], "apps": [], "owners": []}
    assert asyncio.run(found.handle("budgets", {**body, "extra": 1})) == ANSWER
    assert sent == [body]
    with pytest.raises(LinkRefused, match="hub_unavailable"):
        asyncio.run(found.handle("budgets", {**body, "owners": [{"owner": "x", "open": 1}]}))
    with pytest.raises(LinkRefused, match="request_invalid"):
        asyncio.run(found.handle("budgets", {"budgets": [], "apps": {}}))
    with pytest.raises(LinkRefused, match="unknown_op"):
        asyncio.run(area(None).handle("budgets", body))


class Hanging:
    """A runner whose hub does not answer: the call never returns (the runner's own wait is 60 s and a resend)."""

    def __init__(self) -> None:
        self.calls = 0

    async def call(self, op: str, **body: Any) -> Mapping[str, Any]:
        self.calls += 1
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def test_a_report_the_runner_does_not_answer_ends_at_its_time_limit_and_gives_nothing_back() -> None:
    """The runner goes on with the report after the controller's time limit (its own wait is 60 s and a resend), so
    the hub may count it; red on the old state, which gave its counts back for the next report to carry again."""
    found, _link, lines, budget = reporter(ANSWER)
    found.link, found.timeout = Hanging(), 0.05
    assert ci_budgets.REPORT_TIMEOUT_S < 60  # below the runner's wait for a hub that does not answer
    assert asyncio.run(asyncio.wait_for(found.report(), 5)) is None
    assert lines == ["ci.budgets unanswered=timeout"]
    assert budget.counted == {}  # not given back
    assert budget.shared is None


class Service:
    """A controller of `serve` that counts its ticks; `stop_after` ticks end the service."""

    def __init__(self, budgets: Any, stopping: asyncio.Event, stop_after: int) -> None:
        self.config = type("Config", (), {"poll_seconds": 3600.0})()
        self.metrics = type("Metrics", (), {"commit": "c"})()
        self.heads: dict[Any, Any] = {}
        self.build_rules: list[Any] = []
        self.budgets = budgets
        self.lines: list[str] = []
        self.stopping, self.stop_after, self.ticks = stopping, stop_after, 0

    def log(self, text: str) -> None:
        self.lines.append(text)

    def clock(self) -> float:
        return 0.0

    async def poll(self) -> None:
        return None

    async def advance(self) -> None:
        self.ticks += 1
        if self.ticks >= self.stop_after:
            self.stopping.set()


def test_a_hanging_hub_never_delays_the_controller_s_ticks() -> None:
    """The report runs in a task of its own (`Budgets.run`): while the runner does not answer, the controller ticks on
    at its own pace - 20 ticks of 10 ms take far less than one report's time limit - and stopping ends the report."""
    found, _link, _lines, budget = reporter(ANSWER)
    hanging = Hanging()
    found.link = hanging

    async def main() -> Service:
        stopping = asyncio.Event()
        service = Service(found, stopping, stop_after=20)
        await asyncio.wait_for(
            controller.serve(service, stopping=stopping, textfile_dir=None, tick_s=0.01),  # type: ignore[arg-type]
            2.0,
        )
        return service

    service = asyncio.run(main())
    assert service.ticks == 20
    assert hanging.calls == 1  # the report was under way the whole time
    assert service.lines == ["ci.started commit=c"]
    assert budget.shared is None


def test_the_reports_run_every_period_and_a_failed_report_is_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_budgets, "PERIOD_S", 0.0)
    stopping = asyncio.Event()
    calls = 0

    class Failing(ci_budgets.Budgets):
        async def report(self) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                stopping.set()
            raise GitHubUnavailable("boom")

    lines: list[str] = []
    found = Failing(_app(_github()), Link(ANSWER), lines.append)

    asyncio.run(asyncio.wait_for(found.run(stopping), 5))
    assert calls == 2
    assert lines == ["ci.budgets_failed error=GitHubUnavailable"] * 2


def test_the_next_report_comes_after_the_period_the_hub_named() -> None:
    found, link, _lines, _budget = reporter({**ANSWER, "next": 1})
    stopping = asyncio.Event()

    async def main() -> None:
        task = asyncio.create_task(found.run(stopping))
        await asyncio.sleep(0.5)
        assert len(link.calls) == 1  # the hub named 1 s
        await asyncio.sleep(0.8)
        assert len(link.calls) == 2
        stopping.set()
        await asyncio.wait_for(task, 1)

    asyncio.run(main())
