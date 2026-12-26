"""U-RUN-install (ADR-1821 section 14): the runner carries the approved release from the hub to the device's update
service and its result back, and decides nothing; every request and answer is checked against its contract."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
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

    async def request(self, method: str, target: str, body: Any = None) -> Any:
        name = {"GET": "device-release-update", "POST": "device-release-update-report"}[method]
        assert target == {"GET": release_order.TARGET, "POST": release_order.REPORT}[method]
        CONTRACTS.validate(f"api/{name}.request.json", {} if body is None else body)
        if self.fails is not None:
            raise self.fails
        if method == "POST":
            self.posted.append(body)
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
    bench.says(state="failed", reason="signature_invalid")
    assert release_order.result(bench.courier.service, bench.digest(), None) == {
        **STARTED,
        "state": "failed",
        "reason": "signature_invalid",
    }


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
