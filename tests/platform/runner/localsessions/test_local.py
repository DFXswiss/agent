"""U-RUN-local (ADR-308, 05-runner.md section 18): the private tmux server, the section `local_sessions`, adopting,
recording, typing and controlling the local sessions of the own Mac. tmux is a fake of the `run` seam of
`agent_guest.tmux.Tmux` that keeps sessions and their options; the outbox records what it gets."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_guest import tmux
from agent_runner.localsessions import adopt, consumers, desired, host, reconcile, tasks
from agent_runner.prompts import hints
from agent_runner.reconcile import wire

SESSION = "0190f000-0000-7000-8000-0000000000a1"
TASK = "0190f000-0000-7000-8000-000000000001"
ORG = "0190f000-0000-7000-8000-0000000000c1"
WG = "0190f000-0000-7000-8000-0000000000b1"
OWNER = "0190f000-0000-7000-8000-0000000000e1"
OTHER = "0190f000-0000-7000-8000-0000000000e2"
NAME = f"s-{SESSION}"


@dataclass
class FakeTmux:
    """Sessions `{name: {option: value}}`, the pane size, the calls; a failing `send-keys` when `broken`."""

    sessions: dict[str, dict[str, str]] = field(default_factory=dict)
    size: str = "120 40"
    calls: list[list[str]] = field(default_factory=list)
    broken: bool = False

    def __call__(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        args = list(argv)[3:]
        self.calls.append(args)
        command, target = args[0], next((a for a in args if a.startswith("=")), "")
        name = target[1:].rstrip(":")
        known = name in self.sessions
        out, code = "", 0 if known else 1
        if command == "show-options" and known:
            out = self.sessions[name].get(args[-1], "")
        elif command == "display-message":
            out = self.size
        elif command == "kill-session":
            self.sessions.pop(name, None)
        elif command == "send-keys" and self.broken:
            code = 1
        return subprocess.CompletedProcess(argv, code, out + "\n", "")


class Outbox:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, _conn: Any, kind: str, body: Any) -> int:
        self.items.append((kind, dict(body)))
        return len(self.items)


@dataclass
class Env:
    outbox: Outbox = field(default_factory=Outbox)
    lines: list[str] = field(default_factory=list)
    now: float = 1_800_000_000.0

    def log(self, text: str) -> None:
        self.lines.append(text)

    def at(self) -> str:
        return "2027-01-15T08:00:00.000Z"

    def wall(self) -> float:
        return self.now

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None


class Recorder:
    """Stands in for `TerminalRecorder`: records what it was given, writes one body on start."""

    fail = False

    def __init__(self, journal: Any, session_id: str, base: str, terminal: Any, *, fifo_dir: str) -> None:
        self.journal, self.session_id, self.base, self.fifo_dir = journal, session_id, base, fifo_dir
        self.stopped = False

    def start(self) -> None:
        if Recorder.fail:
            raise tmux.TmuxError("pipe-pane failed")
        with self.journal.transaction() as db:
            self.journal.insert(
                db, "session.terminal", {"offset_ms_start": 0, "frames": [[0, "o", "hi"]], "cols": 160, "rows": 48}
            )

    def stop(self) -> None:
        self.stopped = True


@dataclass
class Clock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now


def manager(tmp_path: Path, fake: FakeTmux, clock: Clock | None = None) -> tuple[adopt.LocalSessions, Env]:
    env = Env()
    terminal = host.terminal(tmp_path / "tmux", "tmux", fake)
    found = adopt.LocalSessions(
        env, terminal, tmp_path / "home", tmp_path / "fifo", clock=clock or Clock(), recorder=Recorder
    )
    return found, env


def item(state: str = "requested", owner: str = OWNER) -> desired.DesiredLocal:
    return desired.DesiredLocal(SESSION, TASK, ORG, WG, state, owner)


def states(env: Env) -> list[tuple[str, str | None]]:
    return [(body["state"], body["reason"]) for kind, body in env.outbox.items if kind == "session_transition"]


@dataclass
class Event:
    header: dict[str, Any]
    body: dict[str, Any]

    @property
    def author(self) -> str:
        return str(self.header["author"])

    @property
    def event_id(self) -> str:
        return str(self.header["id"])


def typed(data: object = "ls\r", *, author: str = OWNER, ts: str | None = None, event: str = "e1") -> Event:
    stamp = ts or datetime.fromtimestamp(1_800_000_000, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return Event({"id": event, "author": author, "session": SESSION, "ts": stamp}, {"data": data})


# --- host -----------------------------------------------------------------------------------------------------------


def test_the_socket_directory_is_private(tmp_path: Path) -> None:
    uid = os.getuid()
    socket = host.socket_path(uid, tmp_path)
    assert socket == tmp_path / f"dfx-agent-{uid}" / "tmux"
    host.ensure_dir(socket, uid)
    host.ensure_dir(socket, uid)  # exists already
    assert socket.parent.stat().st_mode & 0o777 == 0o700
    with pytest.raises(host.LocalError):
        host.ensure_dir(socket, uid + 1)
    socket.parent.chmod(0o755)
    with pytest.raises(host.LocalError):
        host.ensure_dir(socket, uid)
    link = host.socket_path(uid + 7, tmp_path)
    link.parent.symlink_to(tmp_path)
    with pytest.raises(host.LocalError):
        host.ensure_dir(link, uid)


def test_the_tmux_binary_prefers_homebrew_then_path() -> None:
    assert host.tmux_binary(lambda path: path == "/usr/local/bin/tmux", lambda _: None) == "/usr/local/bin/tmux"
    assert host.tmux_binary(lambda _: False, lambda _: "/x/tmux") == "/x/tmux"
    assert host.tmux_binary(lambda _: False, lambda _: None) is None


def test_options_and_pane_size(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK}})
    terminal = host.terminal(tmp_path / "s", "tmux", fake)
    assert host.options(terminal, NAME) == (TASK, "")
    assert host.options(terminal, "s-" + OTHER) is None
    assert host.pane_size(terminal, NAME) == (120, 40)
    for size in ("", "0 3", "a b", "1 2 3"):
        fake.size = size
        assert host.pane_size(terminal, NAME) is None
    assert host.pane_size(terminal, "s-" + OTHER) is None


# --- desired ----------------------------------------------------------------------------------------------------------


def test_the_section_is_parsed_strictly() -> None:
    row = {"session_id": SESSION, "task_id": TASK, "org_id": ORG, "wg_id": WG, "state": "working", "owner_id": OWNER}
    assert desired.desired_local({}) == []
    assert desired.desired_local({"local_sessions": [row]}) == [item("working")]
    with pytest.raises(wire.ResponseInvalid):
        desired.desired_local({"local_sessions": [{**row, "state": "dancing"}]})
    with pytest.raises(wire.ResponseInvalid):
        desired.desired_local({"local_sessions": "x"})


# --- adopting ---------------------------------------------------------------------------------------------------------


def test_a_session_is_adopted_recorded_and_ends_with_its_tmux_session(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, env = manager(tmp_path, fake)

    async def run() -> None:
        await found.reconcile([item()])
        await found.reconcile([item()])  # once only
        assert states(env) == [("working", None)]
        await found.pump()
        await found.pump()  # nothing new
        events = [body for kind, body in env.outbox.items if kind == "event"]
        assert [event["header"]["kind"] for event in events] == ["session.terminal"]
        assert (events[0]["body"]["cols"], events[0]["body"]["rows"]) == (120, 40)
        assert events[0]["header"]["session"] == SESSION
        recorder = found.adopted[SESSION].recorder
        fake.sessions.clear()  # Claude Code exited
        await found.reconcile([item("working")])
        assert recorder.stopped
        assert SESSION not in found.adopted
        assert states(env) == [("working", None), ("stopped", None)]

    asyncio.run(run())


def test_a_session_whose_tmux_session_never_appears_fails(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OTHER}})
    found, env = manager(tmp_path, fake, clock)

    async def run() -> None:
        await found.reconcile([item()])
        assert states(env) == []
        assert any("reason=options" in line for line in env.lines)
        clock.now = adopt.ADOPT_S
        await found.reconcile([item()])
        assert states(env) == [("failed", "agent_start_failed")]
        status = [body for kind, body in env.outbox.items if kind == "event"]
        assert status[0]["header"]["kind"] == "session.status"

    asyncio.run(run())


def test_stopping_ends_the_tmux_session_and_unlisted_sessions_are_released(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, env = manager(tmp_path, fake)

    async def run() -> None:
        await found.reconcile([item("working")])
        assert states(env) == []  # adopted again after a restart: no transition
        await found.reconcile([])
        assert SESSION not in found.adopted
        assert NAME in fake.sessions
        await found.reconcile([item("stopping")])
        assert NAME not in fake.sessions
        assert states(env) == [("stopped", None)]
        await found.reconcile([item("stopped")])
        assert states(env) == [("stopped", None)]

    asyncio.run(run())


def test_without_tmux_nothing_is_adopted_and_a_failed_recording_is_reported(tmp_path: Path) -> None:
    found = adopt.LocalSessions(Env(), None, tmp_path, tmp_path, recorder=Recorder)

    async def run() -> None:
        await found.reconcile([item("working")])
        assert found.adopted == {}
        await found.reconcile([item("stopping")])  # nothing to end without tmux
        assert await found.control(SESSION, "stop") is False

    asyncio.run(run())
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    other, env = manager(tmp_path, fake)
    Recorder.fail = True
    try:
        asyncio.run(other.reconcile([item()]))
    finally:
        Recorder.fail = False
    assert other.adopted[SESSION].recorder is None
    assert any("record_failed" in line for line in env.lines)
    asyncio.run(other.release(SESSION))
    asyncio.run(other.release(SESSION))


# --- typing and control -----------------------------------------------------------------------------------------------


def test_only_fresh_keys_of_the_owner_are_typed_once(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, env = manager(tmp_path, fake)

    async def run() -> None:
        await found.type_input(typed())
        assert not any(call[0] == "send-keys" for call in fake.calls)  # not adopted yet
        await found.reconcile([item()])
        await found.type_input(typed())
        await found.type_input(typed())  # the same event again
        await found.type_input(typed(author=OTHER, event="e2"))
        await found.type_input(typed(ts="2020-01-01T00:00:00.000Z", event="e3"))
        await found.type_input(typed(ts="garbage", event="e4"))
        await found.type_input(typed(data="", event="e5"))
        sent = [call for call in fake.calls if call[0] == "send-keys"]
        assert sent == [["send-keys", "-t", f"={NAME}:", "-l", "--", "ls\r"]]
        reasons = [line.rsplit("=", 1)[1] for line in env.lines if "input_dropped" in line]
        assert reasons == ["not_adopted", "repeated", "author", "stale", "stale", "body"]
        fake.broken = True
        await found.type_input(typed(event="e6"))
        assert any("input_failed" in line for line in env.lines)

    asyncio.run(run())


def test_handled_ids_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adopt, "HANDLED_KEEP", 2)
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, _ = manager(tmp_path, fake)

    async def run() -> None:
        await found.reconcile([item()])
        for event in ("a", "b", "c"):
            await found.type_input(typed(event=event))
        assert list(found.handled) == ["b", "c"]

    asyncio.run(run())


def test_control_interrupts_and_stops_an_adopted_session(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, env = manager(tmp_path, fake)

    async def run() -> None:
        assert await found.control(SESSION, "interrupt") is False
        await found.reconcile([item()])
        assert await found.control(SESSION, "interrupt") is True
        assert ["send-keys", "-t", f"={NAME}:", "--", "Escape"] in fake.calls
        fake.broken = True
        assert await found.control(SESSION, "interrupt") is True
        assert await found.control(SESSION, "stop") is True
        assert NAME not in fake.sessions
        assert states(env)[-1] == ("stopped", None)

    asyncio.run(run())


def test_the_journal_keeps_the_body_without_a_size() -> None:
    journal = adopt.Journal(lambda: None, now=lambda: 5.0)
    assert journal.clock.now() == 5.0
    journal.insert(None, "session.terminal", {"cols": 1, "rows": 2})
    assert journal.take() == [{"cols": 1, "rows": 2}]


# --- wiring -----------------------------------------------------------------------------------------------------------


class Context:
    def __init__(self, tmp_path: Path, found: Any) -> None:
        self.stopping = asyncio.Event()
        self.local_sessions = found
        self.config = type("Config", (), {"home": tmp_path, "tmp_dir": tmp_path / "tmp"})()


def test_the_step_the_consumer_and_the_task_reach_the_manager(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, _ = manager(tmp_path, fake)
    context = Context(tmp_path, found)
    row = {"session_id": SESSION, "task_id": TASK, "org_id": ORG, "wg_id": WG, "state": "requested", "owner_id": OWNER}

    async def run() -> None:
        await reconcile.local_step(type("Run", (), {"desired": None, "context": context})())
        await reconcile.local_step(type("Run", (), {"desired": {"local_sessions": [row]}, "context": context})())
        assert SESSION in found.adopted
        await consumers.typed(context, None, typed())  # type: ignore[arg-type]
        assert any(call[0] == "send-keys" for call in fake.calls)
        context.stopping.set()
        await tasks.run_local(context)
        assert found.adopted == {}

    asyncio.run(run())
    assert adopt.manager_for(context) is found
    assert adopt.existing(context) is found
    assert adopt.existing(object()) is None


def test_the_task_pumps_until_the_daemon_stops(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, env = manager(tmp_path, fake)
    context = Context(tmp_path, found)

    async def run() -> None:
        await found.reconcile([item()])
        asyncio.get_running_loop().call_later(0.25, context.stopping.set)
        await tasks.run_local(context)

    asyncio.run(run())
    assert [kind for kind, _ in env.outbox.items].count("event") == 1


def test_a_context_without_enrollment_has_no_manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(adopt, "service_for", lambda _context: None)
    context = type("Ctx", (), {})()
    assert adopt.manager_for(context) is None

    async def run() -> None:
        await reconcile.local_step(type("Run", (), {"desired": {}, "context": context})())
        await consumers.typed(context, None, typed())  # type: ignore[arg-type]
        await tasks.run_local(context)

    asyncio.run(run())


def test_build_uses_the_private_server_or_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = Env()
    monkeypatch.setattr(adopt, "service_for", lambda _context: type("S", (), {"env": env})())
    monkeypatch.setattr(host, "SOCKET_ROOT", tmp_path)
    monkeypatch.setattr(host, "socket_path", lambda uid: tmp_path / f"dfx-agent-{uid}" / "tmux")
    monkeypatch.setattr(host, "tmux_binary", lambda: "/bin/tmux")
    context = Context(tmp_path, None)
    built = adopt.build(context)
    assert built is not None
    assert built.terminal is not None
    assert built.env is env
    monkeypatch.setattr(host, "tmux_binary", lambda: None)
    assert adopt.build(context).terminal is None  # type: ignore[union-attr]
    monkeypatch.setattr(host, "tmux_binary", lambda: "/bin/tmux")

    def unsafe(_socket: Path, _uid: int) -> None:
        raise host.LocalError("socket_dir_unsafe")

    monkeypatch.setattr(host, "ensure_dir", unsafe)
    assert adopt.build(context).terminal is None  # type: ignore[union-attr]
    fresh = Context(tmp_path, None)
    assert adopt.manager_for(fresh) is fresh.local_sessions
    assert timedelta(seconds=adopt.FRESH_S) == timedelta(minutes=1)


class Deliverer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def control(self, session_id: str, action: str) -> bool:
        self.calls.append((session_id, action))
        return True


def test_a_control_hint_reaches_an_adopted_local_session_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})
    found, _ = manager(tmp_path, fake)
    context = Context(tmp_path, found)
    deliverer = Deliverer()
    monkeypatch.setattr(hints, "deliverer_for", lambda _context: deliverer)

    async def run() -> None:
        await found.reconcile([item()])
        # the local session takes the hint itself: Escape in its pane, the VM deliverer is not asked
        await hints.control(context, {"type": "session.control", "session_id": SESSION, "action": "interrupt"})
        assert ["send-keys", "-t", f"={NAME}:", "--", "Escape"] in fake.calls
        assert deliverer.calls == []
        # a session the manager does not hold goes to the deliverer as before
        other = "0190f000-0000-7000-8000-0000000000a2"
        await hints.control(context, {"type": "session.control", "session_id": other, "action": "stop"})
        assert deliverer.calls == [(other, "stop")]
        # without a manager in the daemon context the deliverer gets every hint
        bare = type("Ctx", (), {})()
        await hints.control(bare, {"type": "session.control", "session_id": SESSION, "action": "interrupt"})
        assert deliverer.calls[-1] == (SESSION, "interrupt")

    asyncio.run(run())
