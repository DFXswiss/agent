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
from agent_runner.credentials import cache
from agent_runner.sync import ws
from agent_runner.sync.http import HubRefusal, HubTransportError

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
    "rows": [{"list": "test-results", "entry": "hub/tasks"}],
    "results": [],
}
LINK = "https://codeload.github.com/invented-org/core/legacy.tar.gz/abc?token=t"
READY = {"state": "ready", "links": [{"folder": None, "url": LINK}, {"folder": "api", "url": LINK}]}
WAITING = {"state": "waiting", "links": []}
ROW = {"list": "test-results", "entry": "hub/tasks", "line": "one line", "verdict": "pass", "milliseconds": None}
CHANGE = {"list": "test-results", "entry": "hub/tasks", "was": "a line", "becomes": "another"}


def check(report: Any = None, reason: str | None = None, state: str = "passed") -> Any:
    raw = report if report is None or isinstance(report, bytes) else json.dumps(report).encode()
    return SimpleNamespace(
        report=raw, reason=reason, state=state, workvm_id="wvm-00000001", duration_ms=5, started_ms=None, job_id=None
    )


class Hub:
    """The two calls of a job; `answers` are given to the starts in their order, the last one again and again, and so
    are `sources` to those that ask for the source."""

    def __init__(self, *answers: Any, sources: tuple[Any, ...] = (READY,)) -> None:
        self.answers = list(answers) or [{"order": ORDER}]
        self.sources = [{"order": None, "sources": one} if isinstance(one, dict) else one for one in sources]
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def request(self, _method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        what = "sources" if body.get("sources") else path.rsplit("/", 1)[1]
        self.calls.append((what, body))
        if what == "end":
            return {"taken": True}
        answers = self.sources if what == "sources" else self.answers
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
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

    async def measure(self, owner: Any, sources: Any, **values: Any) -> Any:
        self.asked.append({"owner": owner, "sources": await sources(), **values})
        try:
            if self.forever:
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return self.found


async def passes(
    area: Area, hub: Hub, *lists: list[measuring.Key], items: list[Any] | None = None, broken: str | None = None
) -> measuring.State:
    """The passes over these lists; `items` gets the audit items, and that of the stage `broken` cannot be written."""
    kept = measuring.State()

    async def record(item: Any) -> None:
        if item["detail"]["stage"] == broken:
            raise OSError("no store")
        if items is not None:
            items.append(item)

    for jobs in lists:
        await measuring.step(cast(Any, area), cast(Any, hub), jobs, kept, record)
        for _ in range(20):
            await asyncio.sleep(0)
    return kept


def test_a_job_is_started_once_and_its_end_is_reported_until_the_hub_lists_it_no_more() -> None:
    area, hub = Area(check({"outcome": "done", "reason": None, "rows": [ROW], "changes": [CHANGE]})), Hub()
    kept = asyncio.run(passes(area, hub, [KEY], [KEY], []))
    [start] = hub.of("start")
    assert start["placement"] == 1
    end = {"placement": 1, "outcome": "done", "reason": None, "rows": [ROW], "changes": [CHANGE]}
    assert hub.of("end") == [end] * 2
    [asked] = area.asked
    assert (asked["cpus"], asked["timeout_seconds"]) == (4, 5280)
    assert asked["sources"] == [(None, LINK), ("api", LINK)]
    assert hub.of("sources") == [{**start, "sources": True}]  # the claim of the start
    assert json.loads(asked["order"]) == {
        **{name: ORDER[name] for name in ("kind", "timeout_seconds", "head", "rows", "results")},
        "maximum_ms": 500.0,
    }
    assert (kept.tasks, kept.ends) == ({}, {})


def test_another_placement_of_the_job_is_a_job_of_its_own() -> None:
    area, hub = Area(check({"outcome": "done", "reason": None, "rows": []})), Hub()
    asyncio.run(passes(area, hub, [KEY], [(KEY[0], 2)]))
    first, second = hub.of("start")
    assert (first["placement"], second["placement"]) == (1, 2)
    assert first["claim"] != second["claim"]


def test_a_job_the_hub_takes_back_loses_its_vm_and_reports_nothing() -> None:
    area, hub = Area(forever=True), Hub()
    items: list[Any] = []
    kept = asyncio.run(passes(area, hub, [KEY], [], items=items))
    assert area.cancelled
    told = [(item["detail"]["stage"], item["detail"]["reason"], item["result"]) for item in items]
    assert told == [("accepted", None, "ok"), ("ended", "withdrawn", "failed")]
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


def test_the_source_is_asked_for_until_the_hub_has_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measuring, "RETRY_S", 0)
    area = Area(check({"outcome": "done", "reason": None, "rows": []}))
    hub = Hub(sources=(WAITING, HubTransportError("unreachable"), HubRefusal(503, "unavailable"), READY))
    asyncio.run(passes(area, hub, [KEY]))
    assert len(hub.of("sources")) == 4
    assert area.asked[0]["sources"] == [(None, LINK), ("api", LINK)]


@pytest.mark.parametrize(
    "answer",
    [
        {"state": "gone", "links": []},
        {"state": "ready", "links": [{"folder": None, "url": "https://example.com/a.tar.gz"}]},
        {"state": "ready", "links": [{"folder": "../etc", "url": LINK}]},
        {"state": "ready", "links": [{"folder": 1, "url": LINK}]},
        {"state": "ready"},
        HubRefusal(404, "not_found"),
    ],
)
def test_only_an_archive_of_github_is_downloaded(answer: Any) -> None:
    area, hub = Area(check(None, "no_source", "error")), Hub(sources=(answer,))
    asyncio.run(passes(area, hub, [KEY]))
    assert area.asked[0]["sources"] is None
    assert hub.of("end") == [{"placement": 1, "outcome": "lost", "reason": "no_source"}]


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
            {"outcome": "lost", "reason": "time_up", "rows": [ROW], "changes": []},
        ),
        *(
            ({"outcome": "done", "reason": None, "rows": rows}, None, {"outcome": "lost", "reason": "no_report"})
            for rows in (
                [{**ROW, "line": 1}],
                [{**ROW, "milliseconds": "1"}],
                [{**ROW, "milliseconds": True}],
                ["x"],
                1,
            )
        ),
        *(
            (report, None, {"outcome": "lost", "reason": "report_invalid"})
            for report in (
                {"outcome": "done", "reason": None, "rows": [{**ROW, "list": "other"}]},
                {"outcome": "lost", "reason": "Not a code", "rows": []},
                {"outcome": "lost", "reason": 7, "rows": []},
                {"outcome": "done", "reason": None, "rows": [], "changes": [CHANGE] * (measuring.MAX_ROWS + 1)},
            )
        ),
    ],
)
def test_the_end_of_a_job(monkeypatch: pytest.MonkeyPatch, report: Any, reason: str | None, end: Any) -> None:
    monkeypatch.setattr(central_build, "refused_before_start", lambda _found: False)
    assert measuring.end_of(check(report, reason)) == end


def test_a_vm_the_device_refused_ran_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(central_build, "refused_before_start", lambda _found: True)
    assert measuring.end_of(check(None, "capacity")) == {"outcome": "refused", "reason": "capacity"}


def test_a_report_reaches_the_hub_although_its_audit_row_fails() -> None:
    area, hub = Area(check({"outcome": "done", "reason": None, "rows": [ROW]})), Hub()
    asyncio.run(passes(area, hub, [KEY], [KEY], broken="ended"))
    assert [end["rows"] for end in hub.of("end")] == [[ROW]] * 2
    assert len(area.asked) == 1


def test_a_job_the_device_failed_is_lost() -> None:
    area, hub = Area(), Hub()
    asyncio.run(passes(area, hub, [KEY], [KEY], broken="accepted"))
    assert area.asked == []
    assert hub.of("end") == [{"placement": 1, "outcome": "lost", "reason": "device_failed"}]


def test_a_refused_start_starts_nothing_and_a_failed_hub_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measuring, "RETRY_S", 0)
    area, hub = Area(), Hub(HubRefusal(503, "unavailable"), HubRefusal(404, "not_found"))
    asyncio.run(passes(area, hub, [KEY]))
    assert (len(hub.of("start")), area.asked) == (2, [])


def test_an_end_the_hub_did_not_take_is_sent_again() -> None:
    class Away(Hub):
        async def request(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
            answer = await super().request(method, path, body)
            if path.endswith("/end") and len(self.of("end")) == 1:
                raise HubTransportError("unreachable")
            return answer

    hub = Away()
    asyncio.run(passes(Area(check({"outcome": "done", "reason": None, "rows": []})), hub, [KEY], [KEY]))
    assert len(hub.of("end")) == 2


def test_the_step_reads_the_jobs_of_the_desired_state_and_audits_each(monkeypatch: pytest.MonkeyPatch) -> None:
    area, hub, items = Area(check({"outcome": "done", "reason": None, "rows": [ROW]})), Hub(), list[Any]()

    async def audit(_context: Any, item: Any) -> None:
        items.append(item)

    monkeypatch.setattr(measuring, "Area", lambda *_values: area)
    monkeypatch.setattr(measuring, "workvms_for", lambda context: context.workvms)
    monkeypatch.setattr(cache, "_sync", lambda _context: SimpleNamespace(client=hub))
    monkeypatch.setattr(central_build, "audit", audit)
    context = SimpleNamespace(workvms=object())

    async def reconcile(desired: Any, of: Any = context) -> None:
        await measuring.device_step(cast(Any, SimpleNamespace(context=of, desired=desired)))
        for _ in range(20):
            await asyncio.sleep(0)

    async def main() -> None:
        await reconcile(None)
        await reconcile({})
        assert hub.calls == []
        await reconcile({"measuring": [{"job_id": KEY[0], "placement": 1}]}, SimpleNamespace(workvms=None))
        assert hub.calls == [("end", {"placement": 1, "outcome": "refused", "reason": measuring.NO_WORK_VMS})]
        hub.calls.clear()
        await reconcile({"measuring": [{"job_id": KEY[0], "placement": 1}]})
        await reconcile({"measuring": []})

    asyncio.run(main())
    assert [what for what, _body in hub.calls] == ["start", "sources", "end"]
    assert [(item["detail"]["stage"], item["detail"]["event"]) for item in items] == [
        ("accepted", "measuring"),
        ("ended", "measuring"),
    ]
    assert (items[1]["detail"]["workvm_id"], items[1]["detail"]["duration_ms"]) == ("wvm-00000001", 5)


def test_the_step_is_wired_and_announced() -> None:
    assert [(step.order, step.name) for step in STEPS if step.run is measuring.device_step] == [(78, "ci_measuring")]
    assert measuring.FEATURE == ws.MEASURING
