"""The session's side of a placed run (`agent_runner.runplace.source.Source`) against a scripted hub and scripted
streams: every wait ends, every refusal of the hub answers apart, and a result counts only once verified and opened.

The hub is a list of answers of `POST /v1/device/work-start` (and the cancels and closes it was sent); the streams are
the fake sockets of `test_stream_wiring`. The clock moves only by the source's own sleeps.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner import sealfile
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import seal, source, stream
from agent_runner.runplace.source import Keys, Order, Source
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.runplace.test_stream_wiring import CLIENT, Socket

SESSION, TASK, OPERATION, PLACEMENT, TARGET, OWN = (f"0193002d-0000-7000-8000-00000000000{n}" for n in range(1, 7))
ORDER = Order(
    session_id=SESSION,
    task_id=TASK,
    operation_id=OPERATION,
    cpus=1,
    kind="unit",
    command="pytest -q",
    cwd="/workspace",
    timeout_seconds=60,
    digest="d",
)
OWN_KEM = X25519PrivateKey.generate()
TARGET_SIG = Ed25519PrivateKey.generate()
TARGET_KEYS = Keys(
    kem=X25519PrivateKey.generate().public_key().public_bytes_raw(), sig=TARGET_SIG.public_key().public_bytes_raw()
)


def placed(state: str, **extra: Any) -> dict[str, Any]:
    return {"state": "placed", "placement_id": PLACEMENT, "device_id": TARGET, "placement_state": state, **extra}


class Hub:
    """The scripted hub: each poll takes the next answer (the last one repeats); an answer that is an exception is
    raised instead."""

    def __init__(self, answers: list[Any], *, fail: set[str] | None = None) -> None:
        self.answers, self.fail = list(answers), fail or set()
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        self.sent.append((path, dict(body)))
        action = "cancel" if path == source.CANCEL else str(body.get("action"))
        if action in self.fail:
            raise HubTransportError("unreachable")
        if action != "poll":
            return {}
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    def actions(self) -> list[str]:
        return ["cancel:" + body["reason"] if path == source.CANCEL else body["action"] for path, body in self.sent]


def streams(*sockets: Socket) -> Any:
    """A connect that opens the next socket for each stream."""
    queue = list(sockets)

    def connect(url: str, headers: Any) -> Any:
        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Socket]:
            yield queue.pop(0)

        return opened()

    return connect


def make(hub: Hub, *, keys: Keys | None = TARGET_KEYS, connect: Any = None, **extra: Any) -> tuple[Source, list[str]]:
    clock = [0.0]
    logs: list[str] = []

    async def sleep(seconds: float) -> None:
        clock[0] += max(seconds, 1.0)

    made = Source(
        device=OWN,
        post=hub.post,
        client=CLIENT,
        peer_keys=lambda _device: keys,
        kem=OWN_KEM,
        signing=Ed25519PrivateKey.generate(),
        log=logs.append,
        sleep=sleep,
        clock=lambda: clock[0],
        connect=connect or streams(),
        **extra,
    )
    return made, logs


def exported(tmp_path: Path, data: bytes = b"tar of the workspace") -> Path:
    path = tmp_path / "export.tar"
    with sealfile.open_write(path) as out:
        out.write(data)
    return path


def go(made: Source, path: Path, *, stopped: Any = None, record: Any = None) -> Any:
    return asyncio.run(made.run("run-1", ORDER, path, stopped=stopped or (lambda: None), record=record))


def result_record(made: Source, result: Mapping[str, object], *, signer: Ed25519PrivateKey = TARGET_SIG) -> bytes:
    placement = made._fields(ORDER, PLACEMENT, TARGET)
    sealed = seal.seal_result(OWN_KEM.public_key().public_bytes_raw(), placement, result)
    return stream.sealed_record(stream.RESULT, sealed, seal.sign_result(signer, placement, sealed))


def test_a_run_nobody_can_take_in_time_fails_retryable_and_closes_its_start(tmp_path: Path) -> None:
    hub = Hub([{"state": "unplaced", "reason": "busy"}], fail={"close"})
    made, logs = make(hub, queue_seconds=5.0)
    with pytest.raises(OperationFailed) as failed:
        go(made, exported(tmp_path))
    assert (failed.value.code, failed.value.retryable, failed.value.retry_after) == ("timeout", True, 60)
    assert "(busy)" in str(failed.value.message)
    assert hub.actions()[-1] == "close"
    assert logs == ["runner.runplace close_failed error=HubTransportError"]


def test_a_start_the_hub_closed_ends_the_run() -> None:
    made, _logs = make(Hub([{"state": "closed"}]))
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, failed.value.retryable) == ("upstream_error", True)


@pytest.mark.parametrize(("reason", "retryable", "after"), [("wait", True, 60), ("size", False, None)])
def test_a_size_no_device_can_hold_answers_apart(reason: str, retryable: bool, after: int | None) -> None:
    made, _logs = make(Hub([{"state": "impossible", "reason": reason, "message": "x" * 900}]))
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, failed.value.retryable, failed.value.retry_after) == (
        "workvm_unavailable",
        retryable,
        after,
    )
    assert len(str(failed.value.message)) == 400


def test_an_impossible_answer_without_a_message_names_the_size() -> None:
    made, _logs = make(Hub([{"state": "impossible", "reason": "size"}]))
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert failed.value.message == "No device can ever hold this VM size."


def test_a_hub_that_is_away_or_busy_is_asked_again_and_a_refusal_ends_the_run() -> None:
    hub = Hub(
        [HubTransportError("unreachable"), HubRefusal(503, "busy"), HubRefusal(429, "slow"), HubRefusal(403, "no")]
    )
    made, _logs = make(hub)
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, failed.value.retryable) == ("workvm_unavailable", True)
    assert hub.actions() == ["poll"] * 4


def test_a_run_stopped_before_any_attempt_cancels_nothing() -> None:
    hub = Hub([{"state": "unplaced", "reason": "busy"}])
    made, _logs = make(hub)
    assert go(made, Path("unused"), stopped=lambda: "session_ended")["state"] == "cancelled"
    assert hub.sent == []


@pytest.mark.parametrize(("reason", "wire"), [("task_closed", "task_closed"), ("restart", "operation_ended")])
def test_a_run_stopped_after_its_attempt_cancels_it_with_its_reason(reason: str, wire: str, tmp_path: Path) -> None:
    hub = Hub([placed("placed")], fail={"cancel"})
    made, logs = make(hub)
    calls = iter([None, reason])
    ended = go(made, exported(tmp_path), stopped=lambda: next(calls))
    assert (ended["state"], ended["reason"]) == ("cancelled", reason)
    assert hub.actions() == ["poll", "cancel:" + wire]
    assert logs == ["runner.runplace cancel_failed error=HubTransportError"]


def test_a_duplicate_start_never_runs_twice() -> None:
    made, _logs = make(Hub([placed("accepted", duplicate=True)]))
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, "does not run twice" in str(failed.value.message)) == ("upstream_error", True)


def test_a_target_without_verified_keys_gets_no_order_and_the_transfer_ends(tmp_path: Path) -> None:
    hub = Hub([placed("accepted")])
    made, logs = make(hub, keys=None)
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "transfer_failed")
    assert hub.actions() == ["poll"] * (source.TRANSFERS + 1) + ["cancel:operation_ended"]
    assert logs == [f"runner.runplace target_unverified placement_id={PLACEMENT} device_id={TARGET}"] * source.TRANSFERS


def test_an_empty_workspace_is_never_sent(tmp_path: Path) -> None:
    made, _logs = make(Hub([placed("accepted")]))
    with pytest.raises(OperationFailed) as failed:
        go(made, exported(tmp_path, b""))
    assert (failed.value.code, failed.value.message) == ("upstream_error", "The exported workspace is empty.")


def test_an_attempt_running_past_its_time_and_margin_is_lost(tmp_path: Path) -> None:
    hub = Hub([placed("running")])
    made, _logs = make(hub)
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert hub.actions()[-1] == "cancel:operation_ended"
    polls = hub.actions().count("poll")
    assert polls * source.FOLLOW_POLL > ORDER.timeout_seconds + source.RUN_MARGIN


def test_an_attempt_lost_at_the_hub_ends_the_run() -> None:
    made, logs = make(Hub([placed("lost")]))
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert logs == [f"runner.runplace lost placement_id={PLACEMENT} device_id={TARGET}"]


def test_a_transfer_the_target_refuses_or_breaks_is_begun_again_and_bounded(tmp_path: Path) -> None:
    sockets = [
        Socket([stream.PAIRED, stream.REFUSED + b'{"code":"peer text"}']),
        Socket([stream.PAIRED, b"Z"]),
        Socket([stream.PAIRED], fail_send=ConnectionError("gone")),
        Socket([stream.PAIRED, stream.REFUSED]),
        Socket([stream.PAIRED, stream.REFUSED]),
    ]
    hub = Hub([placed("accepted")])
    made, logs = make(hub, connect=streams(*sockets))
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "transfer_failed")
    head = f"runner.runplace transfer_refused placement_id={PLACEMENT}"
    assert logs[:2] == [f"{head} record=refused", f"{head} record=other"]
    assert logs[2].startswith(f"runner.runplace transfer_broken placement_id={PLACEMENT} cause=")
    assert not any("peer text" in line for line in logs)
    assert hub.actions()[-1] == "cancel:operation_ended"


def test_a_transfer_and_its_result_in_order_are_recorded_before_the_target_learns_it(tmp_path: Path) -> None:
    hub = Hub([placed("accepted"), placed("running"), placed("ended")])
    seen: list[Any] = []

    async def placed_at(run_id: str, placement: str) -> None:
        seen.append(("placed", run_id, placement))

    made, logs = make(hub, placed=placed_at)
    transfer = Socket([stream.PAIRED, stream.STORED])
    result = Socket([stream.PAIRED, result_record(made, {"state": "passed", "exit_code": 0})])
    made.connect = streams(transfer, result)

    async def record(found: Mapping[str, Any]) -> None:
        seen.append(("recorded", dict(found), list(result.sent)))

    assert go(made, exported(tmp_path, b"x" * (seal.PART_BYTES + 5)), record=record)["state"] == "passed"
    assert seen == [("placed", "run-1", PLACEMENT), ("recorded", {"state": "passed", "exit_code": 0}, [])]
    assert result.sent == [stream.TAKEN]
    assert [message[:1] for message in transfer.sent] == [stream.ORDER, stream.PART, stream.PART, stream.DONE]
    assert logs[0].startswith(f"runner.runplace transferred placement_id={PLACEMENT} device_id={TARGET} bytes=")


def test_an_attempt_the_hub_cancelled_ends_the_run() -> None:
    made, _logs = make(Hub([placed("cancelled")]))
    assert go(made, Path("unused"))["state"] == "cancelled"


def test_a_result_of_a_target_without_verified_keys_is_not_taken() -> None:
    made, _logs = make(Hub([placed("ended")]), keys=None)
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")


def test_a_result_stream_with_another_record_is_asked_again_until_the_result_is_lost() -> None:
    sockets = [Socket([stream.PAIRED, stream.STORED]) for _ in range(400)]
    made, logs = make(Hub([placed("ended")]), connect=streams(*sockets))
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "result_lost")
    assert logs[0] == f"runner.runplace result_broken placement_id={PLACEMENT} cause=record_invalid"
    assert logs[-1] == f"runner.runplace result_lost placement_id={PLACEMENT}"


def test_a_result_signed_by_another_device_is_refused() -> None:
    made, logs = make(Hub([placed("ended")]))
    socket = Socket([stream.PAIRED, result_record(made, {"state": "passed"}, signer=Ed25519PrivateKey.generate())])
    made.connect = streams(socket)
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert logs == [f"runner.runplace result_refused placement_id={PLACEMENT} code=signature_invalid"]
    assert socket.sent == []


def test_a_verified_result_without_a_store_is_taken_and_acknowledged() -> None:
    made, _logs = make(Hub([placed("ended")]))
    socket = Socket([stream.PAIRED, result_record(made, {"state": "passed", "exit_code": 0})])
    made.connect = streams(socket)
    assert go(made, Path("unused")) == {"state": "passed", "exit_code": 0}
    assert socket.sent == [stream.TAKEN]
