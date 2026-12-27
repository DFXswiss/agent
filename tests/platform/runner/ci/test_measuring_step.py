"""The reconcile step of the measuring runs (ADR-2852, `agent_runner.ci.measuring`) with a hub and an area that answer
as the tests say: one start per placement, the end reported until the hub lists the job no more, and a job the hub took
back."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.ci import central_build, measuring
from agent_runner.ci.reconcile import STEPS
from agent_runner.sync import ws
from agent_runner.sync.http import HubTransportError

KEY = ("0193002d-0000-7000-8000-00000000000a", 1)
ORDER = {
    "org_id": "0193002d-0000-7000-8000-000000000001",
    "wg_id": "0193002d-0000-7000-8000-000000000002",
    "task_id": "0193002d-0000-7000-8000-000000000003",
    "session_id": "0193002d-0000-7000-8000-000000000004",
    "kind": "test",
    "cpus": 4,
    "timeout_seconds": 5280,
    "head": "a" * 40,
    "url": f"https://codeload.github.com/invented-org/core/tar.gz/{'a' * 40}",
    "rows": [{"list": "test-results", "entry": "hub/tasks"}],
    "results": [],
}
ROW = {"list": "test-results", "entry": "hub/tasks", "line": "one line", "verdict": "pass"}


def check(report: Any = None, reason: str | None = None, state: str = "passed") -> Any:
    raw = report if report is None or isinstance(report, bytes) else json.dumps(report).encode()
    return SimpleNamespace(
        report=raw, reason=reason, state=state, workvm_id="wvm-00000001", duration_ms=5, started_ms=None, job_id=None
    )


class Hub:
    """The two calls of a job; `answers` are given to the starts in their order, the last one again and again."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers) or [{"order": ORDER}]
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def request(self, _method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        what = path.rsplit("/", 1)[1]
        self.calls.append((what, body))
        if what == "end":
            return {"taken": True}
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    def of(self, what: str) -> list[dict[str, Any]]:
        return [body for name, body in self.calls if name == what]


class Area:
    def __init__(self, found: Any = None, *, forever: bool = False) -> None:
        self.found, self.forever = found, forever
        self.asked: list[dict[str, Any]] = []
        self.cancelled = False

    async def measure(self, owner: Any, url: str, **values: Any) -> Any:
        self.asked.append({"owner": owner, "url": url, **values})
        try:
            if self.forever:
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return self.found


async def passes(area: Area, hub: Hub, *lists: list[measuring.Key]) -> measuring.State:
    kept = measuring.State()

    async def record(*_values: Any) -> None:
        return None

    for jobs in lists:
        await measuring.step(cast(Any, area), cast(Any, hub), jobs, kept, record)
        for _ in range(20):
            await asyncio.sleep(0)
    return kept


def test_a_job_is_started_once_and_its_end_is_reported_until_the_hub_lists_it_no_more() -> None:
    area, hub = Area(check({"outcome": "done", "reason": None, "rows": [ROW]})), Hub()
    kept = asyncio.run(passes(area, hub, [KEY], [KEY], []))
    [start] = hub.of("start")
    assert start["placement"] == 1
    assert hub.of("end") == [{"placement": 1, "outcome": "done", "reason": None, "rows": [ROW]}] * 2
    [asked] = area.asked
    assert (asked["url"], asked["cpus"], asked["timeout_seconds"]) == (ORDER["url"], 4, 5280)
    assert json.loads(asked["order"]) == {name: ORDER[name] for name in ("kind", "timeout_seconds", "rows", "results")}
    assert (kept.tasks, kept.ends) == ({}, {})


def test_another_placement_of_the_job_is_a_job_of_its_own() -> None:
    area, hub = Area(check({"outcome": "done", "reason": None, "rows": []})), Hub()
    asyncio.run(passes(area, hub, [KEY], [(KEY[0], 2)]))
    first, second = hub.of("start")
    assert (first["placement"], second["placement"]) == (1, 2)
    assert first["claim"] != second["claim"]


def test_a_job_the_hub_takes_back_loses_its_vm_and_reports_nothing() -> None:
    area, hub = Area(forever=True), Hub()
    kept = asyncio.run(passes(area, hub, [KEY], []))
    assert area.cancelled
    assert hub.of("end") == []
    assert (kept.tasks, kept.ends) == ({}, {})


def test_nothing_runs_without_an_order() -> None:
    area, hub = Area(), Hub({"order": None})
    asyncio.run(passes(area, hub, [KEY]))
    assert (area.asked, hub.of("end")) == ([], [])


def test_a_lost_answer_is_asked_again_with_the_same_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measuring, "RETRY_S", 0)
    area = Area(check({"outcome": "done", "reason": None, "rows": []}))
    hub = Hub(HubTransportError("unreachable"), {"order": ORDER})
    asyncio.run(passes(area, hub, [KEY]))
    first, second = hub.of("start")
    assert first == second
    assert len(area.asked) == 1


def test_only_an_archive_of_github_is_downloaded() -> None:
    area, hub = Area(), Hub({"order": {**ORDER, "url": "https://example.com/a.tar.gz"}})
    asyncio.run(passes(area, hub, [KEY]))
    assert area.asked == []
    assert hub.of("end") == [{"placement": 1, "outcome": "lost", "reason": "url_refused"}]


@pytest.mark.parametrize(
    ("report", "reason", "end"),
    [
        (None, "vm_lost", {"outcome": "lost", "reason": "vm_lost"}),
        (None, None, {"outcome": "lost", "reason": "no_report"}),
        (b"no json", None, {"outcome": "lost", "reason": "no_report"}),
        ({"outcome": "done", "reason": None}, None, {"outcome": "lost", "reason": "no_report"}),
        ({"outcome": "good", "reason": None, "rows": []}, None, {"outcome": "lost", "reason": "report_invalid"}),
        (
            {"outcome": "done", "reason": None, "rows": [ROW] * (measuring.MAX_ROWS + 1)},
            None,
            {"outcome": "lost", "reason": "report_invalid"},
        ),
        (
            {"outcome": "lost", "reason": "time_up", "rows": [ROW]},
            None,
            {"outcome": "lost", "reason": "time_up", "rows": [ROW]},
        ),
    ],
)
def test_the_end_of_a_job(monkeypatch: pytest.MonkeyPatch, report: Any, reason: str | None, end: Any) -> None:
    monkeypatch.setattr(central_build, "refused_before_start", lambda _found: False)
    assert measuring.end_of(check(report, reason)) == end


def test_a_vm_the_device_refused_ran_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(central_build, "refused_before_start", lambda _found: True)
    assert measuring.end_of(check(None, "capacity")) == {"outcome": "refused", "reason": "capacity"}


def test_the_step_is_wired_and_announced() -> None:
    assert [(step.order, step.name) for step in STEPS if step.run is measuring.device_step] == [(78, "ci_measuring")]
    assert measuring.FEATURE == ws.MEASURING
