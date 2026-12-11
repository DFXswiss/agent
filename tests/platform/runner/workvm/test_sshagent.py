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

from agent_runner.vaultuse import ssh
from agent_runner.workvm import jobs, sshagent
from agent_runner.workvm.jobs import WorkVmError

from .test_ssh_jobs import FakeRelay, frames_of, make_key

SESSION: Any = SimpleNamespace(
    id="0193000a-0000-7000-8000-0000000000e1", task_id="0193000a-0000-7000-8000-0000000000e2"
)
VM: Any = SimpleNamespace(id="wvm-0000000a", scope="task", session_id=None)
OWN_VM: Any = SimpleNamespace(id="wvm-0000000b", scope="session", session_id=SESSION.id)
JOB = "j-0123456789ab"
IDENTITIES = bytes([ssh.REQUEST_IDENTITIES])


class Recorder:
    def __init__(self, answers: list[str | None] | None = None) -> None:
        self.answers = answers or []
        self.asked: list[str] = []
        self.own_vm: list[bool] = []
        self.rows: list[dict[str, Any]] = []
        self.logs: list[str] = []

    async def allowed(self, context: Any, session_id: str, key: ssh.Key, *, own_vm: bool) -> str | None:
        assert (context, session_id) == ("ctx", SESSION.id)
        self.asked.append(key.item_id)
        self.own_vm.append(own_vm)
        return self.answers.pop(0) if self.answers else None

    async def audit(self, row: Any) -> None:
        self.rows.append(dict(row))

    def link(self, relay: FakeRelay, *, audit: bool = True, clock: Any = None, job_over: Any = None) -> sshagent.Link:
        async def spawn(vm: Any, argv: Any) -> FakeRelay:
            assert vm in (VM, OWN_VM)
            assert list(argv) == jobs.agent_argv(JOB)
            return relay

        ticks = iter(range(0, 10**6, int(sshagent.RECHECK_SECONDS)))  # by default each connection asks the hub
        return sshagent.Link(
            spawn=spawn,
            allowed=self.allowed,
            audit=self.audit if audit else None,
            log=self.logs.append,
            job_over=job_over,
            clock=clock or (lambda: float(next(ticks))),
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
    assert recorder.asked == [first.item_id, second.item_id] * 2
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


def test_a_hub_out_of_reach_closes_only_that_connection() -> None:
    recorder, relay = Recorder(["hub_unreachable"]), FakeRelay()
    first = make_key("0193000c-0000-7000-8000-0000000000a1")

    async def body() -> None:
        agents = await opened(recorder, relay, [first])
        relay.feed(1, IDENTITIES)
        relay.feed(1, IDENTITIES)  # after the close a frame of the channel is a new connection
        relay.feed(2, IDENTITIES)
        relay.end()
        await settle(agents)

    run(body)
    assert frames_of(relay.written)[0] == (1, b"")
    assert [channel for channel, _payload in frames_of(relay.written)] == [1, 1, 2]
    assert recorder.rows[0]["detail"]["connections"] == 3
    assert recorder.rows[0]["detail"]["result"] == "ended"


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
    the hub), and a flood of connections opened and closed again asks the hub at most once per key in
    `RECHECK_SECONDS`."""
    now = [0.0]
    recorder, relay = Recorder(), FakeRelay()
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
        now[0] = sshagent.RECHECK_SECONDS  # the interval passed: the next connection asks the hub again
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


def test_the_frame_format() -> None:
    assert sshagent.frame(3, b"ab") == struct.pack(">II", 3, 2) + b"ab"
    edwards = ed25519.Ed25519PrivateKey.generate()
    assert ssh.Agent([make_key("0193000c-0000-7000-8000-0000000000a1", edwards)]).keys[0].private is edwards
