"""U-RUN-workvm-ssh (ADR-904 decision 9, stage S1d): the SSH agent connection of a work VM job, runner side
(`agent_runner.workvm.sshagent`), against a fake relay process.

- the relay must answer its ready frame in time, else nothing runs and every key is dropped;
- each frame of a client is answered by the agent of its connection; the hub decides each key again at every new
  connection - a refusal drops the key for good, no key left ends the forwarding, a hub out of reach closes only that
  connection;
- a frame outside the protocol ends the forwarding (`broken`); every end kills the process, drops the keys and writes
  one `vault.ssh` row per key - never a key, a host or a command."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import Callable, Coroutine
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from agent_runner.sync.backoff import Backoff
from agent_runner.vaultuse import ssh
from agent_runner.workvm import jobs, sshagent
from agent_runner.workvm.jobs import WorkVmError

from .test_ssh_jobs import FakeRelay, frames_of, make_key

SESSION: Any = SimpleNamespace(
    id="0193000a-0000-7000-8000-0000000000e1", task_id="0193000a-0000-7000-8000-0000000000e2"
)
VM: Any = SimpleNamespace(id="wvm-0000000a", scope="task", session_id=None, remote_placement=None)
OWN_VM: Any = SimpleNamespace(id="wvm-0000000b", scope="session", session_id=SESSION.id, remote_placement=None)
JOB = "j-0123456789ab"
IDENTITIES = bytes([ssh.REQUEST_IDENTITIES])


class Recorder:
    """The hub's re-check: answers in order (None: allowed), each allowed one valid for `valid` seconds (0 by default:
    every message asks again)."""

    def __init__(
        self, answers: list[str | None] | None = None, *, valid: int = 0, retry_after: int | None = None
    ) -> None:
        self.answers = answers or []
        self.valid = valid
        self.retry_after = retry_after
        self.asked: list[str] = []
        self.own_vm: list[bool] = []
        self.rows: list[dict[str, Any]] = []
        self.logs: list[str] = []

    async def allowed(self, context: Any, session_id: str, key: ssh.Key, *, own_vm: bool) -> str | None:
        assert (context, session_id) == ("ctx", SESSION.id)
        self.asked.append(key.item_id)
        self.own_vm.append(own_vm)
        key.valid_seconds = self.valid
        code = self.answers.pop(0) if self.answers else None
        key.retry_after = self.retry_after if code == "hub_unreachable" else None
        return code

    async def audit(self, row: Any) -> None:
        self.rows.append(dict(row))

    def link(
        self,
        relay: FakeRelay,
        *,
        audit: bool = True,
        clock: Any = None,
        job_over: Any = None,
        backoff: Any = Backoff,
    ) -> sshagent.Link:
        async def spawn(vm: Any, argv: Any) -> FakeRelay:
            assert vm in (VM, OWN_VM)
            assert list(argv) == jobs.agent_argv(JOB)
            return relay

        return sshagent.Link(
            spawn=spawn,
            allowed=self.allowed,
            audit=self.audit if audit else None,
            log=self.logs.append,
            job_over=job_over,
            clock=clock or (lambda: 0.0),
            backoff=backoff,
        )


def run[T](body: Callable[[], Coroutine[Any, Any, T]]) -> T:
    return asyncio.run(body())


async def opened(
    recorder: Recorder, relay: FakeRelay, keys: list[ssh.Key], *, vm: Any = VM, **link: Any
) -> sshagent.SshAgents:
    agents = sshagent.SshAgents(recorder.link(relay, **link))
    await agents.open(context="ctx", vm=vm, session=SESSION, job_id=JOB, keys=keys)
    return agents


async def settle(agents: sshagent.SshAgents) -> None:
    for forwarding in list(agents.running.values()):
        assert forwarding.task is not None
        await forwarding.task


def test_each_client_is_answered_and_the_end_is_audited() -> None:
    recorder, relay = Recorder(), FakeRelay()
    first, second = make_key("0193000c-0000-7000-8000-0000000000a1"), make_key("0193000c-0000-7000-8000-0000000000a2")

    async def body() -> None:
        agents = await opened(recorder, relay, [first, second])
        assert JOB in agents.running
        relay.feed(1, IDENTITIES)
        relay.feed(1, IDENTITIES)
        relay.feed(1, b"")  # the client ended
        relay.feed(2, IDENTITIES)  # a new connection: the hub decides again
        relay.end()
        await settle(agents)
        assert agents.running == {}

    run(body)
    answers = frames_of(relay.written)
    assert [channel for channel, _payload in answers] == [1, 1, 2]
    assert all(payload[0] == ssh.IDENTITIES_ANSWER for _channel, payload in answers)
    assert recorder.asked == [first.item_id, second.item_id] * 3  # each message: the decision held 0 s
    assert relay.killed
    assert (first.private, second.private) == (None, None)
    assert [row["detail"] for row in recorder.rows] == [
        {"job_id": JOB, "scope": "wg", "hosts": 0, "connections": 2, "signatures": 0, "refused": 0, "result": "ended"}
    ] * 2
    assert [(row["action"], row["result"], row["target_id"]) for row in recorder.rows] == [
        ("vault.ssh", "ok", first.item_id),
        ("vault.ssh", "ok", second.item_id),
    ]
    assert recorder.rows[0]["task_id"] == SESSION.task_id
    log = "\n".join(recorder.logs)
    assert f"ssh_agent_started workvm_id={VM.id} job_id={JOB} keys=2 hosts=0" in log
    assert "ssh_agent_ended" in log
    assert "result=ended" in log


def test_a_refused_key_is_dropped_and_no_key_left_ends_the_forwarding() -> None:
    recorder, relay = Recorder(["rights_denied", None, "not_found"]), FakeRelay()
    first, second = make_key("0193000c-0000-7000-8000-0000000000a1"), make_key("0193000c-0000-7000-8000-0000000000a2")

    async def body() -> None:
        agents = await opened(recorder, relay, [first, second])
        relay.feed(1, IDENTITIES)  # first refused, second allowed
        relay.feed(2, IDENTITIES)  # only the second is asked: refused, none left
        await settle(agents)

    run(body)
    [(channel, payload)] = frames_of(relay.written)
    assert channel == 1
    assert ssh.Reader(payload[1:]).uint32() == 1  # one key listed
    assert recorder.asked == [first.item_id, second.item_id, second.item_id]
    assert [(row["result"], row["detail"]["refused"], row["detail"]["result"]) for row in recorder.rows] == [
        ("denied", 1, "refused"),
        ("denied", 1, "refused"),
    ]
    assert relay.killed


def test_a_device_that_may_no_longer_use_a_key_ends_the_forwarding_before_the_hub_is_asked() -> None:
    """Rule E-62: the device of the VM was a proven own one when the connection was opened and is none any more. Within
    the validity of the hub's decision the client is answered; the next message ends the forwarding."""
    now, own = [0.0], [True]
    recorder, relay = Recorder(valid=5), FakeRelay()
    first, second = make_key("0193000c-0000-7000-8000-0000000000a1"), make_key("0193000c-0000-7000-8000-0000000000a2")

    async def body() -> None:
        link = recorder.link(relay, clock=lambda: now[0])
        link.may_use = lambda _vm: own[0]
        agents = sshagent.SshAgents(link)
        await agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[first, second])
        relay.feed(1, IDENTITIES)
        await asyncio.sleep(0.05)
        own[0], now[0] = False, 5.0
        relay.feed(1, IDENTITIES)
        await settle(agents)

    run(body)
    assert [channel for channel, _payload in frames_of(relay.written)] == [1]
    assert recorder.asked == [first.item_id, second.item_id]  # for the first message only
    assert [(row["result"], row["detail"]["refused"], row["detail"]["result"]) for row in recorder.rows] == [
        ("denied", 1, "refused"),
        ("denied", 1, "refused"),
    ]
    assert relay.killed
    assert (first.private, second.private) == (None, None)


def test_a_connection_told_nothing_of_its_vms_device_serves_only_a_vm_of_this_device() -> None:
    elsewhere: Any = SimpleNamespace(remote_placement="0193002d-0000-7000-8000-0000000000d1")
    link = Recorder().link(FakeRelay())
    assert [link.may_use(vm) for vm in (VM, elsewhere)] == [True, False]


def steady() -> Backoff:
    """The transport backoff without jitter: 1 s, 2 s, 4 s, ..."""
    return Backoff(random=lambda: 0.5)


def test_a_hub_out_of_reach_closes_the_connection_and_holds_for_the_transport_backoff() -> None:
    """Review of #921: after the hub could not be reached, every further connection (and every message that would ask
    it) is closed without asking the hub until the transport backoff has passed (1 s, then 2 s, ...); a flood from
    inside the VM asks the hub at most once per hold, and an allowed answer ends the backoff."""
    now = [0.0]
    recorder, relay = Recorder(["hub_unreachable", "hub_unreachable", None]), FakeRelay()
    first = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = await opened(recorder, relay, [first], clock=lambda: now[0], backoff=steady)
        relay.feed(1, IDENTITIES)  # asks: out of reach, a hold of 1 s
        for channel in range(2, 200):  # a flood within the hold: closed without asking
            relay.feed(channel, IDENTITIES)
        await asyncio.sleep(0.05)
        assert recorder.asked == [first.item_id]
        now[0] = 1.0
        relay.feed(300, IDENTITIES)  # the hold passed: asks, out of reach again - a hold of 2 s
        relay.feed(301, IDENTITIES)
        await asyncio.sleep(0.05)
        now[0] = 2.5  # within the second hold
        relay.feed(302, IDENTITIES)
        await asyncio.sleep(0.05)
        now[0] = 3.0
        relay.feed(303, IDENTITIES)  # allowed: served
        relay.end()
        await settle(agents)

    run(body)
    answers = frames_of(relay.written)
    assert [channel for channel, payload in answers if payload] == [303]
    assert [channel for channel, payload in answers if not payload] == [*range(1, 200), 300, 301, 302]
    assert recorder.asked == [first.item_id] * 3
    assert recorder.rows[0]["detail"]["result"] == "ended"
    assert first.private is None  # dropped at the end only


def test_a_hub_out_of_reach_with_retry_after_holds_for_that_time() -> None:
    """Review of #921: the hub's `Retry-After` of a `429` or `5xx` decides the hold instead of the backoff."""
    now = [0.0]
    recorder, relay = Recorder(["hub_unreachable", None], retry_after=7), FakeRelay()
    first = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = await opened(recorder, relay, [first], clock=lambda: now[0], backoff=steady)
        relay.feed(1, IDENTITIES)
        await asyncio.sleep(0.05)
        now[0] = 6.9
        relay.feed(2, IDENTITIES)  # the backoff alone would have asked again: the hub said 7 s
        await asyncio.sleep(0.05)
        now[0] = 7.0
        relay.feed(3, IDENTITIES)
        relay.end()
        await settle(agents)

    run(body)
    assert [(channel, bool(payload)) for channel, payload in frames_of(relay.written)] == [
        (1, False),
        (2, False),
        (3, True),
    ]
    assert recorder.asked == [first.item_id] * 2


@pytest.mark.parametrize(
    "broken",
    [
        struct.pack(">II", 0, 1) + b"x",  # channel 0 after the ready frame
        struct.pack(">II", 1, ssh.MAX_MESSAGE + 1),  # beyond the bound
    ],
)
def test_a_frame_outside_the_protocol_ends_the_forwarding(broken: bytes) -> None:
    recorder, relay = Recorder(), FakeRelay()
    first = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = await opened(recorder, relay, [first])
        relay.raw(broken)
        await settle(agents)

    run(body)
    assert [row["detail"]["result"] for row in recorder.rows] == ["broken"]
    assert recorder.rows[0]["result"] == "failed"
    assert first.private is None


def test_a_half_frame_at_the_end_is_the_end() -> None:
    recorder, relay = Recorder(), FakeRelay()

    async def body() -> None:
        agents = await opened(recorder, relay, [make_key("0193000c-0000-7000-8000-0000000000a1")])
        relay.raw(struct.pack(">II", 1, 10) + b"abc")
        relay.end()
        await settle(agents)

    run(body)
    assert recorder.rows[0]["detail"]["result"] == "ended"


def test_a_relay_that_cannot_write_ends_quietly() -> None:
    recorder, relay = Recorder(), FakeRelay(pipe_error=BrokenPipeError())

    async def body() -> None:
        agents = await opened(recorder, relay, [make_key("0193000c-0000-7000-8000-0000000000a1")])
        relay.feed(1, IDENTITIES)
        await settle(agents)

    run(body)
    assert recorder.rows[0]["detail"]["result"] == "ended"


@pytest.mark.parametrize(
    "first",
    [
        b"",  # the stream ends at once
        struct.pack(">II", 0, 4) + b"nope",  # another frame than ready
        struct.pack(">II", 0, ssh.MAX_MESSAGE + 1),  # beyond the bound
    ],
)
def test_a_relay_that_does_not_answer_ready_starts_nothing(first: bytes) -> None:
    recorder, relay = Recorder(), FakeRelay(ready=False)
    relay.raw(first)
    if not first:
        relay.end()
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = sshagent.SshAgents(recorder.link(relay))
        with pytest.raises(WorkVmError) as failed:
            await agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[key])
        assert failed.value.code == "workvm_unavailable"
        assert agents.running == {}

    run(body)
    assert relay.killed
    assert key.private is None
    assert recorder.rows[0]["detail"]["result"] == "broken"


def test_a_stream_that_breaks_before_the_ready_frame_starts_nothing() -> None:
    """The stream to a VM on another device breaks before the relay answered (`remote.RemoteProcess`): as a relay that
    does not answer, nothing runs and the key is dropped."""
    recorder, relay = Recorder(), FakeRelay(ready=False)
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        relay.stdout.set_exception(ConnectionResetError("stream"))
        agents = sshagent.SshAgents(recorder.link(relay))
        with pytest.raises(WorkVmError) as failed:
            await agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[key])
        assert failed.value.code == "workvm_unavailable"

    run(body)
    assert relay.killed
    assert key.private is None
    assert recorder.rows[0]["detail"]["result"] == "broken"


def test_a_relay_that_takes_too_long_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sshagent, "READY_SECONDS", 0.01)
    recorder, relay = Recorder(), FakeRelay(ready=False)
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = sshagent.SshAgents(recorder.link(relay, audit=False))
        with pytest.raises(WorkVmError):
            await agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[key])

    run(body)
    assert key.private is None
    assert recorder.rows == []  # no audit before enrollment
    assert "result=broken" in "\n".join(recorder.logs)


def test_a_relay_that_cannot_start_drops_the_keys() -> None:
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def spawn(_vm: Any, _argv: Any) -> Any:
        raise OSError("no limactl")

    async def body() -> None:
        agents = sshagent.SshAgents(sshagent.Link(spawn=spawn))
        agents.link.log("logged nowhere by default")
        with pytest.raises(WorkVmError):
            await agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[key])

    run(body)
    assert key.private is None


def test_a_start_given_up_while_the_relay_starts_drops_the_keys() -> None:
    """The call is cancelled while the relay's process starts, or the start fails in a way no caller expects: the error
    goes on as it is, and no key stays."""
    first, second = make_key("0193000c-0000-7000-8000-0000000000a1"), make_key("0193000c-0000-7000-8000-0000000000a2")

    async def body() -> None:
        reached = asyncio.Event()

        async def hanging(_vm: Any, _argv: Any) -> Any:
            reached.set()
            await asyncio.Event().wait()

        async def broken(_vm: Any, _argv: Any) -> Any:
            raise ValueError("argv")

        agents = sshagent.SshAgents(sshagent.Link(spawn=hanging))
        opening = asyncio.ensure_future(
            agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[first]),
        )
        await reached.wait()
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
        assert agents.opening == {VM.id: 0}
        with pytest.raises(ValueError, match="argv"):
            await sshagent.SshAgents(sshagent.Link(spawn=broken)).open(
                context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[second]
            )

    run(body)
    assert (first.private, second.private) == (None, None)


def test_a_start_given_up_before_the_relay_is_ready_ends_it() -> None:
    """The call is cancelled between the relay's start and its ready frame: the process is killed, the key goes, and the
    end is written as `not_started`."""
    recorder, relay = Recorder(), FakeRelay(ready=False)
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = sshagent.SshAgents(recorder.link(relay))
        opening = asyncio.ensure_future(
            agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[key]),
        )
        async with asyncio.timeout(5.0):
            while relay.reader is None:  # asked for its first frame
                await asyncio.sleep(0)
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
        assert (agents.running, agents.opening) == ({}, {VM.id: 0})

    run(body)
    assert relay.killed
    assert key.private is None
    assert [row["detail"]["result"] for row in recorder.rows] == ["not_started"]


def test_a_start_given_up_twice_still_drops_the_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """The call is cancelled again while the end of its relay waits for the process: the key is gone all the same."""
    recorder, relay = Recorder(), FakeRelay(ready=False)
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        waiting = asyncio.Event()

        async def hanging() -> None:
            waiting.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(relay, "wait", hanging)
        opening = asyncio.ensure_future(
            sshagent.SshAgents(recorder.link(relay)).open(
                context="ctx", vm=VM, session=SESSION, job_id=JOB, keys=[key]
            ),
        )
        async with asyncio.timeout(5.0):
            while relay.reader is None:  # asked for its first frame
                await asyncio.sleep(0)
            opening.cancel()
            await waiting.wait()
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening

    run(body)
    assert relay.killed
    assert key.private is None


def test_stop_ends_every_forwarding_and_a_second_stop_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder, relay = Recorder(), FakeRelay(end_on_kill=True)
    first = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = await opened(recorder, relay, [first])
        [forwarding] = agents.running.values()
        await agents.stop_all()
        assert agents.running == {}
        await forwarding.stop("not_started")  # already ended
        await forwarding._end("ended")  # an end is written once
        # a serving task that does not end in time is left to end by itself
        monkeypatch.setattr(sshagent, "STOP_WAIT", 0.01)
        hung = FakeRelay(end_on_kill=False)
        later = await opened(recorder, hung, [make_key("0193000c-0000-7000-8000-0000000000a2")])
        [waiting] = later.running.values()
        await waiting.stop("not_started")
        hung.end()
        await settle(later)

    run(body)
    assert [row["detail"]["result"] for row in recorder.rows] == ["stopped", "not_started"]
    assert [row["result"] for row in recorder.rows] == ["failed", "failed"]


def test_a_process_whose_wait_fails_still_ends() -> None:
    recorder, relay = Recorder(), FakeRelay(wait_error=ProcessLookupError())

    async def body() -> None:
        agents = await opened(recorder, relay, [make_key("0193000c-0000-7000-8000-0000000000a1")])
        relay.end()
        await settle(agents)

    run(body)
    assert recorder.rows[0]["detail"]["result"] == "ended"


def test_a_flood_of_connections_is_bounded_and_asks_the_hub_once_per_interval() -> None:
    """Review 1 of #921: the open connections are bounded (`MAX_CHANNELS`, a further one closed at once without asking
    the hub), and a flood of connections opened and closed again asks the hub at most once per key while the hub's
    decision holds (`valid_seconds` of its answer, 5 here)."""
    now = [0.0]
    recorder, relay = Recorder(valid=5), FakeRelay()
    first, second = make_key("0193000c-0000-7000-8000-0000000000a1"), make_key("0193000c-0000-7000-8000-0000000000a2")

    async def body() -> None:
        agents = await opened(recorder, relay, [first, second], clock=lambda: now[0])
        for channel in range(1, sshagent.MAX_CHANNELS + 1):  # every connection open at once
            relay.feed(channel, IDENTITIES)
        for channel in range(sshagent.MAX_CHANNELS + 1, sshagent.MAX_CHANNELS + 201):  # beyond the bound
            relay.feed(channel, IDENTITIES)
        for channel in range(1, sshagent.MAX_CHANNELS + 1):  # they end: new ones are served again
            relay.feed(channel, b"")
        for channel in range(2000, 2300):  # opened and closed again, a flood within one interval
            relay.feed(channel, IDENTITIES)
            relay.feed(channel, b"")
        await asyncio.sleep(0.05)
        now[0] = 5.0  # the decision ran out: the next connection asks the hub again
        relay.feed(3000, IDENTITIES)
        relay.end()
        await settle(agents)

    run(body)
    answers = frames_of(relay.written)
    closed = [channel for channel, payload in answers if not payload]
    assert closed == list(range(sshagent.MAX_CHANNELS + 1, sshagent.MAX_CHANNELS + 201))
    served = [channel for channel, payload in answers if payload]
    assert served == [*range(1, sshagent.MAX_CHANNELS + 1), *range(2000, 2300), 3000]
    assert recorder.asked == [first.item_id, second.item_id] * 2
    assert recorder.rows[0]["detail"]["connections"] == sshagent.MAX_CHANNELS + 300 + 1


@pytest.mark.parametrize(
    ("over", "result", "row"),
    [(True, "ended", "ok"), (False, "stopped", "failed"), (None, "stopped", "failed")],
    ids=["job-ended", "job-runs", "vm-gone"],
)
def test_the_end_of_the_stream_tells_the_job_end_from_a_vm_that_went(over: bool | None, result: str, row: str) -> None:
    """Review 1 of #921: the relay's stream ends by itself both when the job ended and when the VM went (its channel
    broke): the job's state, asked from the VM, tells them apart; a VM that cannot be asked counts as gone."""
    recorder, relay = Recorder(), FakeRelay()
    asked: list[tuple[Any, str]] = []

    async def job_over(vm: Any, job_id: str) -> bool:
        asked.append((vm, job_id))
        if over is None:
            raise OSError("the VM went")
        return over

    async def body() -> None:
        agents = await opened(recorder, relay, [make_key("0193000c-0000-7000-8000-0000000000a1")], job_over=job_over)
        relay.end()
        await settle(agents)

    run(body)
    assert asked == [(VM, JOB)]
    assert (recorder.rows[0]["detail"]["result"], recorder.rows[0]["result"]) == (result, row)


def test_the_recheck_names_the_vm_and_drops_a_key_the_hub_now_keeps_to_a_vm_of_the_session() -> None:
    """Review 1 pass 2 of #921: the re-check tells the hub's decision whether the job runs in a work VM of scope
    `session` of its session; a key the answer now keeps to such a VM (`session_vm`) is dropped like after a refusal."""
    recorder, relay = Recorder([None, ssh.SESSION_VM_CODE]), FakeRelay()
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = await opened(recorder, relay, [key])
        relay.feed(1, IDENTITIES)  # allowed
        relay.feed(2, IDENTITIES)  # the owner switched the release to a confirmation: dropped, none left
        await settle(agents)

    run(body)
    assert recorder.own_vm == [False, False]
    assert [channel for channel, _payload in frames_of(relay.written)] == [1]
    assert (recorder.rows[0]["detail"]["refused"], recorder.rows[0]["detail"]["result"]) == (1, "refused")
    own, relay_own = Recorder(), FakeRelay()

    async def in_own_vm() -> None:
        agents = await opened(own, relay_own, [make_key("0193000c-0000-7000-8000-0000000000a2")], vm=OWN_VM)
        relay_own.feed(1, IDENTITIES)
        relay_own.end()
        await settle(agents)

    run(in_own_vm)
    assert own.own_vm == [True]
    assert own.rows[0]["detail"]["result"] == "ended"


@pytest.mark.parametrize(
    "code", ["rights_denied", ssh.SESSION_VM_CODE, ssh.DECISION_MISSING_CODE], ids=["refused", "session-vm", "missing"]
)
def test_an_open_connection_asks_the_hub_again_once_its_decision_ran_out(code: str) -> None:
    """Review 2 of #921: a connection that stays open is re-checked as well - within the hub's validity its messages
    are answered without asking, after it (here 9 hours later: past the end of an 8 hour release) the next message asks
    the hub first; a revocation or the end of the release (`rights_denied`), a switch to a confirmation outside a VM of
    the session (`session_vm`) or an answer without validity (`decision_missing`) drops the key before it signs."""
    now = [0.0]
    recorder, relay = Recorder([None, code], valid=5), FakeRelay()
    key = make_key("0193000c-0000-7000-8000-0000000000a1")
    sign = ssh.SIGN_REQUEST.to_bytes(1, "big") + ssh.string(key.blob) + ssh.string(b"data") + bytes(4)

    async def body() -> None:
        agents = await opened(recorder, relay, [key], clock=lambda: now[0])
        relay.feed(1, sign)  # asks the hub, signs
        relay.feed(1, sign)  # within the validity: signs without asking
        await asyncio.sleep(0.05)
        now[0] = 9 * 3600.0
        relay.feed(1, sign)  # the same connection, the decision ran out: asks, refused, no signature
        relay.feed(1, sign)
        await settle(agents)

    run(body)
    assert recorder.asked == [key.item_id] * 2
    assert [payload[0] for _channel, payload in frames_of(relay.written)] == [ssh.SIGN_RESPONSE] * 2
    assert (key.private, key.signatures, key.refused) == (None, 2, 1)
    assert recorder.rows[0]["detail"]["result"] == "refused"


def test_an_open_connection_keeps_working_while_the_hub_allows_it_again() -> None:
    """Review 2 of #921: after the validity the open connection asks again; allowed, it goes on; a hub out of reach
    closes that connection and keeps the key."""
    now = [0.0]
    recorder, relay = Recorder([None, None, "hub_unreachable"], valid=5), FakeRelay()
    key = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = await opened(recorder, relay, [key], clock=lambda: now[0])
        relay.feed(1, IDENTITIES)
        await asyncio.sleep(0.05)
        now[0] = 10.0
        relay.feed(1, IDENTITIES)  # asks again: allowed
        await asyncio.sleep(0.05)
        now[0] = 20.0
        relay.feed(1, IDENTITIES)  # asks again: the hub is out of reach - the connection is closed
        relay.end()
        await settle(agents)

    run(body)
    answers = frames_of(relay.written)
    assert [(channel, bool(payload)) for channel, payload in answers] == [(1, True), (1, True), (1, False)]
    assert recorder.asked == [key.item_id] * 3
    assert recorder.rows[0]["detail"]["result"] == "ended"


def test_the_forwardings_of_one_vm_are_bounded() -> None:
    """Review 2 of #921: at most `MAX_PER_VM` forwardings run in one VM (those on their way counted); a further one is
    refused (`FULL`) before any process starts and its keys are dropped; another VM is not affected."""
    started: list[str] = []
    relays: list[FakeRelay] = []

    async def spawn(vm: Any, argv: Any) -> FakeRelay:
        started.append(vm.id)
        relays.append(FakeRelay())
        return relays[-1]

    agents = sshagent.SshAgents(sshagent.Link(spawn=spawn))
    other: Any = SimpleNamespace(id="wvm-0000000c", scope="task", session_id=None)

    async def body() -> None:
        for n in range(sshagent.MAX_PER_VM):
            await agents.open(context="ctx", vm=VM, session=SESSION, job_id=f"j-00000000000{n}", keys=[])
        assert not agents.room(VM)
        assert agents.room(other)
        key = make_key("0193000c-0000-7000-8000-0000000000a1")
        with pytest.raises(WorkVmError) as full:
            await agents.open(context="ctx", vm=VM, session=SESSION, job_id="j-0000000000f0", keys=[key])
        assert (full.value.code, key.private) == (sshagent.FULL, None)
        await agents.open(context="ctx", vm=other, session=SESSION, job_id="j-0000000000f1", keys=[])
        await agents.stop_all()

    run(body)
    assert started == [VM.id] * sshagent.MAX_PER_VM + [other.id]
    assert agents.opening == {VM.id: 0, other.id: 0}


def test_the_frame_format() -> None:
    assert sshagent.frame(3, b"ab") == struct.pack(">II", 3, 2) + b"ab"
    edwards = ed25519.Ed25519PrivateKey.generate()
    assert ssh.Agent([make_key("0193000c-0000-7000-8000-0000000000a1", edwards)]).keys[0].private is edwards
