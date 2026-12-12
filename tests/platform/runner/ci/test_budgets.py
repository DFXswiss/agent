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
from agent_runner.ci.github import CI_KIND, GitHubUnavailable
from agent_runner.ci.link import LinkDown, LinkRefused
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


def test_the_controller_counts_against_the_installation_and_its_polls_are_background_work() -> None:
    assert CI_KIND in quota.BACKGROUND_KINDS
    double = _github()
    app = _app(double)
    repository = config().repositories[0]
    asyncio.run(app.open_pulls(repository))
    asyncio.run(app.status(repository, SHA, state="pending", context="agent/unit", description="queued"))
    installation = app.gates["installation:11"].budget("core")
    assert installation.counted == {"background": 1, "write": 1}
    assert app.gates[f"app:{config().client_id}"].budget("core").counted == {"write": 1}  # the token's mint
    assert quota.CALLER.get() == ("other", None)  # the type of work ends with the call
    assert app.owners() == [{"owner": REPO.split("/")[0].lower(), "open": 2}]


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


@pytest.mark.parametrize(
    ("failure", "code"), [(LinkRefused("unknown_op"), "unknown_op"), (LinkDown("FileNotFoundError"), "link_down")]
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


def test_the_service_reports_every_tick_and_a_failed_report_is_one_line() -> None:
    lines: list[str] = []
    stopping = asyncio.Event()
    calls = 0

    class Budgets:
        async def report(self) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                stopping.set()
            raise GitHubUnavailable("boom")

    class Controller:
        config = type("Config", (), {"poll_seconds": 3600.0})()
        metrics = type("Metrics", (), {"commit": "c"})()
        heads: dict[Any, Any] = {}  # noqa: RUF012
        build_rules: list[Any] = []  # noqa: RUF012
        budgets = Budgets()

        def log(self, text: str) -> None:
            lines.append(text)

        def clock(self) -> float:
            return 0.0

        async def poll(self) -> None:
            return None

        async def advance(self) -> None:
            return None

    asyncio.run(controller.serve(Controller(), stopping=stopping, textfile_dir=None, tick_s=0.0))  # type: ignore[arg-type]
    assert calls == 2
    assert lines.count("ci.budgets_failed error=GitHubUnavailable") == 2
