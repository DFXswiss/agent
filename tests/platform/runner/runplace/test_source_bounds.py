"""The session's side of a placed run (`agent_runner.runplace.source.Source`) against a scripted hub and scripted
streams: every refusal of the hub answers apart, every wait follows the hub's states (rule E-76: the device keeps no
count or time limit of its own over the run), and a result counts only once verified and opened.

The hub is a list of answers of `POST /v1/device/work-start` (and the cancels and closes it was sent); the streams are
scripted ends of a phase. The clock moves only by the source's own sleeps.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner import bulkio, sealfile
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.operations import pipeline
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import seal, source, stream
from agent_runner.runplace.source import Keys, Order, Source
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..held import no_frame_kept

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


class End:
    """A scripted end of a phase: `recv` gives the next item (an exception is raised), then the stream ends."""

    def __init__(self, incoming: list[Any], *, fail_send: Exception | None = None) -> None:
        self.incoming, self.fail_send = list(incoming), fail_send
        self.sent: list[bytes | str] = []

    async def send(self, message: bytes | str) -> None:
        if self.fail_send is not None:
            raise self.fail_send
        self.sent.append(message)

    async def recv(self) -> bytes | str:
        if not self.incoming:
            raise stream.StreamBroken("socket_closed")
        item = self.incoming.pop(0)
        if isinstance(item, Exception):
            raise item
        return cast(bytes | str, item)


def streams(*ends: End) -> Any:
    """A connect that opens the next end for each phase (and records what it was asked for)."""
    queue = list(ends)

    def connect(placement: str, phase: str, role: str) -> Any:
        assert (placement, role) == (PLACEMENT, "source")

        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[End]:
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
        client=None,
        peer_keys=lambda _device, _org: keys,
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


def go(made: Source, path: Path, *, stopped: Any = None, record: Any = None, order: Order = ORDER) -> Any:
    return asyncio.run(made.run("run-1", order, path, stopped=stopped or (lambda: None), record=record))


def result_record(made: Source, result: Mapping[str, object], *, signer: Ed25519PrivateKey = TARGET_SIG) -> bytes:
    placement = made._fields(ORDER, PLACEMENT, TARGET)
    sealed = seal.seal_result(OWN_KEM.public_key().public_bytes_raw(), placement, result)
    return stream.sealed_record(stream.RESULT, sealed, seal.sign_result(signer, placement, sealed))


def test_a_run_nobody_can_take_in_time_fails_retryable_and_closes_its_start(tmp_path: Path) -> None:
    hub = Hub([{"state": "unplaced", "reason": "busy"}], fail={"close"})
    made, logs = make(hub, queue_seconds=5.0)
    with pytest.raises(OperationFailed) as failed:
        go(made, exported(tmp_path))
    assert (failed.value.code, failed.value.retryable) == ("timeout", True)
    # red before (60): the pipeline repeated the run by itself, so the wait went on past the end the session read
    assert failed.value.retry_after is not None
    assert failed.value.retry_after > pipeline.RETRY_AFTER_MAX_S
    assert "(busy)" in str(failed.value.message)
    assert hub.actions()[-1] == "close"
    assert logs == ["runner.runplace close_failed error=HubTransportError"]


def test_a_run_no_device_takes_yet_tells_why_and_until_when() -> None:
    """Red before: the session of a run the hub places read a bare `pending`, and after the wait only `(disk)`."""
    heard: list[tuple[str, str | None, float]] = []
    pending = {"state": "unplaced", "reason": "pending", "poll_after_ms": 250}
    hub = Hub([pending, {"state": "unplaced", "reason": "disk"}, placed("placed"), placed("lost")])
    made, _logs = make(hub, queue_seconds=10.0, wall=lambda: 1000.0, wait_said=lambda *said: heard.append(said))
    order = dataclasses.replace(ORDER, cpus=4, declared={"cpus": 4, "memory_mib": 6144, "disk_gib": 60})
    assert go(made, Path("unused"), order=order)["reason"] == "vm_lost"
    sentence = (
        "Waiting for a device that takes the test run: no device of the workgroup has the disk for it now."
        " The run needs 4 cores, 6.0 GiB of memory, 60 GiB of disk."
    )
    # `pending` is no wait for room; the end is the queue's bound, one second of which has passed
    assert heard[0] == (OPERATION, sentence, 1009.0)
    assert {said for _operation, said, _end in heard[1:]} == {None}

    made, _logs = make(Hub([{"state": "unplaced", "reason": "disk"}]), queue_seconds=5.0)
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"), order=order)
    assert failed.value.message == f"No device could take the test run in time (disk). {sentence}"


@pytest.mark.parametrize("ends", ["stopped", "refused"])
def test_a_run_that_ends_while_it_waits_leaves_no_sentence_behind(ends: str) -> None:
    heard: list[str | None] = []
    closed: list[bool] = []
    hub = Hub([{"state": "unplaced", "reason": "busy"}, HubRefusal(403, "no")])

    def told(_operation: str, said: str | None, _end: float) -> None:
        heard.append(said)
        closed.append("close" in hub.actions())

    made, _logs = make(hub, wait_said=told)
    if ends == "stopped":
        calls = iter([None, "session_ended"])
        go(made, Path("unused"), stopped=lambda: next(calls))
    else:
        with pytest.raises(OperationFailed):
            go(made, Path("unused"))
    assert heard[0] is not None
    assert set(heard[1:]) == {None}
    assert closed[1] is False  # the sentence goes before the requests that end the ticket, not after them


def test_every_reason_the_hub_gives_a_run_has_its_words() -> None:
    """A reason this runner does not know is named as it is."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - only this test compares both sides

    assert set(source.UNPLACED) == set(starts.REASONS) - {starts.MOVING}  # a run's task never moves for it
    assert starts.PENDING == source.PENDING
    assert "the hub names the reason new_one." in source.why_unplaced("new_one", ORDER)
    given = "the platform gives a test VM of that size."
    assert source.why_unplaced("busy", ORDER).endswith(f" The run needs 1 core, the memory and disk {given}")
    declared = dataclasses.replace(ORDER, declared={"cpus": 1, "memory_mib": 2048, "disk_gib": None})
    assert source.why_unplaced("busy", declared).endswith(f" 1 core, 2.0 GiB of memory, the disk {given}")


def test_a_wait_during_a_rollout_does_not_count_and_a_stop_after_it_closes_the_ticket_once() -> None:
    """Review 2 of #3315: while the hub answers `rollout`, the run's own bound of a wait counts from that answer, so a
    rollout longer than the bound ends no run; the usual wait after it goes on until the run is stopped."""
    rollout = {"state": "unplaced", "reason": "ineligible", "rollout": True}
    hub = Hub([rollout] * 10 + [{"state": "unplaced", "reason": "busy"}])
    until: list[float] = []
    made: source.Source

    def told(_operation: str, said: str | None, end: float) -> None:
        until.extend([] if said is None else [end])

    made, logs = make(hub, queue_seconds=5.0, poll=1.0, wall=lambda: 1000.0 + made.clock(), wait_said=told)
    ended = go(made, Path("unused"), stopped=lambda: "session_ended" if len(hub.sent) == 13 else None)
    assert (ended["state"], ended["reason"]) == ("cancelled", "session_ended")
    assert made.clock() == 13.0  # the bound without the rollout was 5.0, and 14.0 is the one from its last answer
    assert until[0] < until[-1] == 1014.0  # the session reads the end that moved
    assert hub.actions() == [*["poll"] * 13, "close"]
    assert logs == []


def test_a_run_the_hub_judges_right_after_its_answer_is_asked_again_when_the_hub_says() -> None:
    """ML-19: an `unplaced` with `poll_after_ms` is asked again after that time, every other one after `poll`."""
    hub = Hub(
        [
            {"state": "unplaced", "reason": "pending", "poll_after_ms": 250},
            {"state": "unplaced", "reason": "busy"},
            {"state": "closed"},
        ]
    )
    made, _logs = make(hub)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    made.sleep = sleep
    with pytest.raises(OperationFailed):
        go(made, Path("unused"))
    assert slept == [0.25, made.poll]


def test_the_work_start_names_the_operation_and_the_declaration() -> None:
    hub = Hub([{"state": "closed"}])
    made, _logs = make(hub)
    declared = {"cpus": 4, "memory_mib": None, "disk_gib": 60}
    order = Order(**{**ORDER.__dict__, "cpus": 4, "declared": declared})
    with pytest.raises(OperationFailed):
        go(made, Path("unused"), order=order)
    (_path, body), _closed = hub.sent
    assert {key: body[key] for key in ("kind", "cpus", "operation_id", "declared")} == {
        "kind": "run",
        "cpus": 4,
        "operation_id": OPERATION,
        "declared": declared,
    }


def test_a_start_the_hub_closed_ends_the_run() -> None:
    made, _logs = make(Hub([{"state": "closed"}]))
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, failed.value.retryable) == ("upstream_error", True)


@pytest.mark.parametrize(("reason", "retryable", "after"), [("wait", True, 61.0), ("size", False, None)])
def test_a_size_no_device_can_hold_answers_apart(reason: str, retryable: bool, after: float | None) -> None:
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


def test_a_model_access_the_hub_refuses_is_a_fault_of_the_parameters() -> None:
    """ADR-2970: the hub's sentence reaches the session, and the same request again would be refused again."""
    made, _logs = make(Hub([{"state": "impossible", "reason": "model", "message": "model-x is not allowed."}]))
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, failed.value.retryable, failed.value.message) == (
        "params_invalid",
        False,
        "model-x is not allowed.",
    )


def test_a_hub_that_is_away_or_busy_is_asked_again_and_a_refusal_ends_the_run() -> None:
    hub = Hub(
        [HubTransportError("unreachable"), HubRefusal(503, "busy"), HubRefusal(429, "slow"), HubRefusal(403, "no")]
    )
    made, _logs = make(hub)
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, failed.value.retryable) == ("workvm_unavailable", True)
    assert hub.actions() == [*["poll"] * 4, "close"]


SILENT = [HubRefusal(400, "request_invalid"), {"state": "closed"}]
"""A hub that answers the ticket no more: its switch went off, or it closed the ticket."""


@pytest.mark.parametrize("silent", SILENT)
@pytest.mark.parametrize("state", ["running", "ended"])
def test_a_command_that_started_is_never_tried_again_when_the_hub_answers_no_more(state: str, silent: Any) -> None:
    """Red before: the run failed retryable, and the operation's next attempt ran the command a second time on the
    session's own device. It ends as one whose target the hub lost after the start."""
    hub = Hub([placed(state), silent])
    made, _logs = make(hub, connect=streams(End([])))
    ended = go(made, Path("unused"))
    lost, _logs = make(Hub([placed("running"), placed("lost")]))
    assert ended == go(lost, Path("unused"))
    assert (ended["state"], ended["reason"], ended["tail"]) == ("error", "vm_lost", source.MAY_HAVE_RUN)
    assert hub.actions() == ["poll", "poll", "cancel:operation_ended", "close"]


@pytest.mark.parametrize("silent", SILENT)
@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_command_that_cannot_have_started_may_be_tried_again(tmp_path: Path, state: str, silent: Any) -> None:
    """The target never got the whole workspace: without its last record nothing starts."""
    made, _logs = make(Hub([placed(state), silent]), connect=streams(End([], fail_send=stream.StreamBroken("gone"))))
    with pytest.raises(OperationFailed) as failed:
        go(made, exported(tmp_path))
    assert failed.value.retryable


@pytest.mark.parametrize("silent", SILENT)
def test_a_workspace_that_was_sent_whole_may_have_started_its_command(tmp_path: Path, silent: Any) -> None:
    """The target has not answered `S`, and the hub's last word was `accepted`: unknown, so never a second start."""
    made, _logs = make(Hub([placed("accepted"), silent]), connect=streams(End([])))
    assert go(made, exported(tmp_path))["reason"] == "vm_lost"


@pytest.mark.parametrize("silent", SILENT)
def test_a_new_attempt_says_that_the_one_before_never_started(tmp_path: Path, silent: Any) -> None:
    """The hub places a run again only after an attempt that ended before its start."""
    again = {**placed("placed"), "placement_id": OWN}
    made, _logs = make(Hub([placed("accepted"), again, silent]), connect=streams(End([])))
    with pytest.raises(OperationFailed) as failed:
        go(made, exported(tmp_path))
    assert failed.value.retryable


@pytest.mark.parametrize("begun", [False, True])
def test_a_run_taken_up_after_a_restart_may_have_started_its_command(begun: bool) -> None:
    """`begun`: the hub had named an attempt before the restart, and this runner has not heard of it since."""
    made, _logs = make(Hub([HubRefusal(400, "request_invalid")]))
    run = made.run("run-1", ORDER, Path("unused"), stopped=lambda: None, begun=begun)
    if begun:
        assert asyncio.run(run)["reason"] == "vm_lost"
        return
    with pytest.raises(OperationFailed) as failed:
        asyncio.run(run)
    assert failed.value.retryable


@pytest.mark.parametrize(
    ("answers", "sent", "unstarted"),
    [
        ([placed("accepted"), HubRefusal(400, "request_invalid")], False, True),
        ([{"state": "unplaced", "reason": "busy"}], False, True),
        ([placed("accepted"), {"state": "unplaced", "reason": "busy"}], True, False),
        ([placed("accepted"), {"state": "impossible", "reason": "wait"}], True, True),
        ([placed("lost", duplicate=True)], False, False),
    ],
    ids=["never sent", "never placed", "sent, then no word", "ended by the hub", "another start"],
)
def test_a_failed_run_says_whether_its_command_is_proven_never_to_have_started(
    tmp_path: Path, answers: list[Any], sent: bool, unstarted: bool
) -> None:
    """The proofs are a closed list; what is not on it is none, whatever the failure's code says."""
    end = End([], fail_send=None if sent else stream.StreamBroken("gone"))
    made, _logs = make(Hub(answers), connect=streams(end), queue_seconds=5.0)
    with pytest.raises(OperationFailed):
        go(made, exported(tmp_path))
    assert made.unstarted is unstarted


def test_a_target_that_still_waits_for_a_workspace_that_is_gone_never_started(tmp_path: Path) -> None:
    """Also for a run taken up after a restart, whose command may have started for all this runner knew."""
    made, _logs = make(Hub([placed("accepted")]), connect=streams(End([])))
    with pytest.raises(OperationFailed) as failed:
        asyncio.run(made.run("run-1", ORDER, tmp_path / "gone.tar", stopped=lambda: None, begun=True))
    assert (failed.value.message, made.unstarted) == (source.GONE, True)


def test_a_failure_nobody_foresaw_after_the_start_proves_nothing(tmp_path: Path) -> None:
    """The store fails while the target's result is recorded: the command ran."""

    async def fails(_result: Mapping[str, Any]) -> None:
        raise RuntimeError("the store is away")

    hub = Hub([placed("ended")])
    made, _logs = make(hub)
    made.connect = streams(End([result_record(made, {"state": "passed", "exit_code": 0})]))
    with pytest.raises(RuntimeError):
        go(made, exported(tmp_path), record=fails)
    assert made.unstarted is False


def test_a_run_stopped_before_its_first_ask_sends_nothing() -> None:
    hub = Hub([{"state": "unplaced", "reason": "busy"}])
    made, _logs = make(hub)
    assert go(made, Path("unused"), stopped=lambda: "session_ended")["state"] == "cancelled"
    assert hub.sent == []


@pytest.mark.parametrize("fails", [False, True])
def test_a_run_stopped_while_it_waits_closes_its_ticket(fails: bool) -> None:
    """The hub may have placed the run after its last answer (ML-19), so the ticket is closed although the source knows
    no attempt; a close that fails is logged, and the hub's lease ends the ticket."""
    hub = Hub([{"state": "unplaced", "reason": "pending", "poll_after_ms": 250}], fail={"close"} if fails else None)
    made, logs = make(hub)
    calls = iter([None, "session_ended"])
    ended = go(made, Path("unused"), stopped=lambda: next(calls))
    assert (ended["state"], ended["reason"]) == ("cancelled", "session_ended")
    assert hub.actions() == ["poll", "close"]
    assert hub.sent[1][1] == {**hub.sent[0][1], "action": "close"}  # the same ticket
    assert logs == (["runner.runplace close_failed error=HubTransportError"] if fails else [])


@pytest.mark.parametrize("away", [HubTransportError("unreachable"), HubRefusal(503, "busy")])
def test_a_run_stopped_while_the_hub_is_away_is_not_asked_for_again(away: Exception) -> None:
    hub = Hub([away, {"state": "unplaced", "reason": "busy"}])
    made, _logs = make(hub)
    calls = iter([None, "session_ended"])
    ended = go(made, Path("unused"), stopped=lambda: next(calls))
    assert (ended["state"], ended["reason"]) == ("cancelled", "session_ended")
    assert hub.actions() == ["poll", "close"]


@pytest.mark.parametrize("cancels", [1, 2])
@pytest.mark.parametrize("reason", ["session_ended", None])
@pytest.mark.parametrize("known", [False, True])
def test_a_cancel_of_the_daemon_during_the_end_loses_no_request(known: bool, reason: str | None, cancels: int) -> None:
    """The run ends by a stop (`reason`) or by a cancel of the daemon (None), and the daemon cancels it while the first
    request of that end is on its way: the run ends only after both requests, each sent once, so no request is left to
    the daemon's sweep of stray tasks (`agent_runner.lifecycle`)."""
    hub = Hub([placed("placed") if known else {"state": "unplaced", "reason": "pending", "poll_after_ms": 250}])
    made, _logs = make(hub)

    async def scene() -> None:
        waits, ending, answers = (asyncio.Event() for _ in range(3))

        async def sleep(_seconds: float) -> None:
            waits.set()
            if reason is None:
                await asyncio.Event().wait()

        async def post(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            if body.get("action") != "poll":
                ending.set()
                await answers.wait()
            return await hub.post(path, body)

        made.sleep, made.post = sleep, post
        running = asyncio.ensure_future(
            made.run("run-1", ORDER, Path("unused"), stopped=lambda: reason if waits.is_set() else None)
        )
        await waits.wait()
        if reason is None:
            running.cancel()
        await ending.wait()
        for _ in range(cancels):
            running.cancel()
            for _ in range(5):
                await asyncio.sleep(0)
            assert not running.done()
        answers.set()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(asyncio.wait_for(scene(), 5))
    assert hub.actions() == ["poll", *([f"cancel:{reason or 'operation_ended'}"] if known else []), "close"]


def test_a_stop_of_the_daemon_that_cancels_the_end_itself_ends_the_run() -> None:
    """The daemon's last sweep cancels the task of the end as well, so a hub that never answers holds no stop."""
    made, _logs = make(Hub([{"state": "unplaced", "reason": "busy"}]))

    async def scene() -> None:
        ending, before = asyncio.Event(), asyncio.all_tasks()

        async def post(_path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            if body["action"] == "poll":
                return {"state": "unplaced", "reason": "busy"}
            ending.set()
            await asyncio.Event().wait()
            return {}

        made.post = post
        calls = iter([None, "session_ended"])
        running = asyncio.ensure_future(made.run("run-1", ORDER, Path("unused"), stopped=lambda: next(calls)))
        await ending.wait()
        for task in asyncio.all_tasks() - before:
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(asyncio.wait_for(scene(), 5))


@pytest.mark.parametrize(("reason", "wire"), [("task_closed", "task_closed"), ("restart", "operation_ended")])
def test_a_run_stopped_after_its_attempt_cancels_it_with_its_reason(reason: str, wire: str, tmp_path: Path) -> None:
    hub = Hub([placed("placed")], fail={"cancel"})
    made, logs = make(hub)
    calls = iter([None, reason])
    ended = go(made, exported(tmp_path), stopped=lambda: next(calls))
    assert (ended["state"], ended["reason"]) == ("cancelled", reason)
    assert hub.actions() == ["poll", "cancel:" + wire, "close"]  # the close ends the attempt when the cancel fails
    assert logs == ["runner.runplace cancel_failed error=HubTransportError"]


@pytest.mark.parametrize(
    ("state", "message"), [("accepted", source.CARRIED), ("lost", source.STARTED), ("cancelled", source.STARTED)]
)
def test_a_duplicate_start_never_runs_twice_and_says_what_became_of_the_other(state: str, message: str) -> None:
    """The attempt belongs to the other start's ticket, so only the ticket of this one ends."""
    hub = Hub([placed(state, duplicate=True)])
    made, _logs = make(hub)
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert (failed.value.code, failed.value.retryable, failed.value.message) == ("upstream_error", False, message)
    assert hub.actions() == ["poll", "close"]


@pytest.mark.parametrize("goes_on", [True, False])
def test_a_daemon_that_stops_leaves_the_attempt_alone_only_where_the_ticket_is_kept(goes_on: bool) -> None:
    """PR 3021: the next daemon asks with the same ticket and finds the attempt; without it nobody follows the run."""
    hub = Hub([placed("running")])
    made, _logs = make(hub)
    made.sleep = lambda _seconds: asyncio.sleep(0)

    async def main() -> None:
        run = made.run("run-1", ORDER, Path("unused"), stopped=lambda: None, ticket="a" * 16, goes_on=goes_on)
        task = asyncio.ensure_future(run)
        while len(hub.sent) < 3:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    ended = [action for action in hub.actions() if action != "poll"]
    assert ended == ([] if goes_on else ["cancel:operation_ended", "close"])
    assert {body["ticket"] for path, body in hub.sent if path == source.WORK_START} == {"a" * 16}


def test_a_wait_during_a_rollout_does_not_count_for_the_queue() -> None:
    """PR 3021: the hub says that a rollout holds the device closed; the queue's bound counts from its end."""
    waits = {"state": "unplaced", "reason": "ineligible"}
    hub = Hub([{**waits, "rollout": True}] * 50 + [waits, placed("lost")])
    made, _logs = make(hub, queue_seconds=10.0)
    assert go(made, Path("unused"))["reason"] == "vm_lost"
    made, _logs = make(Hub([waits]), queue_seconds=10.0)
    with pytest.raises(OperationFailed) as failed:
        go(made, Path("unused"))
    assert failed.value.code == "timeout"


def test_a_workspace_that_is_gone_ends_the_attempt_before_its_start(tmp_path: Path) -> None:
    """A run taken up after a restart whose workspace could not be kept, while the attempt still waits for it."""
    hub = Hub([placed("accepted")])
    made, _logs = make(hub, connect=streams(End([])))  # the target joins: it waits for the workspace
    with pytest.raises(OperationFailed) as failed:
        go(made, tmp_path / "gone.tar")
    assert (failed.value.code, failed.value.retryable, failed.value.message) == ("upstream_error", True, source.GONE)
    assert hub.actions()[-2:] == ["cancel:operation_ended", "close"]


def test_a_target_that_holds_the_workspace_already_is_never_cancelled_because_it_is_gone_here(tmp_path: Path) -> None:
    """Between the target's `S` and its `started` the hub still says `accepted`: the target does not join the stream
    any more, and a cancel would end a run that is about to start."""
    hub = Hub([placed("accepted"), placed("accepted"), placed("running"), placed("lost")])
    made, logs = make(hub)
    assert go(made, tmp_path / "gone.tar")["reason"] == "vm_lost"
    assert hub.actions() == ["poll"] * 4
    assert sum("workspace_gone" in line for line in logs) == 2


def test_a_target_without_verified_keys_gets_no_order_and_the_hub_decides_the_end(tmp_path: Path) -> None:
    """The source sends nothing to a device it cannot verify and keeps no count of its own: the hub's transfer window
    ends the attempt (`lost`), and the run ends `vm_lost` without a cancel of the source."""
    hub = Hub([placed("accepted"), placed("accepted"), placed("accepted"), placed("lost")])
    made, logs = make(hub, keys=None)
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert hub.actions() == ["poll"] * 4
    unverified = f"runner.runplace target_unverified placement_id={PLACEMENT} device_id={TARGET}"
    assert logs == [unverified] * 3 + [f"runner.runplace lost placement_id={PLACEMENT} device_id={TARGET}"]


def test_an_empty_workspace_is_never_sent(tmp_path: Path) -> None:
    made, _logs = make(Hub([placed("accepted")]))
    with pytest.raises(OperationFailed) as failed:
        go(made, exported(tmp_path, b""))
    assert (failed.value.code, failed.value.message) == ("upstream_error", "The exported workspace is empty.")


def test_a_running_attempt_is_followed_until_the_hub_ends_it(tmp_path: Path) -> None:
    """However long the attempt runs, the source keeps following it - the target's own time limit and the hub's lease
    end it - and cancels nothing by a clock of its own."""
    hub = Hub([placed("running")] * 500 + [placed("lost")])
    made, _logs = make(hub)
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert "cancel:operation_ended" not in hub.actions()
    assert hub.actions().count("poll") == 501


def test_an_attempt_lost_at_the_hub_ends_the_run() -> None:
    made, logs = make(Hub([placed("lost")]))
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert logs == [f"runner.runplace lost placement_id={PLACEMENT} device_id={TARGET}"]


def test_a_transfer_the_target_refuses_or_breaks_is_begun_again_while_the_hub_keeps_the_attempt(
    tmp_path: Path,
) -> None:
    ends = [
        End([stream.REFUSED + b'{"code":"peer text"}']),
        End([b"Z"]),
        End([], fail_send=ConnectionError("gone")),
        End([stream.REFUSED]),
    ]
    hub = Hub([placed("accepted")] * 4 + [placed("lost")])
    made, logs = make(hub, connect=streams(*ends))
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    head = f"runner.runplace transfer_refused placement_id={PLACEMENT}"
    assert logs[:2] == [f"{head} record=refused", f"{head} record=other"]
    assert logs[2].startswith(f"runner.runplace transfer_broken placement_id={PLACEMENT} cause=")
    assert not any("peer text" in line for line in logs)
    assert "cancel:operation_ended" not in hub.actions()


def test_a_transfer_and_its_result_in_order_are_recorded_before_the_target_learns_it(tmp_path: Path) -> None:
    hub = Hub([placed("accepted"), placed("running"), placed("ended")])
    seen: list[Any] = []

    async def placed_at(run_id: str, placement: str) -> None:
        seen.append(("placed", run_id, placement))

    made, logs = make(hub, placed=placed_at)
    transfer = End([stream.STORED])
    result = End([result_record(made, {"state": "passed", "exit_code": 0})])
    made.connect = streams(transfer, result)

    async def record(found: Mapping[str, Any]) -> None:
        seen.append(("recorded", dict(found), list(result.sent)))

    assert go(made, exported(tmp_path, b"x" * (seal.PART_BYTES + 5)), record=record)["state"] == "passed"
    assert seen == [("placed", "run-1", PLACEMENT), ("recorded", {"state": "passed", "exit_code": 0}, [])]
    assert result.sent == [stream.TAKEN]
    assert [message[:1] for message in transfer.sent] == [stream.ORDER, stream.PART, stream.PART, stream.DONE]
    assert logs[0].startswith(f"runner.runplace transferred placement_id={PLACEMENT} device_id={TARGET} bytes=")


@pytest.mark.parametrize("reason", [None, "operation_ended", "session_ended"])
def test_an_attempt_the_hub_cancelled_ends_the_run(reason: str | None) -> None:
    made, _logs = make(Hub([placed("cancelled", reason=reason)]))
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"], ended["tail"]) == ("cancelled", "cancelled", "")


def test_a_run_the_switch_cut_off_is_lost_also_when_it_is_on_again_before_the_next_ask() -> None:
    """Red before: the source missed the time the switch was off and answered `cancelled`, though nobody had cancelled
    the run."""
    hub = Hub([placed("running"), placed("cancelled", reason=source.SWITCHED_OFF)])
    made, logs = make(hub)
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"], ended["tail"]) == ("error", "vm_lost", source.MAY_HAVE_RUN)
    assert logs == [f"runner.runplace lost placement_id={PLACEMENT} device_id={TARGET}"]


def test_a_result_of_a_target_without_verified_keys_is_not_taken() -> None:
    made, _logs = make(Hub([placed("ended")]), keys=None)
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")


def test_a_result_stream_with_another_record_is_asked_again_until_the_hub_says_the_result_expired() -> None:
    ends = [End([stream.STORED]) for _ in range(4)]
    hub = Hub([placed("ended")] * 3 + [placed("ended", reason=source.RESULT_EXPIRED)])
    made, logs = make(hub, connect=streams(*ends))
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "result_lost")
    assert logs[0] == f"runner.runplace result_broken placement_id={PLACEMENT} cause=record_invalid"
    assert logs[-1] == f"runner.runplace result_lost placement_id={PLACEMENT}"
    assert hub.actions().count("poll") == 4


def test_a_result_signed_by_another_device_is_refused() -> None:
    made, logs = make(Hub([placed("ended")]))
    end = End([result_record(made, {"state": "passed"}, signer=Ed25519PrivateKey.generate())])
    made.connect = streams(end)
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert logs == [f"runner.runplace result_refused placement_id={PLACEMENT} code=signature_invalid"]
    assert end.sent == []


def test_a_recorded_result_whose_acknowledgement_breaks_ends_the_run_once() -> None:
    """Review 2 of #1776 on 56ee392: the socket ends after `record` stored the result but before `T` reaches the
    target (a restart of the hub ends every socket). The source answers the recorded result all the same: the run ends
    once, `record` never runs a second time, and the source asks the hub no more."""
    hub = Hub([placed("ended")])
    made, logs = make(hub)
    end = End(
        [result_record(made, {"state": "passed", "exit_code": 0})], fail_send=stream.StreamBroken("socket_closed")
    )
    made.connect = streams(end)
    recorded: list[Any] = []

    async def record(found: Mapping[str, Any]) -> None:
        recorded.append(dict(found))

    assert go(made, Path("unused"), record=record) == {"state": "passed", "exit_code": 0}
    assert recorded == [{"state": "passed", "exit_code": 0}]
    assert hub.actions().count("poll") == 1
    assert logs == [f"runner.runplace result_untaken placement_id={PLACEMENT} cause=socket_closed"]


def test_a_verified_result_without_a_store_is_taken_and_acknowledged() -> None:
    made, _logs = make(Hub([placed("ended")]))
    end = End([result_record(made, {"state": "passed", "exit_code": 0})])
    made.connect = streams(end)
    assert go(made, Path("unused")) == {"state": "passed", "exit_code": 0}
    assert end.sent == [stream.TAKEN]


def test_the_workspace_is_offered_on_every_answer_that_the_attempt_waits_for_it(tmp_path: Path) -> None:
    """While the hub answers that the attempt waits for its workspace, the source offers it - also after a target's
    `S`, since a target that lost it (a restart, a start report that failed) asks again; no time of the device decides
    when, and nothing runs without the hub's one `go`."""
    hub = Hub([placed("accepted")] * 5 + [placed("lost")])
    ends = [End([stream.STORED]) for _ in range(5)]
    made, _logs = make(hub, connect=streams(*ends))
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert all(end.sent and end.sent[0][:1] == stream.ORDER for end in ends)


def test_the_source_keeps_its_ticket_while_the_workspace_streams(tmp_path: Path) -> None:
    """A transfer may take longer than the ticket's lease (a large workspace, the wait for `S`): the source asks for its
    ticket every `poll` seconds meanwhile, so the hub keeps the target booked with the run's VM and knows the source
    holds the run; the asks stop with the transfer, and a failed ask only logs."""
    hub = Hub([placed("accepted"), placed("lost")], fail=set())
    polls_seen = asyncio.Event()

    class Slow(End):
        async def recv(self) -> bytes | str:
            await polls_seen.wait()  # `S` comes only after the source asked for its ticket during the stream
            return await super().recv()

    async def counting(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        answer = await Hub.post(hub, path, body)
        if hub.actions().count("poll") >= 4:
            polls_seen.set()
        if hub.actions().count("poll") == 3:
            raise HubTransportError("unreachable")  # one failed keep ask: logged, the stream goes on
        return answer

    made, logs = make(hub, connect=streams(Slow([stream.STORED])), keep_sleep=lambda _s: asyncio.sleep(0.001))
    made.post = counting
    ended = go(made, exported(tmp_path))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")
    assert hub.actions().count("poll") >= 4  # the first ask, at least two asks during the stream, the ask after it
    assert "runner.runplace keep_failed error=HubTransportError" in logs
    assert all(body.get("ticket") == hub.sent[0][1]["ticket"] for _path, body in hub.sent)


def test_the_hubs_end_of_the_ticket_during_a_transfer_ends_the_run_with_its_message(tmp_path: Path) -> None:
    """The attempt ended while the workspace streamed and the hub ended the ticket (`impossible`, its attempts used
    up): the ask that keeps the ticket gets that answer, and the run ends with the hub's message, not a generic
    close."""
    final = {"state": "impossible", "reason": "wait", "message": "The test run could not be started on 5 devices."}
    hub = Hub([placed("accepted"), final])
    two_polls = asyncio.Event()

    class Slow(End):
        async def recv(self) -> bytes | str:
            await two_polls.wait()
            return await super().recv()

    async def counting(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        answer = await Hub.post(hub, path, body)
        if hub.actions().count("poll") >= 2:
            two_polls.set()
        return answer

    made, _logs = make(hub, connect=streams(Slow([stream.STORED])), keep_sleep=lambda _s: asyncio.sleep(0.001))
    made.post = counting
    with pytest.raises(OperationFailed) as failed:
        go(made, exported(tmp_path))
    assert (failed.value.code, failed.value.retryable) == ("workvm_unavailable", True)
    assert failed.value.message == final["message"]


def test_a_run_that_fails_after_its_placement_ends_its_attempt_and_its_ticket(tmp_path: Path) -> None:
    """A refusal of the hub, an empty export or a broken transfer ends the run: its live attempt is cancelled and its
    ticket closed, so no target keeps a VM for a run nobody follows."""
    hub = Hub([placed("accepted")])
    made, _logs = make(hub)
    with pytest.raises(OperationFailed):
        go(made, exported(tmp_path, b""))
    assert hub.actions()[-2:] == ["cancel:operation_ended", "close"]


def test_a_wait_without_an_attempt_counts_from_the_end_of_the_last_attempt(tmp_path: Path) -> None:
    """The device's queue bound counts only a wait without any attempt: a long attempt that ended
    before its start leaves the run its whole bound to be placed again."""
    hub = Hub([placed("placed")] * 40 + [{"state": "unplaced", "reason": "refused"}] * 3 + [placed("lost")])
    made, _logs = make(hub, queue_seconds=10.0)
    ended = go(made, Path("unused"))
    assert (ended["state"], ended["reason"]) == ("error", "vm_lost")


# -- the result files of a run (ADR-2488) ------------------------------------------------------------------------------

ASKED: dict[str, object] = {"paths": ["out"], "max_files": 5, "max_bytes": 100}


def transfer_of(data: bytes) -> tuple[dict[str, Any], bytes, bytes]:
    """A transfer with one part: its key and descriptor, the sealed part and the key."""
    key = seal.new_key()
    described: dict[str, object] = {
        "bytes": len(data),
        "parts": 1,
        "sha256": b64u_encode(hashlib.sha256(data).digest()),
    }
    made = seal.placement_fields(
        placement_id=PLACEMENT, operation_id=OPERATION, session_id=SESSION, source=OWN, target=TARGET
    )
    return {"key": b64u_encode(key), "archive": described}, seal.seal_part(key, made, described, 0, data), key


@pytest.mark.parametrize("case", ["whole", "no-transfer", "bad-transfer", "bad-part", "part-missing"])
def test_the_files_of_a_run_come_after_its_result_and_a_broken_archive_never_costs_the_result(
    tmp_path: Path, case: str
) -> None:
    transfer, sealed, _key = transfer_of(b"archive")
    if case == "bad-transfer":
        transfer = {"key": "short"}
    parts = {"bad-part": [b"x" * len(sealed)], "part-missing": []}.get(case, [sealed])
    if case == "bad-part":
        parts.append(sealed)  # read to the end all the same
    made, logs = make(Hub([placed("ended")]))
    given = {"state": "passed"} if case == "no-transfer" else {"state": "passed", "files_transfer": transfer}
    records = [stream.part_record(index, part) for index, part in enumerate(parts)]
    end = End([result_record(made, given), *([] if case == "no-transfer" else [*records, stream.DONE])])
    made.connect = streams(end)
    out = tmp_path / "files.tar"
    wanted = dataclasses.replace(ORDER, files=ASKED, files_to=out)
    with no_frame_kept(Source._files):  # its frame names the transfer's key
        assert go(made, Path("unused"), order=wanted) == {"state": "passed"}  # the transfer's key goes no further
        bulkio.shutdown()  # a thread of the pool holds the failure of its last step until it lets the step go
    assert end.sent == [stream.TAKEN]
    if case == "whole":
        assert sealfile.read_bytes(out) == b"archive"
    else:
        assert not out.exists()
    broken = case not in ("whole", "no-transfer")
    refused = f"runner.runplace files_refused placement_id={PLACEMENT} error=CryptoError"
    assert logs == ([refused] if broken else [])


def test_a_stream_that_breaks_during_the_files_is_asked_again(tmp_path: Path) -> None:
    transfer, sealed, _key = transfer_of(b"archive")
    made, logs = make(Hub([placed("ended")]))
    given = {"state": "passed", "files_transfer": transfer}
    broken = End([result_record(made, given), stream.STORED])
    whole = End([result_record(made, given), stream.part_record(0, sealed), stream.DONE])
    made.connect = streams(broken, whole)
    wanted = dataclasses.replace(ORDER, files=ASKED, files_to=tmp_path / "files.tar")
    assert go(made, Path("unused"), order=wanted) == {"state": "passed"}
    assert (broken.sent, whole.sent) == ([], [stream.TAKEN])
    assert logs == [f"runner.runplace result_broken placement_id={PLACEMENT} cause=record_invalid"]


@pytest.mark.parametrize("second", ["without-files", "too-large"])
def test_a_second_delivery_without_the_files_ends_the_run_once_and_leaves_no_part(tmp_path: Path, second: str) -> None:
    """A target that names files, breaks off and then delivers a result without them: the run is recorded once, with
    the delivery that got its `T`, and no part of the broken archive stays (red before: recorded twice)."""
    transfer, sealed, _key = transfer_of(b"archive")
    archive = {"bytes": 64 * 1024**3, "parts": 64 * 1024**3 // seal.PART_BYTES, "sha256": b64u_encode(bytes(32))}
    later = {} if second == "without-files" else {"files_transfer": {**transfer, "archive": archive}}
    made, _logs = make(Hub([placed("ended")]))
    first = {"state": "passed", "files_transfer": transfer}
    broken = End([result_record(made, first), stream.part_record(0, sealed), stream.STORED])
    last = End([result_record(made, {"state": "failed", **later})])
    made.connect = streams(broken, last)
    seen: list[dict[str, Any]] = []

    async def record(found: Mapping[str, Any]) -> None:
        seen.append(dict(found))

    out = tmp_path / "files.tar"
    ended = go(made, Path("unused"), order=dataclasses.replace(ORDER, files=ASKED, files_to=out), record=record)
    assert (ended, seen) == ({"state": "failed"}, [{"state": "failed"}])
    assert (last.sent, out.exists()) == ([stream.TAKEN], False)


class Full:
    """A file on a disk that is full at its `write` or only at its `close`."""

    def __init__(self, *, at: str) -> None:
        self.at = at

    def write(self, _data: bytes) -> None:
        if self.at == "write":
            raise OSError("full")

    def close(self) -> None:
        if self.at == "close":
            raise OSError("full")


@pytest.mark.parametrize("at", ["open", "write", "close"])
def test_a_full_disk_costs_the_files_and_never_the_result(at: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def opened(_path: Path) -> Full:
        if at == "open":
            raise OSError("full")
        return Full(at=at)

    transfer, sealed, _key = transfer_of(b"archive")
    made, logs = make(Hub([placed("ended")]))
    given = {"state": "passed", "files_transfer": transfer}
    end = End([result_record(made, given), stream.part_record(0, sealed), stream.DONE])
    made.connect = streams(end)
    monkeypatch.setattr(sealfile, "open_write", opened)
    wanted = dataclasses.replace(ORDER, files=ASKED, files_to=Path("gone/files.tar"))
    with no_frame_kept(Source._files):
        assert go(made, Path("unused"), order=wanted) == {"state": "passed"}
        bulkio.shutdown()  # as above: the thread that found no file to remove
    assert end.sent == [stream.TAKEN]
    assert logs == [f"runner.runplace files_refused placement_id={PLACEMENT} error=OSError"]


@pytest.mark.parametrize("recorded", [True, False])
def test_a_result_whose_files_never_arrive_is_taken_once_the_hub_closes_it(tmp_path: Path, recorded: bool) -> None:
    transfer, _sealed, _key = transfer_of(b"archive")
    hub = Hub([placed("ended"), placed("ended", reason=source.RESULT_EXPIRED)])
    made, logs = make(hub)
    given = {"state": "failed", "exit_code": 1, "files_transfer": transfer}
    made.connect = streams(End([result_record(made, given)]), End([]))
    seen: list[dict[str, Any]] = []

    async def record(found: Mapping[str, Any]) -> None:
        seen.append(dict(found))

    wanted = dataclasses.replace(ORDER, files=ASKED, files_to=tmp_path / "files.tar")
    ended = go(made, Path("unused"), order=wanted, record=record if recorded else None)
    assert ended == {"state": "failed", "exit_code": 1}
    assert seen == ([ended] if recorded else [])
    assert logs[-1] == "runner.runplace files_lost run_id=run-1"
    assert not any("result_lost" in line for line in logs)


@pytest.mark.parametrize(
    ("answer", "stop"),
    [
        (placed("ended"), "session_ended"),
        (placed("lost"), None),
        (placed("cancelled"), None),
        (placed("ended", duplicate=True), None),
        ({"state": "impossible", "reason": "wait"}, None),
        (HubRefusal(403, "no"), None),
    ],
    ids=["stopped", "lost", "cancelled", "duplicate", "impossible", "refused"],
)
def test_a_result_that_waits_for_its_files_stands_however_the_wait_ends(
    tmp_path: Path, answer: Any, stop: str | None
) -> None:
    transfer, _sealed, _key = transfer_of(b"archive")
    made, logs = make(Hub([placed("ended"), answer]))
    given = {"state": "passed", "exit_code": 0, "files_transfer": transfer}
    made.connect = streams(End([result_record(made, given)]))
    seen: list[dict[str, Any]] = []

    async def record(found: Mapping[str, Any]) -> None:
        seen.append(dict(found))

    calls = iter([None, stop])
    wanted = dataclasses.replace(ORDER, files=ASKED, files_to=tmp_path / "files.tar")
    ended = go(made, Path("unused"), order=wanted, record=record, stopped=lambda: next(calls))
    assert ended == {"state": "passed", "exit_code": 0}
    assert seen == [ended]
    assert logs[-1] == "runner.runplace files_lost run_id=run-1"


def test_a_target_no_longer_verified_costs_the_files_and_not_the_checked_result(tmp_path: Path) -> None:
    transfer, _sealed, _key = transfer_of(b"archive")
    made, _logs = make(Hub([placed("ended")]))
    made.connect = streams(End([result_record(made, {"state": "passed", "files_transfer": transfer})]))
    keys = iter([TARGET_KEYS, None])
    made.peer_keys = lambda _device, _org: next(keys)
    wanted = dataclasses.replace(ORDER, files=ASKED, files_to=tmp_path / "files.tar")
    assert go(made, Path("unused"), order=wanted) == {"state": "passed"}


def test_an_error_of_the_store_is_never_answered_with_the_result(tmp_path: Path) -> None:
    transfer, sealed, _key = transfer_of(b"archive")
    made, _logs = make(Hub([placed("ended")]))
    given = {"state": "passed", "files_transfer": transfer}
    made.connect = streams(End([result_record(made, given), stream.part_record(0, sealed), stream.DONE]))

    async def record(_found: Mapping[str, Any]) -> None:
        raise OperationFailed("upstream_error", message="the store is away")

    wanted = dataclasses.replace(ORDER, files=ASKED, files_to=tmp_path / "files.tar")
    with pytest.raises(OperationFailed):
        go(made, Path("unused"), order=wanted, record=record)


def test_an_archive_beyond_what_the_run_may_hand_over_is_never_read(tmp_path: Path) -> None:
    size = 64 * 1024**3
    transfer = {
        "key": b64u_encode(seal.new_key()),
        "archive": {"bytes": size, "parts": size // seal.PART_BYTES, "sha256": b64u_encode(bytes(32))},
    }
    made, logs = make(Hub([placed("ended")]))
    end = End([result_record(made, {"state": "passed", "files_transfer": transfer}), stream.part_record(0, b"x")])
    made.connect = streams(end)
    out = tmp_path / "files.tar"
    assert go(made, Path("unused"), order=dataclasses.replace(ORDER, files=ASKED, files_to=out)) == {"state": "passed"}
    assert (end.sent, len(end.incoming), out.exists()) == ([stream.TAKEN], 1, False)
    assert logs == [f"runner.runplace files_refused placement_id={PLACEMENT} error=size_exceeded"]
