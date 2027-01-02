"""U-RUN-terminal (KONZEPT E-56, ADR-544): the device end of the person's terminal - the request's form, the session's
pane on this device (woken when it was paused), the VM's host key, the hub's pairing with its access, one `sshd` in
the VM joined with the tunnel, every way a connection ends, and the Lima shell that reaches the VM. The hub's relay is
the real one (`agent_hub.vnc.relay`, joined in memory as in the VNC suites); the VM's `sshd` is stood in for by `cat`
(the tunnel carries its bytes unchanged both ways)."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import os
import stat
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.vnc.relay import CLIENT, DEVICE, Tunnels
from agent_platform.terminal import WAIT_S
from agent_runner import spawner
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.model import gateways
from agent_runner.prompts import deliver
from agent_runner.prompts.verify import UNREADABLE, PromptRefused
from agent_runner.requests.service import Flow as RequestFlow
from agent_runner.requests.service import FollowUp, Incoming, RequestClosed, RequestService
from agent_runner.sessions import records
from agent_runner.subagents import controller as subagent_controller
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.ws import OPEN_TIMEOUT_S
from agent_runner.terminal import attached
from agent_runner.terminal import requests as terminal
from agent_runner.vm import records as vm_records
from agent_runner.vnc import requests as vnc_requests
from agent_runner.vnc.tunnel import Tunnel, new_key

from ..vnc.kit import CLOSED, FakeFlow, HubEnd, ProgramSocket

SESSION = "0193a000-0000-7000-8000-000000000001"
WINDOW = "0193a000-0000-7000-8000-0000000000aa"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIL1zAy4DaGQwe6tcrfvuk1uhNDuVspQa3YsijqpZhV04"
HOST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIGTvRroZ37hASF7Y9THWsZ/UWQivhM/BOGWIuavx/p5"
BODY = {"session": SESSION, "window": WINDOW, "public_key": KEY}


def paired(session: str = SESSION, access: str = "write") -> str:
    return json.dumps({"type": "paired", "session": session, "access": access})


def answers(socket: ProgramSocket, held: str | None) -> None:
    """The hub's answer to the join of `socket`, which names `held` as the terminal it holds the task for."""
    headers = {} if held is None else {terminal.HELD_HEADER: held}
    socket.response = SimpleNamespace(headers=headers)  # type: ignore[attr-defined]


@dataclass
class Wire:
    """The hub's relay between the device end and a client end whose pairing message `text` names."""

    text: str = field(default_factory=paired)
    tunnels: Tunnels = field(default_factory=Tunnels)
    audits: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    async def audit(self, action: str, detail: Mapping[str, int | str]) -> None:
        self.audits.append((action, dict(detail)))

    def end(self, side: str, request: str) -> tuple[ProgramSocket, asyncio.Task[None]]:
        program: asyncio.Queue[Any] = asyncio.Queue()
        hub: asyncio.Queue[Mapping[str, Any]] = asyncio.Queue()
        texts = {CLIENT: self.text, DEVICE: self.text} if side == CLIENT else None
        task = asyncio.ensure_future(
            self.tunnels.run(
                side, HubEnd(hub, program), uuid.UUID(request), seconds=600, audit=self.audit, texts=texts,
                prefix="terminal",
            )
        )  # fmt: skip
        return ProgramSocket(program, hub), task

    def connector(self) -> Any:
        @contextlib.asynccontextmanager
        async def opened(url: str, headers: Mapping[str, str]) -> AsyncIterator[ProgramSocket]:
            socket, task = self.end(DEVICE, url.rsplit("/", 1)[1])
            named = headers.get(terminal.ATTACH_HEADER)
            answers(socket, None if named is None else named.partition(":")[2])
            try:
                yield socket
            finally:
                socket.hub.put_nowait({"type": "websocket.disconnect"})
                await task

        return opened


class Flow(FakeFlow):
    """The view of a `terminal.attach` flow (`requests.service.Flow`) with `sleep`, the terminal's options and its
    follow-ups (`follow_ups`, answered into `answers` as `(follow-up ID, body, final)`)."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.context.terminal_options = self.options
        self.slept: list[float] = []
        self.follow_ups: list[FollowUp] = []
        self.answers: list[tuple[str, dict[str, Any], bool]] = []
        self.closed: str | None = None
        """A code: the hub no longer takes answers to follow-ups (`RequestClosed`)."""
        self.broken = 0
        """So many answers to follow-ups fail with another error (the device's database)."""
        self.ended: str | None = None
        """A code: the hub no longer serves the request when the device asks again (`Flow.confirm`)."""

    async def confirm(self, *, to: Any = None) -> None:
        if self.ended is not None:
            raise RequestClosed(self.ended)

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.seconds -= seconds  # `remaining` is the clock of the flow
        await asyncio.sleep(0)

    async def wait_follow_up(self, seconds: float) -> FollowUp | None:
        end = asyncio.get_running_loop().time() + seconds
        while not self.follow_ups and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.01)
        return self.follow_ups.pop(0) if self.follow_ups else None

    async def respond(self, body: Mapping[str, object], *, final: bool = False, to: Any = None) -> None:
        if to is None:
            await super().respond(body, final=final)
            return
        if self.closed is not None:
            raise RequestClosed(self.closed)
        if self.broken:
            self.broken -= 1
            raise RuntimeError("the device's database went away: secret detail")
        self.answers.append((to.request.id, dict(body), final))


def follow_up(body: Mapping[str, Any], number: int = 1) -> FollowUp:
    """A follow-up of the person's window, as the request service hands it to the flow."""
    request_id = f"0193a000-0000-7000-8000-00000000f{number:03d}"
    request = Incoming(request_id, "alice", "terminal.attach", "root", 0.0, dict(body), b"", "alice")
    return FollowUp(request)


REF = {
    "object": "01a1ee56-5e00-77de-99ef-6bbbf66c7d71",
    "name": "Bildschirmfoto 2026-12-04 um 10.15.png",
    "type": "image/png",
    "bytes": 52,
    "epoch": 3,
    "salt": "1qeuwFKpZqQHwXyAzc7TlleeBnfFXFARKq0VmDSPDz0",
    "digest": "O1ASMpxFhI6dxFpUdh1Tfs-nq0oTrksolonmb13Sefw",
}
FILES = {"session": SESSION, "files": [REF]}


async def cat(_context: Any, _vm: str, argv: Any) -> Any:
    """The VM's `sshd` stood in for: `cat` returns every byte, and records its arguments."""
    process = await asyncio.create_subprocess_exec(
        "cat", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    process.argv = list(argv)  # type: ignore[attr-defined]
    SPAWNED.append(process)
    return process


SPAWNED: list[Any] = []


async def _raise(error: BaseException) -> None:
    raise error


async def may_read(_context: Any, _session: str, _user: str) -> bool:
    return True


def options(wire: Wire, **changes: Any) -> terminal.TerminalOptions:
    async def locate(_context: Any, session: str) -> tuple[str, str | None] | None:
        return ("working", "agent-vm-1") if session == SESSION else None

    async def shell(_context: Any, vm: str, argv: Any, seconds: float) -> tuple[int, bytes]:
        assert (vm, list(argv), seconds) == ("agent-vm-1", ["hostkey"], terminal.HOST_KEY_SECONDS)
        return 0, f"{HOST}\n".encode()

    async def hold(_context: Any, _session: str) -> int | None:
        return 1

    values: dict[str, Any] = {
        "hold": hold,
        "pair_wait": 5.0,
        "connect": wire.connector(),
        "readable": may_read,
        "locate": locate,
        "shell": shell,
        "spawn": cat,
    }
    values.update(changes)
    return terminal.TerminalOptions(**values)


async def client(
    wire: Wire, flow: Flow, payload: bytes, *, wait: bool = True, during: Callable[[], Awaitable[None]] | None = None
) -> bytes:
    """The person's side once the device answered: join the tunnel, send `payload`, read it back, do `during` while
    the connection lasts, leave."""
    while wait and not flow.responses:
        await asyncio.sleep(0.01)
    key = b64u_decode(flow.responses[0][0]["key"], 32)
    socket, task = wire.end(CLIENT, flow.id)
    assert json.loads(await socket.recv())["type"] == "paired"
    tunnel = Tunnel(key, flow.id, "client")
    await socket.send(tunnel.seal(payload))
    echoed = tunnel.open(await socket.recv())
    if during is not None:
        await during()
    await socket.send(tunnel.seal(b""))  # the person's ssh ended
    socket.hub.put_nowait({"type": "websocket.disconnect"})
    await task
    return echoed


def test_the_handler_is_registered() -> None:
    assert {"terminal.attach": terminal.terminal_attach} == terminal.HANDLERS


def test_a_connection_carries_ssh_both_ways_and_ends_closed() -> None:
    async def main() -> Flow:
        wire = Wire()
        flow = Flow(dict(BODY))
        flow.options = options(wire)
        flow.context.terminal_options = flow.options
        handler = asyncio.ensure_future(terminal.terminal_attach(flow))  # type: ignore[arg-type]
        assert await client(wire, flow, b"SSH-2.0-OpenSSH_9.6\r\n") == b"SSH-2.0-OpenSSH_9.6\r\n"
        await asyncio.wait_for(handler, 10)
        assert wire.audits[0] == ("terminal.connect", {})
        assert SESSION not in attached.sessions()  # held only while the connection lasted
        return flow

    flow = asyncio.run(main())
    first, last = flow.responses[0], flow.responses[-1]
    assert (first[0]["step"], first[0]["host_key"], first[1]) == ("terminal", HOST, False)
    assert len(first[0]["key"]) == 43
    assert last == ({"step": "done", "reason": "closed"}, True)
    assert SPAWNED[-1].argv == ["sshd", SESSION, "write", KEY]
    assert "runner.terminal attached access=write" in flow.log()
    assert "runner.terminal closed reason=closed" in flow.log()
    assert KEY not in flow.log()
    assert HOST not in flow.log()


def test_the_access_the_hub_names_is_the_access_of_the_sshd() -> None:
    async def main() -> None:
        wire = Wire(text=paired(access="read"))
        flow = Flow(dict(BODY))
        flow.context.terminal_options = options(wire)
        handler = asyncio.ensure_future(terminal.terminal_attach(flow))  # type: ignore[arg-type]
        await client(wire, flow, b"x")
        await asyncio.wait_for(handler, 10)

    asyncio.run(main())
    assert SPAWNED[-1].argv == ["sshd", SESSION, "read", KEY]


@pytest.mark.parametrize(("number", "named"), [(7, f"{SESSION}:7"), (None, None)])
def test_a_terminal_is_counted_before_it_is_granted_and_named_to_the_hub(number: int | None, named: str | None) -> None:
    """ADR-4681 section 8: nobody gets the key of a tunnel before the device's store counts the terminal, and the hub
    learns its number with the join, before it pairs anybody; a subagent's session has none to name."""
    flow = Flow(dict(BODY))
    seen: list[Mapping[str, str]] = []

    async def hold(_context: Any, session: str) -> int | None:
        assert (session, flow.responses) == (SESSION, [])
        assert SESSION in attached.sessions()
        return number

    connector = joined(None if number is None else str(number))

    def connect(url: str, headers: Mapping[str, str]) -> Any:
        seen.append(headers)
        return connector(url, headers)

    flow.context.terminal_options = options(Wire(), hold=hold, connect=connect)
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert [headers.get(terminal.ATTACH_HEADER) for headers in seen] == [named]
    assert [body["step"] for body, _final in flow.responses] == ["terminal", "done"]


def joined(held: str | None) -> Any:
    """A connector whose hub answers the join with `held` in `HELD_HEADER`, and closes the tunnel after it."""

    @contextlib.asynccontextmanager
    async def opened(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        program: asyncio.Queue[Any] = asyncio.Queue()
        program.put_nowait(CLOSED)
        socket = ProgramSocket(program, asyncio.Queue())
        answers(socket, held)
        yield socket

    return opened


@pytest.mark.parametrize(
    ("held", "granted"),
    [
        ("7", True),
        (None, False),  # a hub of an older release, whatever it stored
        ("6", False),  # the hold of another terminal proves nothing for this one
    ],
)
def test_nobody_gets_a_terminal_before_the_hub_holds_the_task(held: str | None, granted: bool) -> None:
    """ADR-4681 section 8. Red before: at a hub that did not say that it holds the task the device took weaker signs
    for the proof, and the task closed while the person typed."""
    flow = Flow(dict(BODY))

    async def hold(_context: Any, _session: str) -> int | None:
        return 7

    flow.context.terminal_options = options(Wire(), hold=hold, connect=joined(held))
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    if granted:
        assert [body["step"] for body, _final in flow.responses] == ["terminal", "done"]
    else:
        assert flow.responses == [({"step": "failed", "code": "flow_unavailable"}, True)]
        assert "start_failed reason=unheld" in flow.log()


def test_a_hub_out_of_reach_is_named_to_the_window() -> None:
    """Red before: the window got a key for a tunnel the device never joined, and then an end without a reason."""

    @contextlib.asynccontextmanager
    async def unreachable(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        await _raise(OSError("refused"))
        yield  # never reached: entering the connection raised

    flow = Flow(dict(BODY))
    flow.context.terminal_options = options(Wire(), connect=unreachable)
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "upstream_unreachable"}, True)]
    assert "start_failed reason=unreachable" in flow.log()


def test_the_window_waits_longer_than_every_wait_of_the_device() -> None:
    """Else the person would see a mere timeout instead of the reason."""
    assert terminal.WAKE_SECONDS + terminal.HOST_KEY_SECONDS + OPEN_TIMEOUT_S < WAIT_S


def test_no_terminal_is_granted_when_it_cannot_be_counted() -> None:
    async def hold(_context: Any, _session: str) -> int | None:
        raise OSError("the database went away")

    flow = Flow(dict(BODY))
    flow.context.terminal_options = options(Wire(), hold=hold)
    with pytest.raises(OSError, match="went away"):  # the request service answers it
        asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == []
    assert attached.sessions() == frozenset()


@pytest.mark.parametrize(
    "body",
    [
        {**BODY, "extra": 1},
        {"session": SESSION, "window": WINDOW},
        {**BODY, "session": "s-1"},
        {**BODY, "window": 7},
        {**BODY, "public_key": "ssh-rsa AAAA"},
        {**BODY, "session": None},
    ],
)
def test_a_body_outside_the_contract_fails(body: dict[str, Any]) -> None:
    flow = Flow(body)
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "upstream_error"}, True)]


def test_a_session_without_its_pane_here_fails_no_terminal() -> None:
    flow = Flow({**BODY, "session": "0193a000-0000-7000-8000-0000000000ff"})
    flow.context.terminal_options = options(Wire())
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "no_terminal"}, True)]
    # the session counted as attached from the right check on, so a suspension never races the connecting person
    assert "0193a000-0000-7000-8000-0000000000ff" in attached.touched(attached.DELIVERY)
    assert attached.sessions() == frozenset()


@pytest.mark.parametrize(("status", "out"), [(1, HOST.encode()), (0, b"ssh-rsa AAAA"), (124, b"")])
def test_a_host_key_that_cannot_be_read_fails(status: int, out: bytes) -> None:
    async def shell(_context: Any, _vm: str, _argv: Any, _seconds: float) -> tuple[int, bytes]:
        return status, out

    flow = Flow(dict(BODY))
    flow.context.terminal_options = options(Wire(), shell=shell)
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "upstream_error"}, True)]
    assert f"start_failed status={status}" in flow.log()


def _served(wire: Wire, flow: Flow, opts: terminal.TerminalOptions, client_side: Any = None) -> str:
    async def main() -> str:
        served = asyncio.ensure_future(
            terminal.serve(flow, SESSION, "agent-vm-1", public_key=KEY, key=new_key(), opts=opts)  # type: ignore[arg-type]
        )
        if client_side is not None:
            await client_side()
        return await asyncio.wait_for(served, 10)

    return asyncio.run(main())


def test_no_window_in_time_is_unpaired() -> None:
    wire = Wire()
    flow = Flow(dict(BODY))
    assert _served(wire, flow, options(wire, pair_wait=0.05)) == "unpaired"


def test_a_pairing_for_another_session_or_without_access_is_refused() -> None:
    for text in (paired(session=str(uuid.UUID(int=5))), paired(access="admin"), "not json", '["paired"]'):
        wire = Wire(text=text)
        flow = Flow(dict(BODY))

        async def join(wire: Wire = wire, flow: Flow = flow) -> None:
            socket, task = wire.end(CLIENT, flow.id)
            await socket.recv()
            socket.hub.put_nowait({"type": "websocket.disconnect"})
            await task

        assert _served(wire, flow, options(wire), join) == "refused"
    assert terminal.paired_access(b"bytes", SESSION) is None


def test_a_tunnel_that_closes_before_the_pairing_is_closed() -> None:
    @contextlib.asynccontextmanager
    async def closing(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        program: asyncio.Queue[Any] = asyncio.Queue()
        socket = ProgramSocket(program, asyncio.Queue())
        program.put_nowait(CLOSED)
        yield socket

    flow = Flow(dict(BODY))
    assert _served(Wire(), flow, options(Wire(), connect=closing)) == "closed"


def test_an_unreachable_hub_and_a_broken_record_are_named() -> None:
    @contextlib.asynccontextmanager
    async def unreachable(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        await _raise(OSError("refused"))
        yield  # never reached: entering the connection raised

    flow = Flow(dict(BODY))
    assert _served(Wire(), flow, options(Wire(), connect=unreachable)) == "unreachable"

    wire = Wire()
    flow = Flow(dict(BODY))

    async def forged() -> None:
        socket, task = wire.end(CLIENT, flow.id)
        await socket.recv()
        await socket.send(b"\x00" * 40)  # no record of this tunnel's key
        await asyncio.sleep(0.2)
        socket.hub.put_nowait({"type": "websocket.disconnect"})
        await task

    assert _served(wire, flow, options(wire), forged) == "broken"


def test_the_requests_time_running_out_is_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire()
    flow = Flow(dict(BODY), seconds=vnc_requests.MARGIN_SECONDS + 0.3)
    monkeypatch.setattr(terminal, "END_WAIT", 0.5)

    async def stay() -> None:
        socket, _task = wire.end(CLIENT, flow.id)
        await socket.recv()

    assert _served(wire, flow, options(wire), stay) == "timeout"


def test_an_sshd_that_does_not_end_with_its_input_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_end` waits `END_WAIT` for the `sshd`, then hands it to `spawner.end` and returns: it ignores SIGTERM, so it is
    killed after the grace."""
    monkeypatch.setattr(terminal, "END_WAIT", 0.2)
    monkeypatch.setattr(spawner, "END_GRACE_S", 0.2)

    async def main() -> tuple[float, int | None]:
        process = await asyncio.create_subprocess_exec(
            "sh", "-c", "trap '' TERM; exec sleep 30", stdin=asyncio.subprocess.PIPE
        )
        loop = asyncio.get_running_loop()
        began = loop.time()
        await terminal._end(process)
        took = loop.time() - began
        while spawner._ends:  # its end: the kill after the grace, then the reap (it has no stdout to read)
            await asyncio.sleep(0.02)
        return took, process.returncode

    took, returncode = asyncio.run(main())
    assert took < 1.0
    assert returncode == -9


def test_a_cancelled_helper_and_a_cancelled_sshd_end_do_not_stay_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A flow closed while the helper runs (`vm_shell`) or while the `sshd` is awaited (`_end`): the process gets
    SIGTERM at once and SIGKILL after the grace (`spawner.abandon`), the cancellation goes on."""
    monkeypatch.setattr(spawner, "END_GRACE_S", 0.2)
    monkeypatch.setattr(terminal, "END_WAIT", 30.0)
    helper = tmp_path / "helper.pid"
    context = _limactl(tmp_path, f'echo "$$" > "{helper}"; exec /bin/sleep 30')

    def ended(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    async def main() -> tuple[bool, bool, int | None]:
        task = asyncio.ensure_future(terminal.vm_shell(context, "agent-vm-1", ["hostkey"], 30))
        while not helper.exists() or not helper.read_text(encoding="utf-8").strip():
            await asyncio.sleep(0.02)
        pid = int(helper.read_text(encoding="utf-8"))
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            cancelled = True
        else:
            cancelled = False
        for _ in range(250):  # the helper ends on SIGTERM and is reaped
            if ended(pid):
                break
            await asyncio.sleep(0.02)
        sshd = await asyncio.create_subprocess_exec(
            "sh", "-c", "trap '' TERM; exec sleep 30", stdin=asyncio.subprocess.PIPE
        )
        ending = asyncio.ensure_future(terminal._end(sshd))
        await asyncio.sleep(0.1)
        ending.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ending
        await asyncio.wait_for(sshd.wait(), 5)
        await asyncio.sleep(0.3)  # the timer of the helper's end runs as well
        return cancelled, ended(pid), sshd.returncode

    assert asyncio.run(main()) == (True, True, -9)


def test_a_helper_whose_descendant_keeps_stdout_does_not_hold_the_request(tmp_path: Path) -> None:
    """Seen 2026-12-17 for the work VMs, the same `limactl shell` here: the `ssh` waiting for the banner of a guest that
    does not answer keeps stdout open after the command was killed; the answer comes at the time limit all the same."""
    context = _limactl(tmp_path, f'/bin/sleep 30 & echo "$!" > "{tmp_path}/descendant"; exec /bin/sleep 30')

    async def main() -> tuple[tuple[int, bytes], float]:
        loop = asyncio.get_running_loop()
        began = loop.time()
        answer = await terminal.vm_shell(context, "agent-vm-1", ["hostkey"], 0.3)
        took = loop.time() - began
        os.kill(int((tmp_path / "descendant").read_text(encoding="utf-8")), 9)  # the guest goes
        while spawner._ends:
            await asyncio.sleep(0.02)
        return answer, took

    answer, took = asyncio.run(main())
    assert answer == (124, b"")
    assert took < 2.0  # the time limit, not the descendant's 30 s


def test_a_paused_session_is_woken_and_its_pane_awaited() -> None:
    states = iter([("suspended", None), ("resuming", None), ("agent_starting", "agent-vm-2")])
    woken: list[str] = []

    async def locate(_context: Any, _session: str) -> tuple[str, str | None]:
        return next(states)

    async def wake(_context: Any, session: str) -> object:
        woken.append(session)
        return "resumed"

    flow = Flow(dict(BODY))
    opts = terminal.TerminalOptions(locate=locate, wake=wake)
    found = asyncio.run(terminal.ready(flow, SESSION, opts, flow.remaining()))  # type: ignore[arg-type]
    assert found == "agent-vm-2"
    assert woken == [SESSION]
    assert flow.slept == [terminal.POLL_SECONDS, terminal.POLL_SECONDS]
    assert "runner.terminal waking" in flow.log()


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([("suspended", "vm"), ("stopped", None)], None),  # it ended instead
        ([("suspended", "vm"), ("suspended", "vm"), ("suspended", "vm")], None),  # not back in time
        ([("suspended", "vm"), None], None),  # gone from this device
        ([("working", None)], None),  # a pane without a VM row
        ([("stopping", "vm")], None),
        ([("idle", "vm")], "vm"),
    ],
)
def test_without_a_pane_in_time_there_is_no_terminal(states: list[Any], expected: str | None) -> None:
    found = iter(states)

    async def locate(_context: Any, _session: str) -> Any:
        return next(found)

    async def wake(_context: Any, _session: str) -> object:
        return None

    flow = Flow(dict(BODY))
    opts = terminal.TerminalOptions(locate=locate, wake=wake, wake_wait=terminal.POLL_SECONDS)
    assert asyncio.run(terminal.ready(flow, SESSION, opts, flow.remaining())) == expected  # type: ignore[arg-type]


def test_a_slow_wake_is_answered_while_the_window_waits() -> None:
    """Red before: the wait for the pane began only after the resume, so a resume of 65 s and the whole wait after it
    went past the end of the window's own wait, and the person saw a mere timeout."""
    flow = Flow(dict(BODY))
    began = flow.remaining()

    async def slow_right(_context: Any, _session: str, _user: str) -> bool:
        flow.seconds -= 10
        return True

    async def locate(_context: Any, _session: str) -> tuple[str, str | None]:
        return "suspended", None

    async def wake(_context: Any, _session: str) -> object:
        flow.seconds -= 65
        return "resumed"

    flow.context.terminal_options = options(Wire(), readable=slow_right, locate=locate, wake=wake)
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "no_terminal"}, True)]
    used = began - flow.remaining()
    assert used == terminal.WAKE_SECONDS
    assert used + terminal.HOST_KEY_SECONDS + OPEN_TIMEOUT_S < WAIT_S


def test_a_wake_that_hangs_is_answered_in_time_and_goes_on() -> None:
    """Red before: the request waited for the resume without an end. The resume itself is never cut off halfway."""
    ended: list[str] = []

    async def main() -> Flow:
        awake = asyncio.Event()
        flow = Flow(dict(BODY))

        async def locate(_context: Any, _session: str) -> tuple[str, str | None]:
            return "suspended", None

        async def wake(_context: Any, session: str) -> object:
            await awake.wait()
            ended.append(session)
            return "resumed"

        # 0.25 is exact in binary: the clock of `Flow` moves only by what is slept, and a rounded rest would never go
        flow.context.terminal_options = options(Wire(), locate=locate, wake=wake, wake_wait=0.25)
        await asyncio.wait_for(terminal.terminal_attach(flow), 10)  # type: ignore[arg-type]
        assert ended == []
        [waking] = terminal._wakes
        awake.set()
        await asyncio.wait_for(waking, 10)
        return flow

    flow = asyncio.run(main())
    assert flow.responses == [({"step": "failed", "code": "no_terminal"}, True)]
    assert ended == [SESSION]


def test_a_wake_that_fails_is_the_requests_error() -> None:
    async def locate(_context: Any, _session: str) -> tuple[str, str | None]:
        return "suspended", None

    async def wake(_context: Any, _session: str) -> object:
        raise OSError("the database went away")

    flow = Flow(dict(BODY))
    flow.context.terminal_options = options(Wire(), locate=locate, wake=wake)
    with pytest.raises(OSError, match="went away"):  # the request service answers it
        asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert "wake_failed" not in flow.log()  # told once, by the request


LOOKUPS = ("right", "first pane", "last pane")


def _looking(flow: Flow, slow: str, lookup: Callable[[], Awaitable[None]], wake_wait: float) -> None:
    """Options of `flow` whose lookup `slow` (`LOOKUPS`) awaits `lookup` first. Every lookup finds what grants a
    terminal; for the last one the session is paused before, and woken at once."""
    asked: list[str] = []

    async def right(_context: Any, _session: str, _user: str) -> bool:
        if slow == "right":
            await lookup()
        return True

    async def locate(_context: Any, _session: str) -> tuple[str, str | None]:
        asked.append("pane")
        if slow == "last pane" and len(asked) == 1:
            return "suspended", None
        if slow != "right":
            await lookup()
        return "idle", "agent-vm-1"

    async def wake(_context: Any, _session: str) -> object:
        return "resumed"

    flow.context.terminal_options = options(Wire(), readable=right, locate=locate, wake=wake, wake_wait=wake_wait)


@pytest.mark.parametrize("slow", LOOKUPS)
def test_a_lookup_that_stalls_is_answered_in_time(slow: str) -> None:
    """Red before: no lookup of the right or of the pane had an end, so the window gave up first."""
    cut: list[str] = []

    async def main() -> Flow:
        flow = Flow(dict(BODY))

        async def stall() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cut.append(slow)
                raise

        # the last lookup begins after one poll; 0.25 s are left for the one that stalls
        wake_wait = 0.25 + (terminal.POLL_SECONDS if slow == "last pane" else 0.0)
        _looking(flow, slow, stall, wake_wait)
        await asyncio.wait_for(terminal.terminal_attach(flow), 10)  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        return flow

    flow = asyncio.run(main())
    assert flow.responses == [({"step": "failed", "code": "no_terminal"}, True)]
    assert cut == [slow]  # the stalled lookup does not stay behind
    assert terminal._lookups == set()


@pytest.mark.parametrize("slow", LOOKUPS)
def test_a_pane_found_after_the_time_is_not_granted(slow: str) -> None:
    """Red before: a lookup that answered late still granted a terminal, to a window that had given up."""
    flow = Flow(dict(BODY))

    async def late() -> None:
        flow.seconds -= terminal.WAKE_SECONDS

    _looking(flow, slow, late, terminal.WAKE_SECONDS)
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "no_terminal"}, True)]


def test_a_lookup_that_fails_while_it_is_cut_off_is_logged_by_its_type() -> None:
    async def main() -> Flow:
        flow = Flow(dict(BODY))

        async def broken() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise OSError("the connection broke: secret detail") from None

        _looking(flow, "first pane", broken, 0.1)
        await asyncio.wait_for(terminal.terminal_attach(flow), 10)  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        return flow

    flow = asyncio.run(main())
    assert flow.responses == [({"step": "failed", "code": "no_terminal"}, True)]
    assert "runner.terminal lookup_failed error=OSError" in flow.log()
    assert "secret detail" not in flow.log()


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_wake_that_fails_after_its_request_is_logged(cancelled: bool) -> None:
    """Red before: nobody read the error of a resume whose request was answered at its time limit, or replaced by a
    newer one of the same window; the event loop reported it, with its text, once the task was collected."""
    unread: list[str] = []

    async def main() -> Flow:
        asyncio.get_running_loop().set_exception_handler(lambda _loop, told: unread.append(str(told["message"])))
        goes_on = asyncio.Event()
        flow = Flow(dict(BODY))

        async def locate(_context: Any, _session: str) -> tuple[str, str | None]:
            return "suspended", None

        async def wake(_context: Any, _session: str) -> object:
            await goes_on.wait()
            raise OSError("the database went away: secret detail")

        wake_wait = 30.0 if cancelled else 0.25
        flow.context.terminal_options = options(Wire(), locate=locate, wake=wake, wake_wait=wake_wait)
        handler = asyncio.ensure_future(terminal.terminal_attach(flow))  # type: ignore[arg-type]
        if cancelled:
            while not terminal._wakes:
                await asyncio.sleep(0.01)
            handler.cancel()
        await asyncio.wait([handler], timeout=10)
        assert handler.cancelled() == cancelled
        assert "wake_failed" not in flow.log()
        goes_on.set()
        for _ in range(100):
            if not terminal._wakes:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        gc.collect()  # a task whose error nobody read tells the loop when it is collected
        return flow

    flow = asyncio.run(main())
    assert flow.responses == ([] if cancelled else [({"step": "failed", "code": "no_terminal"}, True)])
    assert flow.log().count("runner.terminal wake_failed error=OSError") == 1
    assert "secret detail" not in flow.log()
    assert unread == []


def test_locate_reads_the_session_and_its_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {
        "a": SimpleNamespace(state="idle", vm_id="vm-1"),
        "b": SimpleNamespace(state="suspended", vm_id=None),
        "c": SimpleNamespace(state="working", vm_id="vm-gone"),
        "e": SimpleNamespace(state="idle", vm_id="vm-old"),
        "first": SimpleNamespace(state="idle", vm_id="vm-before"),
        "second": SimpleNamespace(state="idle", vm_id="vm-1"),
        "second-before": SimpleNamespace(state="idle", vm_id="vm-before"),
        "third": SimpleNamespace(state="idle", vm_id="vm-1"),
    }
    # the agent program of the session's records (`runner.session.agent_program`; null: the first one)
    programs = {
        "a": None,
        "first": "claude-code",
        "second": "codex-app-server",
        "second-before": "codex-app-server",
        "third": "antigravity-cli",
    }

    async def get(_conn: Any, session: str) -> Any:
        return rows.get(session)

    async def vm_get(_pool: Any, vm_id: str) -> Any:
        return None if vm_id == "vm-gone" else SimpleNamespace(id=vm_id, lima_name=f"agent-{vm_id}")

    async def current(_pool: Any, vm_id: str, change: Any) -> bool:
        if change == terminal.PROGRAM_GUEST:
            return vm_id != "vm-before"  # a golden from before the second program's terminal
        assert change == terminal.GUEST
        return vm_id != "vm-old"  # a golden from before the helper

    monkeypatch.setattr(guest_features, "current_guest", current)

    class Connection:
        async def execute(self, sql: str, params: tuple[str]) -> Any:
            assert sql == gateways.PROGRAM_SQL

            async def fetchone() -> tuple[str | None] | None:
                return (programs[params[0]],) if params[0] in programs else None

            return SimpleNamespace(fetchone=fetchone)

    class Pool:
        @contextlib.asynccontextmanager
        async def connection(self) -> AsyncIterator[object]:
            yield Connection()

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(vm_records, "get", vm_get)
    context = SimpleNamespace(pool=Pool())

    async def main() -> list[Any]:
        names = ("a", "b", "c", "d", "e", "first", "second", "second-before", "third")
        return [await terminal.locate(context, name) for name in names]

    assert asyncio.run(main()) == [
        ("idle", "agent-vm-1"),
        ("suspended", None),
        ("working", None),
        None,
        ("idle", None),
        ("idle", "agent-vm-before"),
        ("idle", "agent-vm-1"),
        ("idle", None),  # its golden gives the second program no pane
        ("idle", None),  # the third program has none
    ]


def test_a_requester_without_the_right_wakes_nothing_and_learns_nothing() -> None:
    """The device checks the requester's right on the session's task before it wakes the session or says whether it
    runs here: someone without it gets `no_terminal`, as for a session that is not there, and nothing is resumed."""
    woken: list[str] = []

    async def locate(_context: Any, _session: str) -> tuple[str, str | None]:
        return "suspended", "agent-vm-1"

    async def wake(_context: Any, session: str) -> object:
        woken.append(session)
        return "resumed"

    async def refused(_context: Any, session: str, user: str) -> bool:
        assert (session, user) == (SESSION, "alice")
        return False

    flow = Flow(dict(BODY))
    flow.context.terminal_options = options(Wire(), locate=locate, wake=wake, readable=refused)
    asyncio.run(terminal.terminal_attach(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "no_terminal"}, True)]
    assert woken == []


def test_readable_reads_the_right_from_the_verified_log(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {
        "a": SimpleNamespace(org_id="org-1", wg_id="wg-1", depth=0),
        "b": SimpleNamespace(org_id="org-gone", wg_id="wg-1", depth=0),
        "c": SimpleNamespace(org_id="org-1", wg_id="wg-1", depth=1),  # a subagent's pane: its task's right (E-56)
    }

    async def get(_conn: Any, session: str) -> Any:
        return rows.get(session)

    class State:
        def can_read(self, user: str, scope: str, scope_id: str) -> bool:
            return (user, scope, scope_id) == ("alice", "wg", "wg-1")

    class Book:
        loaded = 0

        async def ensure_loaded(self, _conn: Any) -> None:
            Book.loaded += 1

        def log(self, org: str) -> Any:
            return SimpleNamespace(state=State()) if org == "org-1" else None

    class Pool:
        @contextlib.asynccontextmanager
        async def connection(self) -> AsyncIterator[object]:
            yield object()

    @contextlib.asynccontextmanager
    async def org_session(_pool: Any) -> AsyncIterator[object]:
        yield object()

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(terminal, "book_for", lambda _context: Book())
    monkeypatch.setattr(terminal, "org_session", org_session)
    context = SimpleNamespace(pool=Pool())

    async def main() -> list[bool]:
        return [
            await terminal.readable(context, "a", "alice"),
            await terminal.readable(context, "a", "mallory"),
            await terminal.readable(context, "b", "alice"),
            await terminal.readable(context, "unknown", "alice"),
            await terminal.readable(context, "c", "alice"),
            await terminal.readable(context, "c", "mallory"),
        ]

    assert asyncio.run(main()) == [True, False, False, False, True, False]
    assert Book.loaded == 5


CHILD = "0193a000-0000-7000-8000-000000000002"


def test_wake_asks_the_prompt_delivery_or_the_subagent_controller(monkeypatch: pytest.MonkeyPatch) -> None:
    """A main session is woken by the prompt delivery, a subagent by the subagent controller (E-56, 2026-12-04); a
    session this device does not know, or a part that is not there, wakes nothing."""
    rows = {SESSION: SimpleNamespace(depth=0), CHILD: SimpleNamespace(depth=1)}

    async def get(_conn: Any, session: str) -> Any:
        return rows.get(session)

    class Pool:
        @contextlib.asynccontextmanager
        async def connection(self) -> AsyncIterator[object]:
            yield object()

    class Deliverer:
        async def wake_session(self, session: str) -> str:
            return f"woken {session}"

    class Turns:
        async def wake_child(self, session: str) -> str:
            return f"child woken {session}"

    monkeypatch.setattr(records, "get", get)
    context = SimpleNamespace(pool=Pool())
    monkeypatch.setattr(deliver, "existing", lambda _context: Deliverer())
    monkeypatch.setattr(subagent_controller, "existing", lambda _context: SimpleNamespace(turns=Turns()))
    assert asyncio.run(terminal.wake(context, SESSION)) == f"woken {SESSION}"
    assert asyncio.run(terminal.wake(context, CHILD)) == f"child woken {CHILD}"
    assert asyncio.run(terminal.wake(context, "0193a000-0000-7000-8000-0000000000ff")) is None
    monkeypatch.setattr(deliver, "existing", lambda _context: None)
    monkeypatch.setattr(subagent_controller, "existing", lambda _context: None)
    assert asyncio.run(terminal.wake(context, SESSION)) is None
    assert asyncio.run(terminal.wake(context, CHILD)) is None


def _limactl(tmp_path: Path, script: str) -> Any:
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "limactl"
    program.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return SimpleNamespace(host=SimpleNamespace(env={"PATH": str(folder)}))


def test_the_helper_runs_as_root_in_the_vm_over_the_lima_shell(tmp_path: Path) -> None:
    context = _limactl(tmp_path, 'echo "$@"; exit 3')
    argv = terminal.limactl_argv(context, "agent-vm-1", ["hostkey"])
    assert argv[1:] == ["shell", "--workdir", "/", "agent-vm-1", "sudo", "-n", terminal.HELPER, "hostkey"]
    assert argv[0] == str(tmp_path / "bin" / "limactl")
    code, out = asyncio.run(terminal.vm_shell(context, "agent-vm-1", ["hostkey"], 5))
    assert code == 3
    assert out.decode().split() == argv[1:]
    assert terminal.limactl_argv(SimpleNamespace(host=SimpleNamespace(env={"PATH": "/nowhere"})), "v", [])[0] == (
        "limactl"
    )


def test_a_helper_that_does_not_answer_in_time_is_ended(tmp_path: Path) -> None:
    context = _limactl(tmp_path, "exec /bin/sleep 30")
    assert asyncio.run(terminal.vm_shell(context, "agent-vm-1", ["hostkey"], 0.2)) == (124, b"")


def test_the_output_and_the_end_of_a_helper_share_one_time_limit(tmp_path: Path) -> None:
    """The helper closes its output after more than half of the limit and then does not end: with a limit for each of
    the two waits the answer would come only after 3.2 s."""
    context = _limactl(tmp_path, "/bin/sleep 1.2; exec >&-; exec /bin/sleep 30")

    async def main() -> tuple[tuple[int, bytes], float]:
        loop = asyncio.get_running_loop()
        began = loop.time()
        answer = await terminal.vm_shell(context, "agent-vm-1", ["hostkey"], 2.0)
        took = loop.time() - began
        while spawner._ends:
            await asyncio.sleep(0.02)
        return answer, took

    answer, took = asyncio.run(main())
    assert answer == (124, b"")
    assert 1.9 < took < 2.8


def test_the_sshd_runs_with_both_pipes(tmp_path: Path) -> None:
    context = _limactl(tmp_path, 'read line; echo "got $line $7 $8"')

    async def main() -> bytes:
        process = await terminal.vm_spawn(context, "agent-vm-1", ["sshd", SESSION])
        process.stdin.write(b"hello\n")
        await process.stdin.drain()
        out = await process.stdout.read()
        await process.wait()
        return bytes(out)

    assert asyncio.run(main()) == f"got hello {terminal.HELPER} sshd\n".encode()


def test_the_default_options_are_the_real_ones() -> None:
    assert terminal.options(SimpleNamespace()) == terminal.TerminalOptions()
    found = terminal.TerminalOptions(pair_wait=1)
    assert terminal.options(SimpleNamespace(terminal_options=found)) is found


# --- files into the window (ADR-544 section "Files into the window") ---


class Placed:
    """The deliverer's `place_files`, stood in for: what it was asked, and its answer or error."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.asked: list[tuple[str, str, list[Mapping[str, Any]]]] = []

    async def __call__(self, _context: Any, session: str, directory: str, refs: Sequence[Mapping[str, Any]]) -> Any:
        self.asked.append((session, directory, list(refs)))
        if self.error is not None:
            raise self.error
        return [f"/srv/sessions/{session}/work/{directory}/1-Bildschirmfoto_2026-12-04_um_10.15.png"]


def test_the_files_of_the_window_are_placed_while_the_connection_lasts() -> None:
    placed = Placed()

    async def main() -> Flow:
        wire = Wire()
        flow = Flow(dict(BODY))
        flow.context.terminal_options = options(wire, place=placed)

        async def drop() -> None:
            flow.follow_ups.append(follow_up(FILES))
            while not flow.answers:
                await asyncio.sleep(0.01)

        handler = asyncio.ensure_future(terminal.terminal_attach(flow))  # type: ignore[arg-type]
        assert await client(wire, flow, b"x", during=drop) == b"x"
        await asyncio.wait_for(handler, 10)
        return flow

    flow = asyncio.run(main())
    directory = "attachments/window-0193a000-0000-7000-8000-00000000f001"
    assert placed.asked == [(SESSION, directory, [REF])]
    path = f"/srv/sessions/{SESSION}/work/{directory}/1-Bildschirmfoto_2026-12-04_um_10.15.png"
    assert flow.answers == [("0193a000-0000-7000-8000-00000000f001", {"step": "files", "paths": [path]}, False)]
    assert flow.responses[-1] == ({"step": "done", "reason": "closed"}, True)  # the connection went on to its end
    assert "runner.terminal files_placed count=1" in flow.log()
    assert "Bildschirmfoto" not in flow.log()  # never a name


def _answers(flow: Flow, access: str, place: Any, *bodies: Mapping[str, Any]) -> list[tuple[str, dict[str, Any], bool]]:
    """The answers of the device to `bodies`, one follow-up each, on a connection with `access`."""
    flow.follow_ups = [follow_up(body, number) for number, body in enumerate(bodies, 1)]
    flow.seconds = 0.2
    asyncio.run(terminal.files(flow, SESSION, access, options(Wire(), place=place)))  # type: ignore[arg-type]
    return flow.answers


def test_a_readers_window_places_nothing() -> None:
    placed = Placed()
    flow = Flow(dict(BODY))
    assert _answers(flow, "read", placed, FILES) == [
        ("0193a000-0000-7000-8000-00000000f001", {"step": "failed", "code": "forbidden"}, False)
    ]
    assert placed.asked == []
    assert "runner.terminal files_refused code=forbidden" in flow.log()


def test_a_request_the_hub_no_longer_serves_places_nothing() -> None:
    """ADR-4880: the agent that signed it was revoked after the device fetched it."""
    placed = Placed()
    flow = Flow(dict(BODY))
    flow.ended = "not_found"
    assert _answers(flow, "write", placed, FILES)[0][1] == {"step": "failed", "code": "forbidden"}
    assert placed.asked == []
    assert "runner.terminal files_refused code=not_found" in flow.log()


@pytest.mark.parametrize("lost", [1, 2], ids=["root", "follow_up"])
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (HubTransportError("hub_unreachable"), "upstream_unreachable"),
        (HubRefusal(429, "rate_limited", retry_after=1), "upstream_unreachable"),
        (HubRefusal(503, "unavailable"), "upstream_unreachable"),
        (HubRefusal(404, "not_found"), "forbidden"),  # the hub serves the request no more: a real refusal
    ],
    ids=["no_answer", "429", "503", "404"],
)
def test_only_a_refusal_of_the_hub_is_forbidden_and_the_next_files_are_placed(
    error: Exception, code: str, lost: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4880: the hub is asked about the root and about the follow-up, and the GET number `lost` ends with `error`.
    Nothing is placed then, no answer is final, and the next attempt succeeds. Red before: a hub without an answer, and
    later a `429` and a `503`, read `forbidden`, as if the connection could only read, although nobody had refused."""
    asked: list[str] = []

    async def request(method: str, path: str) -> dict[str, Any]:
        asked.append(f"{method} {path}")
        if len(asked) == lost:
            raise error
        return {}

    flow = Flow(dict(BODY))
    context: Any = SimpleNamespace(host=SimpleNamespace(clock=None, sleep=None), log=flow.context.log)
    sync: Any = SimpleNamespace(client=SimpleNamespace(request=request))
    root = Incoming(flow.id, "alice", "terminal.attach", "", 0.0, dict(BODY), b"", "alice")
    # the real question of the request service, over a hub connection on which one GET ends with `error`
    monkeypatch.setattr(flow, "confirm", RequestFlow(RequestService(context, sync, {}), root, 0.0).confirm)
    placed = Placed()
    answers = _answers(flow, "write", placed, FILES, FILES)
    first, second = (f"0193a000-0000-7000-8000-00000000f00{number}" for number in (1, 2))
    assert answers[0] == (first, {"step": "failed", "code": code}, False)
    assert (answers[1][0], answers[1][1]["step"], answers[1][2]) == (second, "files", False)
    assert placed.asked == [(SESSION, f"attachments/window-{second}", [REF])]  # nothing for the first
    served = [f"GET /v1/device/requests/{request_id}" for request_id in (flow.id, first, flow.id, second)]
    assert asked == (served if lost == 2 else [served[0], *served[2:]])
    said = "not_found" if code == "forbidden" else "hub_unreachable"
    assert f"runner.terminal files_refused code={said}" in flow.log()


def test_a_follow_up_outside_the_contract_places_nothing() -> None:
    placed = Placed()
    bodies: list[Mapping[str, Any]] = [
        {"session": str(uuid.UUID(int=9)), "files": [REF]},  # another session than the connection's
        {"session": SESSION},
        {"session": SESSION, "files": []},
        {"session": SESSION, "files": [{**REF, "extra": 1}]},
        {"session": SESSION, "files": [REF, REF]},  # one object twice
        {**FILES, "window": WINDOW},
        {"session": SESSION, "files": "x"},
    ]
    answers = _answers(Flow(dict(BODY)), "write", placed, *bodies)
    assert [answer[1] for answer in answers] == [{"step": "failed", "code": "upstream_error"}] * len(bodies)
    assert all(not final for _id, _body, final in answers)
    assert placed.asked == []


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (PromptRefused(UNREADABLE), "upstream_error"),  # not complete at the hub, or it does not verify
        (GuestRefused("files_import", 413, "too_large"), "upstream_error"),
        (GuestUnreachable("files_import"), "upstream_unreachable"),
        (RunnerError("vm_not_running"), "upstream_unreachable"),
        (RunnerError("attachment_unavailable"), "upstream_unreachable"),
    ],
)
def test_a_file_that_cannot_be_placed_is_named(error: BaseException, code: str) -> None:
    flow = Flow(dict(BODY))
    assert _answers(flow, "write", Placed(error), FILES)[0][1:] == ({"step": "failed", "code": code}, False)


def test_an_unexpected_error_fails_that_follow_up_only() -> None:
    """The device's database or a key that does not open: that follow-up is answered `upstream_error` (logged by the
    error's type, never its text), and the next follow-up of the connection is placed as usual."""

    class Flaky(Placed):
        async def __call__(self, context: Any, session: str, directory: str, refs: Sequence[Mapping[str, Any]]) -> Any:
            if not self.asked:
                self.asked.append((session, directory, list(refs)))
                raise ValueError("the database went away: secret detail")
            return await super().__call__(context, session, directory, refs)

    flow = Flow(dict(BODY))
    answers = _answers(flow, "write", Flaky(), FILES, FILES)
    assert [answer[1]["step"] for answer in answers] == ["failed", "files"]
    assert answers[0][1] == {"step": "failed", "code": "upstream_error"}
    assert not any(final for _id, _body, final in answers)
    assert "runner.terminal files_failed error=ValueError" in flow.log()
    assert "secret detail" not in flow.log()


def test_an_answer_that_cannot_be_sent_ends_nothing() -> None:
    """Sending one answer fails with another error than the hub's refusal: logged by its type, and the next follow-up
    of the connection is still answered."""
    flow = Flow(dict(BODY))
    flow.broken = 1
    answers = _answers(flow, "write", Placed(), FILES, FILES)
    assert [answer[0] for answer in answers] == ["0193a000-0000-7000-8000-00000000f002"]
    assert "runner.terminal files_unanswered error=RuntimeError" in flow.log()
    assert "secret detail" not in flow.log()


def test_an_answer_the_hub_no_longer_takes_ends_nothing() -> None:
    flow = Flow(dict(BODY))
    flow.closed = "forbidden"
    assert _answers(flow, "write", Placed(), FILES, FILES) == []
    assert flow.log().count("runner.terminal files_unanswered code=forbidden") == 2


def test_place_asks_the_prompt_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    class Deliverer:
        async def place_files(self, session: str, directory: str, refs: Sequence[Mapping[str, Any]]) -> list[str]:
            return [f"{session}/{directory}/{len(refs)}"]

    monkeypatch.setattr(deliver, "existing", lambda _context: Deliverer())
    assert asyncio.run(terminal.place(object(), SESSION, "d", [REF])) == [f"{SESSION}/d/1"]
    monkeypatch.setattr(deliver, "existing", lambda _context: None)
    with pytest.raises(RunnerError) as missing:
        asyncio.run(terminal.place(object(), SESSION, "d", [REF]))
    assert missing.value.code == "attachment_unavailable"


def test_attached_counts_each_connection_of_a_session() -> None:
    with attached.held("s1"), attached.held("s1"):
        assert attached.sessions() == frozenset({"s1"})
    assert attached.sessions() == frozenset()
    with pytest.raises(RuntimeError), attached.held("s2"):
        raise RuntimeError
    assert "s2" not in attached.sessions()


def test_each_consumer_sees_an_attach_on_its_own() -> None:
    """The prompt delivery and the subagent controller each look at the attaches since their own last look: one that
    looks never takes an attach away from the other (KONZEPT E-56, change of 2026-12-04)."""
    with attached.held("s3"):
        pass
    assert attached.touched(attached.DELIVERY) == frozenset({"s3"})
    assert attached.touched(attached.DELIVERY) == frozenset()
    assert attached.touched(attached.SUBAGENTS) == frozenset({"s3"})
    assert attached.touched(attached.SUBAGENTS) == frozenset()
    with attached.held("s4"):
        assert attached.touched(attached.SUBAGENTS) == frozenset({"s4"})
        assert attached.touched(attached.SUBAGENTS) == frozenset({"s4"})  # attached now
    attached.clear()
    assert attached.touched(attached.DELIVERY) == frozenset()
