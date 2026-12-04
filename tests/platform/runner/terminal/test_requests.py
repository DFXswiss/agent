"""U-RUN-terminal (KONZEPT E-56, ADR-544): the device end of the person's terminal - the request's form, the session's
pane on this device (woken when it was paused), the VM's host key, the hub's pairing with its access, one `sshd` in
the VM joined with the tunnel, every way a connection ends, and the Lima shell that reaches the VM. The hub's relay is
the real one (`agent_hub.vnc.relay`, joined in memory as in the VNC suites); the VM's `sshd` is stood in for by `cat`
(the tunnel carries its bytes unchanged both ways)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import stat
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.vnc.relay import CLIENT, DEVICE, Tunnels
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.prompts import deliver
from agent_runner.sessions import records
from agent_runner.subagents import controller as subagent_controller
from agent_runner.subagents import guest_features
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
            try:
                yield socket
            finally:
                socket.hub.put_nowait({"type": "websocket.disconnect"})
                await task

        return opened


class Flow(FakeFlow):
    """The view of a `terminal.attach` flow (`requests.service.Flow`) with `sleep` and the terminal's options."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.context.terminal_options = self.options
        self.slept: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        await asyncio.sleep(0)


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

    values: dict[str, Any] = {
        "pair_wait": 5.0,
        "connect": wire.connector(),
        "readable": may_read,
        "locate": locate,
        "shell": shell,
        "spawn": cat,
    }
    values.update(changes)
    return terminal.TerminalOptions(**values)


async def client(wire: Wire, flow: Flow, payload: bytes, *, wait: bool = True) -> bytes:
    """The person's side once the device answered: join the tunnel, send `payload`, read it back, leave."""
    while wait and not flow.responses:
        await asyncio.sleep(0.01)
    key = b64u_decode(flow.responses[0][0]["key"], 32)
    socket, task = wire.end(CLIENT, flow.id)
    assert json.loads(await socket.recv())["type"] == "paired"
    tunnel = Tunnel(key, flow.id, "client")
    await socket.send(tunnel.seal(payload))
    echoed = tunnel.open(await socket.recv())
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
    monkeypatch.setattr(terminal, "END_WAIT", 0.2)

    async def main() -> int | None:
        process = await asyncio.create_subprocess_exec(
            "sh", "-c", "trap '' TERM; sleep 30", stdin=asyncio.subprocess.PIPE
        )
        await terminal._end(process)
        return process.returncode

    assert asyncio.run(main()) == -9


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
    assert asyncio.run(terminal.ready(flow, SESSION, opts)) == "agent-vm-2"  # type: ignore[arg-type]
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
    assert asyncio.run(terminal.ready(flow, SESSION, opts)) == expected  # type: ignore[arg-type]


def test_locate_reads_the_session_and_its_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {
        "a": SimpleNamespace(state="idle", vm_id="vm-1"),
        "b": SimpleNamespace(state="suspended", vm_id=None),
        "c": SimpleNamespace(state="working", vm_id="vm-gone"),
        "e": SimpleNamespace(state="idle", vm_id="vm-old"),
    }

    async def get(_conn: Any, session: str) -> Any:
        return rows.get(session)

    async def vm_get(_pool: Any, vm_id: str) -> Any:
        return None if vm_id == "vm-gone" else SimpleNamespace(lima_name=f"agent-{vm_id}")

    async def current(_pool: Any, vm_id: str, change: Any) -> bool:
        assert change == terminal.GUEST
        return vm_id != "vm-old"  # a golden from before the helper

    monkeypatch.setattr(guest_features, "current_guest", current)

    class Pool:
        @contextlib.asynccontextmanager
        async def connection(self) -> AsyncIterator[object]:
            yield object()

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(vm_records, "get", vm_get)
    context = SimpleNamespace(pool=Pool())

    async def main() -> list[Any]:
        return [await terminal.locate(context, name) for name in ("a", "b", "c", "d", "e")]

    assert asyncio.run(main()) == [
        ("idle", "agent-vm-1"),
        ("suspended", None),
        ("working", None),
        None,
        ("idle", None),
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
