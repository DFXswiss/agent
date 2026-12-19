"""The placed side of a run (`agent_runner.runplace.target.Target`) against a scripted hub, scripted streams and a
stand-in of `TestRuns`: what it does when the hub is away or says no, when a peer is not verified, when an order or a
part does not open, and when nobody takes its result. Nothing here starts a command; the run itself is covered with
the real `TestRuns` in `tests/platform/runner/workvm/test_placed_run.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import seal, stream, target
from agent_runner.runplace.source import Keys
from agent_runner.runplace.target import Target
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.runplace.test_stream_wiring import CLIENT, Socket

SESSION, TASK, OPERATION, PLACEMENT, SOURCE, OWN, ORG, WG = (
    f"0193002d-0000-7000-8000-00000000001{n}" for n in range(8)
)
ORDER = {
    "placement_id": PLACEMENT,
    "operation_id": OPERATION,
    "session_id": SESSION,
    "task_id": TASK,
    "org_id": ORG,
    "wg_id": WG,
    "source": SOURCE,
    "cpus": 1,
}
OWN_KEM = X25519PrivateKey.generate()
SOURCE_SIG = Ed25519PrivateKey.generate()
SOURCE_KEYS = Keys(
    kem=X25519PrivateKey.generate().public_key().public_bytes_raw(), sig=SOURCE_SIG.public_key().public_bytes_raw()
)
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


class Hub:
    """Each report takes the next answer (the last one repeats); an exception is raised instead."""

    def __init__(self, answers: list[Any]) -> None:
        self.answers = list(answers)
        self.events: list[str] = []

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        assert path == target.REPORT
        self.events.append(str(body["event"]))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


class Runs:
    """The parts of `TestRuns` a target uses before and after the job: its work VMs, its store, its scratch."""

    def __init__(self, scratch: Path, *, refuse: Exception | None = None) -> None:
        self.refuse = refuse
        self.deleted: list[str] = []

        async def obtain(holder: Any, **_kwargs: Any) -> Any:
            if self.refuse is not None:
                raise self.refuse
            return SimpleNamespace(id="vm-1", holder=holder)

        async def delete(vm: Any, *, reason: str) -> None:
            self.deleted.append(reason)

        self.workvms = SimpleNamespace(obtain=obtain, delete=delete, deps=SimpleNamespace(scratch=scratch))
        self.store = SimpleNamespace(now=lambda: NOW, db=Db())


class Db:
    def __init__(self) -> None:
        self.statements: list[str] = []

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        async def execute(sql: str, params: Any = None) -> None:
            self.statements.append(sql.split(maxsplit=1)[0])

        yield SimpleNamespace(execute=execute)


def streams(*sockets: Socket) -> Any:
    queue = list(sockets)

    def connect(url: str, headers: Any) -> Any:
        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Socket]:
            yield queue.pop(0)

        return opened()

    return connect


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """The target's own waits (2 s between two reports to a hub that is away) pass at once."""
    real = asyncio.sleep

    async def sleep(seconds: float, *args: Any) -> Any:
        return await real(0, *args)

    monkeypatch.setattr(asyncio, "sleep", sleep)


def make(tmp_path: Path, hub: Hub, *, keys: Keys | None = SOURCE_KEYS, **extra: Any) -> tuple[Target, list[str]]:
    clock = [0.0]
    logs: list[str] = []

    def tick() -> float:
        clock[0] += 60.0
        return clock[0]

    made = Target(
        device=OWN,
        runs=extra.pop("runs", None) or Runs(tmp_path),
        post=hub.post,
        client=CLIENT,
        peer_keys=lambda _device: keys,
        kem=OWN_KEM,
        signing=Ed25519PrivateKey.generate(),
        scratch=tmp_path,
        log=logs.append,
        clock=tick,
        pause=0.0,
        **extra,
    )
    return made, logs


def fields() -> dict[str, object]:
    return seal.placement_fields(
        placement_id=PLACEMENT, operation_id=OPERATION, session_id=SESSION, source=SOURCE, target=OWN
    )


def order_record(data: bytes, key: bytes, *, signer: Ed25519PrivateKey = SOURCE_SIG) -> tuple[bytes, dict[str, Any]]:
    workspace = {
        "bytes": len(data),
        "parts": -(-len(data) // seal.PART_BYTES),
        "sha256": b64u_encode(hashlib.sha256(data).digest()),
    }
    body = {
        "command": "pytest -q",
        "cpus": 1,
        "cwd": "/workspace",
        "digest": "d",
        "key": b64u_encode(key),
        "kind": "unit",
        "task_id": TASK,
        "timeout_seconds": 60,
        "vault": [],
        "workspace": workspace,
    }
    sealed = seal.seal_order(OWN_KEM.public_key().public_bytes_raw(), fields(), body)
    return stream.sealed_record(stream.ORDER, sealed, seal.sign_order(signer, fields(), sealed)), workspace


def carry(made: Target) -> None:
    asyncio.run(made.carry(ORDER))


@pytest.mark.usefixtures("quick")
def test_a_hub_that_is_away_or_busy_is_asked_again_and_a_refusal_means_the_attempt_is_gone(tmp_path: Path) -> None:
    hub = Hub(
        [HubTransportError("unreachable"), HubRefusal(503, "busy"), HubRefusal(429, "slow"), HubRefusal(404, "x")]
    )
    made, _logs = make(tmp_path, hub)
    assert asyncio.run(made._report(PLACEMENT, "alive")) == {"state": "gone", "go": False}
    assert hub.events == ["alive"] * 4


@pytest.mark.usefixtures("quick")
def test_a_hub_away_for_ten_reports_leaves_the_attempt_unknown(tmp_path: Path) -> None:
    hub = Hub([HubTransportError("unreachable")])
    made, _logs = make(tmp_path, hub)
    assert asyncio.run(made._report(PLACEMENT, "alive")) == {"state": "unknown", "go": False}
    assert len(hub.events) == 10


def test_a_vm_that_does_not_fit_is_refused_with_a_reason_the_hub_records(tmp_path: Path) -> None:
    hub = Hub([{"state": "refused"}])
    runs = Runs(tmp_path, refuse=OperationFailed("workvm-unavailable!"))
    made, _logs = make(tmp_path, hub, runs=runs)
    carry(made)
    assert hub.events == ["refused"]
    assert runs.deleted == []


@pytest.mark.parametrize(("code", "reason"), [("disk_full", "disk_full"), ("4xx", "refused"), ("", "refused")])
def test_a_refusal_code_becomes_a_recordable_reason(code: str, reason: str) -> None:
    assert target._reason(code) == reason


def test_an_unexpected_error_of_an_attempt_is_logged_and_the_attempt_forgotten(tmp_path: Path) -> None:
    made, logs = make(tmp_path, Hub([{}]), runs=Runs(tmp_path, refuse=RuntimeError("boom")))
    made.stops[PLACEMENT] = "withdrawn"
    carry(made)
    assert logs == [f"runner.runplace target_failed placement_id={PLACEMENT} error=RuntimeError"]
    assert made.stops == {}


def test_an_attempt_the_hub_no_longer_holds_after_the_admission_deletes_the_vm(tmp_path: Path) -> None:
    hub = Hub([{"state": "cancelled"}])
    runs = Runs(tmp_path)
    made, _logs = make(tmp_path, hub, runs=runs)
    carry(made)
    assert (hub.events, runs.deleted) == (["accepted"], ["run_ended"])


def test_without_the_hubs_go_nothing_runs(tmp_path: Path) -> None:
    hub = Hub([{"state": "accepted"}, {"state": "ended", "go": False}])
    runs = Runs(tmp_path)
    made, logs = make(tmp_path, hub, runs=runs)

    async def received(order: Any, exported: Path) -> dict[str, object]:
        return {"kind": "unit"}

    async def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the job must not run")

    made._receive = received  # type: ignore[method-assign]
    made._run = never  # type: ignore[method-assign]
    carry(made)
    assert hub.events == ["accepted", "started"]
    assert logs == [f"runner.runplace not_started placement_id={PLACEMENT} state=ended"]
    assert runs.deleted == ["run_ended"]


def test_a_result_for_a_source_without_verified_keys_is_not_sealed(tmp_path: Path) -> None:
    hub = Hub([{"state": "accepted"}, {"state": "running", "go": True}, {"state": "ended"}])
    made, logs = make(tmp_path, hub)

    async def received(order: Any, exported: Path) -> dict[str, object]:
        return {"kind": "unit"}

    async def ran(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        made.peer_keys = lambda _device: None  # the source's keys are gone from the log meanwhile
        return {"state": "passed"}

    made._receive = received  # type: ignore[method-assign]
    made._run = ran  # type: ignore[method-assign]
    carry(made)
    assert hub.events == ["accepted", "started", "ended"]
    assert logs == [f"runner.runplace source_unverified placement_id={PLACEMENT}"]
    assert made.kept == set()


@pytest.mark.parametrize("state", ["cancelled", "lost", "ended", "refused", "gone"])
def test_the_lease_report_stops_an_attempt_the_hub_ended(tmp_path: Path, state: str) -> None:
    hub = Hub([{"state": "running"}, {"state": state}])
    made, _logs = make(tmp_path, hub, report_seconds=0.0)

    async def body() -> None:
        alive = asyncio.ensure_future(made._alive(PLACEMENT))
        while PLACEMENT not in made.stops:
            await asyncio.sleep(0)
        alive.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await alive

    asyncio.run(body())
    assert made.stops == {PLACEMENT: state}
    assert hub.events[:2] == ["alive", "alive"]


def test_an_order_from_an_unverified_source_is_not_received(tmp_path: Path) -> None:
    made, _logs = make(tmp_path, Hub([{}]), keys=None)
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None


def test_a_workspace_stream_without_an_order_is_joined_again_until_its_time_passed(tmp_path: Path) -> None:
    sockets = [Socket([stream.PAIRED, stream.DONE]) for _ in range(int(target.TRANSFER_SECONDS // 60) + 2)]
    made, logs = make(tmp_path, Hub([{}]), connect=streams(*sockets))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert logs[0] == f"runner.runplace receive_broken placement_id={PLACEMENT} cause=record_invalid"
    assert len(logs) >= int(target.TRANSFER_SECONDS // 120)


def test_an_order_signed_by_another_device_is_refused(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key(), signer=Ed25519PrivateKey.generate())
    socket = Socket([stream.PAIRED, record])
    made, logs = make(tmp_path, Hub([{}]), connect=streams(socket))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert socket.sent == [stream.REFUSED + b"signature_invalid"]
    assert logs == [f"runner.runplace order_refused placement_id={PLACEMENT} code=signature_invalid"]


def test_a_part_of_another_form_breaks_the_stream(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key())
    sockets = [Socket([stream.PAIRED, record, stream.STORED])] + [
        Socket([stream.PAIRED, stream.DONE]) for _ in range(80)
    ]
    made, logs = make(tmp_path, Hub([{}]), connect=streams(*sockets))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert logs[0] == f"runner.runplace receive_broken placement_id={PLACEMENT} cause=record_invalid"


def test_a_part_that_does_not_open_is_refused(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key())
    socket = Socket([stream.PAIRED, record, stream.part_record(0, b"\x00" * 64)])
    made, _logs = make(tmp_path, Hub([{}]), connect=streams(socket))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert socket.sent[0][:1] == stream.REFUSED


def test_a_transfer_that_ends_before_its_last_part_is_refused(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key())
    socket = Socket([stream.PAIRED, record, stream.DONE])
    made, _logs = make(tmp_path, Hub([{}]), connect=streams(socket))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert socket.sent == [stream.REFUSED + b"header_invalid"]


def test_a_result_nobody_takes_is_offered_until_its_time_passed_and_then_dropped(tmp_path: Path) -> None:
    sockets = [Socket([stream.PAIRED, stream.STORED]), Socket([stream.PAIRED], fail_send=ConnectionError("gone"))]
    made, logs = make(tmp_path, Hub([{}]), connect=streams(*sockets))
    made.kept.add(PLACEMENT)
    asyncio.run(made._offer(PLACEMENT, b"sealed", "sig", seconds=150.0))
    assert logs == [f"runner.runplace result_expired placement_id={PLACEMENT}"]
    assert made.kept == set()
    assert made.runs.store.db.statements == ["DELETE"]


def test_the_cancel_watch_stops_the_job_once_its_attempt_ended() -> None:
    active = SimpleNamespace(cancel=None)
    stops: dict[str, str] = {}

    async def body() -> None:
        watch = asyncio.ensure_future(target._watch(stops, PLACEMENT, active, 0.0))
        await asyncio.sleep(0)
        stops[PLACEMENT] = "withdrawn"
        await asyncio.wait_for(watch, 5)

    asyncio.run(body())
    assert active.cancel == "cancelled"


def test_the_cancel_watch_ends_with_a_job_cancelled_otherwise() -> None:
    active = SimpleNamespace(cancel="timeout")
    asyncio.run(target._watch({PLACEMENT: "withdrawn"}, PLACEMENT, active, 0.0))
    assert active.cancel == "timeout"
