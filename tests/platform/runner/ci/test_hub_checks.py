"""The checks of the hub's own queue on a device (ADR-1316 P11b, `agent_runner.ci.hub_checks`, step 79): the way of one
check, its events, what the device gives back and what it stops. No VM and no database: the CI area is a double."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.ciplace import store
from agent_runner.ci import hub_checks, keep, placed
from agent_runner.ci.area import Base
from agent_runner.ci.reconcile import STEPS
from agent_runner.credentials import cache
from agent_runner.reconcile.engine import Run
from agent_runner.sessions import service as sessions_service
from agent_runner.sync.ws import FEATURES
from agent_runner.workvm import service as workvm_service

ORG, WG, TASK, SESSION, RUN = (f"01a2a049-0000-7000-8000-0000000000a{index}" for index in range(5))
FIRST, LATER = "2026-12-30T12:00:00.000Z", "2026-12-30T12:05:00.000Z"
LINK = "https://codeload.github.com/dfxswiss/backend/legacy.tar.gz/x"


def order(ident: str = "p1", state: str = "placed", **other: Any) -> dict[str, Any]:
    return {
        "id": ident,
        "wg_id": WG,
        "cpus": 1,
        "state": state,
        "cancel": None,
        "run": RUN,
        "owner": {"org_id": ORG, "wg_id": WG, "task_id": TASK, "session_id": SESSION},
        "key": RUN,
        "check": {"name": "checks", "command": "make checks", "cwd": ".", "cpus": 1, "timeout_seconds": 600},
        "head": {"repo": "dfxswiss/backend", "number": 7, "sha": "a" * 40, "base_ref": "develop"},
        "queued_at": FIRST,
        "placed_at": FIRST,
        "url": LINK,
        **other,
    }


class Hub:
    def __init__(self) -> None:
        self.reports: list[dict[str, Any]] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        await asyncio.sleep(0)
        assert (method, target) == ("POST", placed.REPORT)
        self.reports.append(dict(cast(dict[str, Any], body)))
        claimed = self.reports[-1]["state"] == "running"
        return {"state": "running" if claimed else "ended", "cancel": None, "claimed": claimed}


class Area:
    """The CI area as `carry` uses it: `placed_check` gives a check that starts and ends as `end` says."""

    def __init__(self, **end: Any) -> None:
        self.workvms = SimpleNamespace()
        self.lines: list[str] = []
        self.events: list[dict[str, Any]] = []
        self.asked: list[tuple[Any, ...]] = []
        self.bases: list[Base | None] = []
        self.cancelled: list[dict[str, Any]] = []
        self.forgotten: list[str] = []
        self.end = {"state": "passed", "reason": None, "exit_code": 0, "workvm_id": "wvm-01234567", **end}
        self.wait: asyncio.Event | None = None

    def log(self, text: str) -> None:
        self.lines.append(text)

    async def report(self, item: dict[str, Any]) -> None:
        self.events.append(item)

    async def cancel(self, item: dict[str, Any]) -> None:
        self.cancelled.append(item)

    async def forget(self, found: Any) -> None:
        self.forgotten.append(found.check_id)

    def placed_check(
        self, owner: Any, key: str, spec: Any, url: str, head: Any, *, order: str, base: Base | None = None
    ) -> Any:
        assert order.startswith(keep.QUEUED)
        self.bases.append(base)
        self.asked.append((owner.session_id, key, spec.command, url, head["base_ref"]))
        found = SimpleNamespace(
            check_id="ck-0123456789ab", job_id=None, duration_ms=5, summary={"passed": 2, "text": "no"}, started=None,
            cancel=None, state="queued", reason=None, exit_code=None, workvm_id=None, url=None,
        )  # fmt: skip

        async def run() -> None:
            if self.end["workvm_id"] is not None:
                found.started = 1.0
            await (self.wait.wait() if self.wait is not None else asyncio.sleep(0))
            for name, value in self.end.items():
                setattr(found, name, value)

        found.task = asyncio.ensure_future(run())
        return found


@pytest.fixture(autouse=True)
def _seams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_checks, "class_of", lambda _workvms: None)
    monkeypatch.setattr(hub_checks, "WATCH_S", 0.01)
    monkeypatch.setattr(hub_checks, "_state", {})


async def _settle(kept: hub_checks.HubState) -> None:
    await asyncio.gather(*kept.tasks.values(), return_exceptions=True)
    await asyncio.sleep(0)


def _one(area: Area, *orders: dict[str, Any]) -> tuple[Hub, hub_checks.HubState]:
    hub, kept = Hub(), hub_checks.HubState(area=cast(Any, area))

    async def body() -> None:
        await hub_checks.step(cast(Any, hub), orders, kept)
        await _settle(kept)

    asyncio.run(body())
    return hub, kept


def test_a_check_is_claimed_run_reported_and_shown() -> None:
    area = Area()
    hub, _kept = _one(area, order())
    assert [report["state"] for report in hub.reports] == ["running", "ended"]
    assert hub.reports[-1]["result"] == {
        "state": "passed",
        "reason": None,
        "exit_code": 0,
        "duration_ms": 5,
        "workvm_id": "wvm-01234567",
        "job_id": None,
        "check_id": "ck-0123456789ab",
        "counts": {"passed": 2, "failed": None, "skipped": None, "errors": None},
    }
    assert area.asked == [(SESSION, "dfxswiss/backend#7@" + "a" * 40 + "/checks", "make checks", LINK, "develop")]
    assert [event["state"] for event in area.events] == ["queued", "running", "passed"]
    assert {event["run"] for event in area.events} == {RUN}


def test_an_order_without_its_link_waits_and_one_with_a_foreign_link_ends() -> None:
    hub, kept = _one(Area(), order(url=None))
    assert (hub.reports, kept.tasks) == ([], {})
    area = Area()
    hub, _kept = _one(area, order(url="https://example.org/x"))
    assert area.asked == []
    assert [(report["state"], report["result"]["reason"]) for report in hub.reports] == [("ended", "transfer_failed")]


@pytest.mark.parametrize(
    ("named", "base"),
    [({}, None), ({"base": None}, None), ({"base": {"sha": "d" * 40, "url": LINK}}, Base("d" * 40, LINK))],
)
def test_the_merge_base_goes_to_the_area_and_an_older_hub_names_none(named: dict[str, Any], base: Base | None) -> None:
    area = Area()
    hub, _kept = _one(area, order(**named))
    assert area.bases == [base]
    assert [report["state"] for report in hub.reports] == ["running", "ended"]


@pytest.mark.parametrize(
    "base", ["x", {"sha": "develop", "url": LINK}, {"sha": "d" * 40}, {"sha": "d" * 40, "url": "https://example.org/x"}]
)
def test_a_merge_base_out_of_form_ends_the_order_before_its_claim(base: object) -> None:
    area = Area()
    hub, _kept = _one(area, order(base=base))
    assert area.asked == []
    assert [(report["state"], report["result"]["reason"]) for report in hub.reports] == [("ended", "transfer_failed")]


def test_a_running_order_this_runner_does_not_know_ends_and_is_not_run_again() -> None:
    area = Area()
    hub, _kept = _one(area, order(state="running"))
    [report] = hub.reports
    assert (report["result"]["state"], report["result"]["reason"]) == ("error", placed.RUNNER_RESTARTED)
    assert area.asked == []


def test_a_check_whose_vm_was_refused_goes_back_and_may_come_again() -> None:
    """The hub placed it here again (`placed_at`): the kept `refused` no longer counts."""
    from agent_runner.ci import central_build  # noqa: PLC0415 - it imports the area

    area, hub, kept = Area(workvm_id=None, state="error", reason="no_capacity"), Hub(), hub_checks.HubState()
    kept.area = cast(Any, area)

    async def body() -> None:
        await hub_checks.step(cast(Any, hub), [order()], kept)
        await _settle(kept)
        await hub_checks.step(cast(Any, hub), [order()], kept)
        assert len(area.asked) == 1
        area.end = {"state": "passed", "reason": None, "exit_code": 0, "workvm_id": "wvm-01234567"}
        await hub_checks.step(cast(Any, hub), [order(placed_at=LATER)], kept)
        await _settle(kept)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(central_build, "refused_before_start", lambda found: found.workvm_id is None)
        asyncio.run(body())
    assert [report["state"] for report in hub.reports] == ["running", "refused", "refused", "running", "ended"]


def test_a_cancel_reaches_the_area_and_an_order_no_longer_listed_is_forgotten() -> None:
    area, hub, kept = Area(), Hub(), hub_checks.HubState()
    kept.area = cast(Any, area)

    async def body() -> None:
        area.wait = asyncio.Event()
        await hub_checks.step(cast(Any, hub), [order()], kept)
        while not kept.checks:
            await asyncio.sleep(0)
        await hub_checks.step(cast(Any, hub), [order(state="running", cancel="superseded")], kept)
        assert area.cancelled == [{"check_id": "ck-0123456789ab", "reason": "superseded"}]
        area.wait.set()
        await _settle(kept)
        await hub_checks.step(cast(Any, hub), [], kept)
        assert (kept.tasks, kept.outcomes) == ({}, {})
        assert area.forgotten == ["ck-0123456789ab"]

    asyncio.run(body())


def test_a_check_a_stopping_runner_leaves_to_the_next_one_is_not_reported_as_ended() -> None:
    """Its task is over while its job runs on: neither this pass nor a later one names an end or starts it again."""
    area, hub, kept = Area(state="running", exit_code=None), Hub(), hub_checks.HubState()
    kept.area = cast(Any, area)

    async def body() -> None:
        await hub_checks.step(cast(Any, hub), [order()], kept)
        await _settle(kept)
        for _ in range(2):
            await hub_checks.step(cast(Any, hub), [order(state="running")], kept)
            await _settle(kept)

    asyncio.run(body())
    assert [report["state"] for report in hub.reports] == ["running"]
    assert [event["state"] for event in area.events] == ["queued", "running"]
    assert (len(area.asked), kept.outcomes, kept.done, area.forgotten) == (1, {}, {}, [])


@pytest.mark.parametrize("listed", ["running", "placed", "gone"])
def test_a_check_of_the_runner_before_goes_on_and_one_not_running_here_is_stopped(listed: str) -> None:
    """One the hub still lists as `running` ends with its result, on every later pass too. One it no longer lists is
    stopped and forgotten, and one it placed here anew starts from its new placement."""
    area, hub, kept = Area(), Hub(), hub_checks.HubState()
    kept.area = cast(Any, area)
    orders = [] if listed == "gone" else [order(state=listed)]

    async def body() -> None:
        found = area.placed_check(SimpleNamespace(session_id=SESSION), "k", SimpleNamespace(command="x"), LINK,
                                  {"base_ref": "develop"}, order=keep.QUEUED + "p1")  # fmt: skip
        area.asked.clear()
        kept.resumed = {"p1": found}
        for _ in range(3):
            await hub_checks.step(cast(Any, hub), orders, kept)
            await _settle(kept)

    asyncio.run(body())
    states = [report["state"] for report in hub.reports]
    assert len(area.asked) == (1 if listed == "placed" else 0)
    assert len(area.cancelled) == (0 if listed == "running" else 1)
    if listed == "running":
        assert states == ["ended", "ended", "ended"]
        assert {report["result"]["state"] for report in hub.reports} == {"passed"}
        assert [event["state"] for event in area.events] == ["passed"]
    else:
        assert area.forgotten == ["ck-0123456789ab"]
        assert states == (["running", "ended", "ended"] if listed == "placed" else [])


def test_a_device_without_work_vms_gives_every_check_back(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub()
    context = SimpleNamespace(log=io.StringIO())
    monkeypatch.setattr(cache, "_sync", lambda context: SimpleNamespace(client=hub))
    monkeypatch.setattr(workvm_service, "workvms_for", lambda context: None)
    monkeypatch.setattr(sessions_service, "service_for", lambda context: None)
    for desired in (None, {}, {"ci_checks": [order(), order("p2", "running")]}):
        asyncio.run(hub_checks.device_step(cast(Run, SimpleNamespace(context=context, desired=desired))))
    assert hub.reports == [{"id": "p1", "state": "refused"}]


def test_the_step_is_registered_and_the_feature_is_the_hub_s() -> None:
    assert [(step.order, step.name) for step in STEPS if step.run is hub_checks.device_step] == [(79, "ci_hub_checks")]
    assert hub_checks.FEATURE == store.HUB_FEATURE
    assert hub_checks.FEATURE in FEATURES
