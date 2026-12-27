"""U-RUN-install (ADR-1821 section 14): the runner carries the approved release from the hub to the device's update
service and its result back, and decides nothing; every request and answer is checked against its contract."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import events
from agent_runner.install import release_order, tasks
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.contracts.harness import Contracts

CONTRACTS = Contracts.load()
TEXT = "dfx-agent-release-v1\n"
UPDATE = {
    "device_id": "0193002d-0000-7000-8000-0000000000d1",
    "request": hashlib.sha256(TEXT.encode()).hexdigest(),
    "commit": "a" * 40,
    "text": TEXT,
    "signatures": ["armored"],
}
STARTED = {"state": "started", "reason": None, "exit": None, "runner": None}


@dataclass
class Hub:
    """The hub's end of the two routes."""

    update: Any = None
    posted: list[Any] = field(default_factory=list)
    fails: Exception | None = None
    refuses: Exception | None = None
    """What a report alone is answered with."""
    unknown: bool = False
    """The hub has no update of the reported request."""

    async def request(self, method: str, target: str, body: Any = None) -> Any:
        name = {"GET": "device-release-update", "POST": "device-release-update-report"}[method]
        assert target == {"GET": release_order.TARGET, "POST": release_order.REPORT}[method]
        CONTRACTS.validate(f"api/{name}.request.json", {} if body is None else body)
        if self.fails is not None:
            raise self.fails
        if method == "POST":
            if self.refuses is not None:
                raise self.refuses
            self.posted.append(body)
            if self.unknown:
                raise HubRefusal(404, "not_found", {})
        answer = {} if method == "POST" else {"update": self.update}
        CONTRACTS.validate(f"api/{name}.response.json", answer)
        return answer


class Bench:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub = Hub()
        self.lines: list[str] = []
        log = SimpleNamespace(write=self.lines.append, flush=lambda: None)
        self.context: Any = SimpleNamespace(
            log=log, config=SimpleNamespace(home=str(tmp_path / "home")), stopping=asyncio.Event()
        )
        self.order = tmp_path / "home" / "release" / "order.json"
        self.courier = release_order.Courier(service=tmp_path / "service")
        self.courier.service.mkdir()
        (self.courier.service / "config.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(release_order, "runtime", lambda _context: SimpleNamespace(client=self.hub))

    def round(self) -> float:
        return asyncio.run(release_order.deliver(self.context, self.courier))

    def digest(self) -> str:
        return hashlib.sha256(self.order.read_bytes()).hexdigest()

    def says(self, **result: Any) -> None:
        """The service's result for the order the runner wrote."""
        found = {"order": self.digest(), "ran": UPDATE["request"], "request": None, "floor": None, **STARTED, **result}
        (self.courier.service / "result.json").write_text(json.dumps(found), encoding="utf-8")


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(tmp_path, monkeypatch)


def test_the_order_lies_there_as_long_as_the_hub_names_it(bench: Bench) -> None:
    assert bench.round() == release_order.PERIOD_S
    assert not bench.order.exists()
    bench.hub.update = UPDATE
    assert bench.round() == release_order.OPEN_S
    first = (bench.order.read_bytes(), bench.order.stat().st_ino)
    assert json.loads(first[0]) == UPDATE
    bench.hub.update = dict(reversed(UPDATE.items()))
    bench.round()
    assert (bench.order.read_bytes(), bench.order.stat().st_ino) == first  # the same bytes, so the same order
    assert bench.hub.posted == []  # the service said nothing yet
    bench.hub.update = None
    bench.round()
    assert not bench.order.exists()


def test_each_state_of_the_service_is_reported_once(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says()
    for _ in range(2):
        bench.round()
    done = {"state": "done", "exit": 0, "runner": "a" * 40}
    bench.says(**done)
    for _ in range(2):
        bench.round()
    request = {"request": UPDATE["request"]}
    assert bench.hub.posted == [{**request, **STARTED}, {**request, **STARTED, **done}]


def test_a_refusal_reaches_the_hub_with_its_reason(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says(state="failed", reason="signature_invalid")
    bench.round()
    assert [(body["state"], body["reason"]) for body in bench.hub.posted] == [("failed", "signature_invalid")]


def test_an_update_keeps_its_result_when_its_approvals_change(bench: Bench) -> None:
    """A passkey withdrawn while the device installs changes the order, not the update that runs."""
    bench.hub.update = UPDATE
    bench.round()
    bench.says(request=UPDATE["request"])
    bench.round()
    bench.says(request=UPDATE["request"], state="done", exit=0)
    bench.hub.update = {**UPDATE, "signatures": []}
    for _ in range(2):
        bench.round()
    assert [body["state"] for body in bench.hub.posted] == ["started", "done"]


def test_the_order_carries_the_time_the_hub_named_it_last(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    os.utime(bench.order, (1, 1))
    bench.round()
    assert bench.order.stat().st_mtime > 1
    os.utime(bench.order, (1, 1))
    bench.hub.fails = HubTransportError("hub_unreachable")
    with pytest.raises(HubTransportError):
        bench.round()
    assert bench.order.stat().st_mtime == 1  # no answer confirms nothing


def test_a_result_of_another_order_is_not_reported(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says(order="0" * 64, state="done", exit=0)
    bench.round()
    (bench.courier.service / "result.json").write_text("{", encoding="utf-8")
    bench.round()
    assert bench.hub.posted == []


@pytest.mark.parametrize("result", [{"request": UPDATE["request"]}, {"state": "failed", "reason": "fetch_failed"}])
def test_what_the_service_did_as_the_hub_gave_the_order_up_is_reported(bench: Bench, result: dict[str, Any]) -> None:
    """It started or refused the order between the last round that named it and this one."""
    bench.hub.update = UPDATE
    bench.round()
    bench.says(**result)
    bench.hub.update = None
    for _ in range(2):
        assert bench.round() == release_order.PERIOD_S
    assert not bench.order.exists()
    assert [(body["request"], body["state"]) for body in bench.hub.posted] == [
        (UPDATE["request"], result.get("state", "started"))
    ]


def test_a_restarted_runner_reports_the_request_the_service_names(bench: Bench) -> None:
    """A runner that kept no order (`ASKED`), as one from before it: a refusal names no request and stays unsaid."""
    bench.hub.update = UPDATE
    bench.round()
    bench.says(request=UPDATE["request"], state="done", exit=0)
    result = (bench.courier.service / "result.json").read_bytes()
    bench.says(state="failed", reason="fetch_failed")
    bench.hub.update = None
    bench.order.with_name("asked.json").write_text("[]", encoding="utf-8")
    bench.courier = release_order.Courier(service=bench.courier.service)
    bench.round()
    assert bench.hub.posted == []
    (bench.courier.service / "result.json").write_bytes(result)
    for _ in range(2):
        bench.round()
    assert [(body["request"], body["state"]) for body in bench.hub.posted] == [(UPDATE["request"], "done")]


def test_a_refusal_before_the_start_survives_restarts_until_the_hub_took_it(bench: Bench) -> None:
    """The service refused the order, the runner restarted and the hub names no order any more; the first report fails
    and the runner restarts once more."""
    bench.hub.update = UPDATE
    bench.round()
    bench.says(state="failed", reason="fetch_failed")
    bench.hub.update = None
    bench.courier = release_order.Courier(service=bench.courier.service)
    request = bench.hub.request

    async def unreachable(method: str, target: str, body: Any = None) -> Any:
        if method == "POST":
            raise HubTransportError("hub_unreachable")
        return await request(method, target, body)

    bench.hub.request = unreachable  # type: ignore[method-assign]
    with pytest.raises(HubTransportError):
        bench.round()
    assert not bench.order.exists()
    bench.hub.request = request  # type: ignore[method-assign]
    bench.courier = release_order.Courier(service=bench.courier.service)
    for _ in range(2):
        bench.round()
    assert [(body["request"], body["reason"]) for body in bench.hub.posted] == [(UPDATE["request"], "fetch_failed")]


def test_without_an_order_a_result_of_another_one_is_not_reported(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says(order="0" * 64, request="1" * 64, state="done", exit=0)
    bench.hub.update = None
    bench.round()
    assert bench.hub.posted == []


def test_a_request_the_hub_does_not_know_is_reported_once(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says()
    bench.hub.unknown = True
    for _ in range(2):
        bench.round()
    assert len(bench.hub.posted) == 1


def _aged(path: Path, seconds: float) -> None:
    """The file was written so long after now (or before, below zero)."""
    now = path.stat().st_mtime + seconds
    os.utime(path, (now, now))


def test_an_order_the_service_cannot_read_reaches_the_hub(bench: Bench) -> None:
    """The real service beside the real runner: what it said of an unreadable order before this one does not count."""
    source = Path(__file__).resolve().parents[4] / "scripts" / "release" / "self_update.py"
    spec = importlib.util.spec_from_file_location("self_update_beside_the_runner", source)
    assert spec is not None
    assert spec.loader is not None
    service = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = service
    spec.loader.exec_module(service)
    config = {
        "device_id": UPDATE["device_id"],
        "approvers": ["SHA256:" + "A" * 43],
        "order": str(bench.order),
        "current": str(bench.order.parent / "current"),
    }
    place = service.Place(base=bench.courier.service, owner=os.getuid())
    place.config.write_text(json.dumps(config), encoding="utf-8")
    place.config.chmod(0o644)
    bench.order.parent.mkdir(parents=True)
    bench.order.mkdir()
    service.run(place)
    _aged(place.result, -60)
    bench.order.rmdir()
    bench.hub.update = UPDATE
    bench.round()
    assert bench.hub.posted == []
    kept = bench.order.rename(bench.order.with_name("kept"))
    bench.order.symlink_to(kept)  # no file root reads for the runner account
    service.run(place)
    _aged(place.result, 60)
    for _ in range(2):
        bench.round()
    assert [(body["state"], body["reason"]) for body in bench.hub.posted] == [("failed", "order_unreadable")]


def test_an_unreadable_order_does_not_end_an_update_the_hub_heard_of(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says(request=UPDATE["request"])
    bench.round()
    bench.says(order=release_order.UNREADABLE, state="failed", reason="order_unreadable")
    _aged(bench.courier.service / "result.json", 60)
    bench.round()
    assert [body["state"] for body in bench.hub.posted] == ["started"]


def test_a_restarted_runner_does_not_end_the_update_by_an_unreadable_order(bench: Bench) -> None:
    """The runner restarted since the service started the request, so only the service's own record still names it."""
    bench.hub.update = UPDATE
    bench.round()
    bench.courier = release_order.Courier(service=bench.courier.service)
    bench.round()
    bench.says(order=release_order.UNREADABLE, state="failed", reason="order_unreadable")
    _aged(bench.courier.service / "result.json", 60)
    bench.round()
    assert bench.hub.posted == []
    bench.says(order=release_order.UNREADABLE, ran="1" * 64, state="failed", reason="order_unreadable")
    _aged(bench.courier.service / "result.json", 60)
    bench.round()
    assert [body["reason"] for body in bench.hub.posted] == ["order_unreadable"]


def test_a_device_without_the_service_says_so(bench: Bench) -> None:
    (bench.courier.service / "config.json").unlink()
    bench.hub.update = UPDATE
    for _ in range(2):
        bench.round()
    assert [(body["state"], body["reason"]) for body in bench.hub.posted] == [("failed", "service_missing")]


def test_a_service_that_is_not_ready_is_named_unless_it_said_something_of_the_order(bench: Bench) -> None:
    (bench.courier.service / "not-ready").touch()
    bench.hub.update = UPDATE
    for _ in range(2):
        bench.round()
    assert [(body["state"], body["reason"]) for body in bench.hub.posted] == [("failed", "service_not_ready")]
    assert not bench.order.exists()
    assert bench.courier.asked is not None
    bench.order.write_text(json.dumps(UPDATE, sort_keys=True), encoding="utf-8")
    bench.says(state="failed", reason="signature_invalid")
    assert release_order.result(bench.courier.service, bench.courier.asked) == {
        **STARTED,
        "state": "failed",
        "reason": "signature_invalid",
    }


@pytest.mark.parametrize("meanwhile", ["started", "ready"])
def test_a_failure_is_reported_only_when_the_service_cannot_start_the_order_any_more(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """The service works again right after the runner read its mark: the order is taken away first, and what the service
    says then counts."""
    keep, mark = release_order.keep, bench.courier.service / "not-ready"
    mark.touch()

    def kept(path: Path, content: bytes | None) -> None:
        if path == bench.order and content is None:
            assert bench.hub.posted == []
            mark.unlink()
            if meanwhile == "started":
                bench.says(request=UPDATE["request"])
        keep(path, content)

    bench.hub.update = UPDATE
    with monkeypatch.context() as patched:
        patched.setattr(release_order, "keep", kept)
        bench.round()
    assert not bench.order.exists()
    assert [body["state"] for body in bench.hub.posted] == (["started"] if meanwhile == "started" else [])
    bench.round()
    assert bench.order.exists()
    assert all(body["state"] != "failed" for body in bench.hub.posted)


def test_a_report_the_hub_did_not_take_is_sent_again(bench: Bench) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says()
    bench.hub.fails = HubTransportError("hub_unreachable")
    with pytest.raises(HubTransportError):
        bench.round()
    assert bench.order.exists()  # a hub that does not answer changes nothing
    bench.hub.fails = None
    bench.round()
    assert len(bench.hub.posted) == 1


@pytest.mark.parametrize("named", [True, False], ids=["the hub names the update", "it no longer does"])
def test_a_report_the_hub_refused_for_now_is_sent_again(bench: Bench, named: bool) -> None:
    bench.hub.update = UPDATE
    bench.round()
    bench.says(state="failed", reason="fetch_failed")
    bench.hub.update = UPDATE if named else None
    bench.hub.refuses = HubRefusal(503, "unavailable", {})
    for _ in range(2):
        with pytest.raises(HubRefusal):
            bench.round()
    bench.hub.refuses = None
    bench.round()
    bench.round()
    assert [body["reason"] for body in bench.hub.posted] == ["fetch_failed"]


@pytest.mark.parametrize(
    ("error", "pause"),
    [
        (HubRefusal(403, "forbidden", {}), events.REFUSED_S),
        (HubRefusal(404, "not_found", {}), release_order.PERIOD_S),  # a hub from before the route
        (HubRefusal(503, "unavailable", {}), release_order.PERIOD_S),
        (HubTransportError("hub_unreachable"), release_order.PERIOD_S),
        (RuntimeError("secret"), release_order.PERIOD_S),
    ],
)
def test_the_task_goes_on_after_every_failure(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception, pause: float
) -> None:
    pauses: list[float] = []

    async def until(context: Any, _event: asyncio.Event, seconds: float) -> bool:
        pauses.append(seconds)
        context.stopping.set()
        return False

    monkeypatch.setattr(events, "until", until)
    bench.hub.fails = error
    asyncio.run(release_order.run(bench.context, bench.courier))
    assert pauses == [pause]
    assert "secret" not in "".join(bench.lines)


def test_the_daemon_runs_the_task() -> None:
    assert [(spec.name, spec.run) for spec in tasks.TASKS] == [("release_update", release_order.run)]
