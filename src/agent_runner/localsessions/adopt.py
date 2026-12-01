"""Adopting, recording and typing into the local sessions of this Mac (ADR-308 section 7; 05-runner.md section 18).

`LocalSessions` (one per daemon context, `manager_for`) works on the private tmux server of the Mac's owner
(`host.py`); it never creates a tmux session - only the owner's own `agent-platform local start` does (B2: a hostile hub
cannot start anything on the Mac).

- `reconcile(desired)` (reconcile step 55, with the `local_sessions` of the device state):
  * a desired session whose tmux session `s-<id>` exists with `@dfx_task` = its task and `@dfx_user` = its owner is
    **adopted**: its recording starts, and a `requested` one reports `working`;
  * a `requested` one whose tmux session does not appear (or names another task or user) within `ADOPT_S` of its first
    sight fails with `agent_start_failed` and the `session.status` of the failure;
  * `stopping` ends the tmux session and reports `stopped`; an adopted or working one whose tmux session is gone
    (Claude Code exited, the owner ended it, the Mac restarted) reports `stopped`;
  * an adopted session the hub no longer lists is released: its recording stops, its tmux session stays (it belongs to
    the owner).
- Recording: the guest's `TerminalRecorder` (`tmux pipe-pane` into a FIFO below the runner's `tmp/`, the cast file
  below `home/local/<id>/`) writes into `Journal`, which keeps the bodies with the pane's current size; `pump()` (the
  daemon task `local-sessions`) turns them into `session.terminal` events (`sessions.events.session_event`,
  `sync.seal.split_terminal`).
- `type_input(event)` (inbox consumer of `session.input`): types the keys of a verified event with `send-keys -l` when
  it names an adopted session, its author is the session's owner (the `@dfx_user` checked at the adoption), its signed
  time is at most `FRESH_S` from the device clock and its event ID was not typed before; otherwise a fact line.
- `control(session_id, action)` (hint `session.control`): `interrupt` presses Escape, `stop` ends the tmux session.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import queue
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_guest import tmux
from agent_guest.recorder import TerminalRecorder
from agent_runner.localsessions import host
from agent_runner.localsessions.desired import DesiredLocal
from agent_runner.sessions.events import session_event
from agent_runner.sessions.records import LocalSession, transition_body
from agent_runner.sessions.service import service_for
from agent_runner.sync.seal import split_terminal

ATTRIBUTE = "local_sessions"
ADOPT_S = 60.0
FRESH_S = 60.0
HANDLED_KEEP = 4096
TERMINAL = "session.terminal"
FAILED_REASON = "agent_start_failed"
ENDING = frozenset({"stopping", "stopped", "failed"})


class Journal:
    """What `TerminalRecorder` writes into: its bodies with the pane's size, kept for `pump` (thread-safe)."""

    @dataclass(frozen=True)
    class Clock:
        now: Callable[[], float]

    def __init__(self, size: Callable[[], tuple[int, int] | None], now: Callable[[], float] = time.time) -> None:
        self.clock = Journal.Clock(now)
        self.size = size
        self.bodies: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        yield None

    def insert(self, _db: object, kind: str, body: dict[str, Any], _session_id: str | None = None) -> int:
        assert kind == TERMINAL
        found = self.size()
        if found is not None:
            body = {**body, "cols": found[0], "rows": found[1]}
        self.bodies.put(body)
        return 0

    def take(self) -> list[dict[str, Any]]:
        taken = []
        while True:
            try:
                taken.append(self.bodies.get_nowait())
            except queue.Empty:
                return taken


@dataclass
class Adopted:
    desired: DesiredLocal
    journal: Journal
    recorder: Any
    created_at: datetime


def _session(desired: DesiredLocal, state: str, created_at: datetime) -> LocalSession:
    return LocalSession(
        id=desired.session_id,
        task_id=desired.task_id,
        org_id=desired.org_id,
        wg_id=desired.wg_id,
        vm_id=None,
        parent_id=None,
        depth=0,
        state=state,
        claude_session_id=None,
        model_access=None,
        model_id=None,
        owner_id=desired.owner_id,
        created_at=created_at,
        ready_at=None,
        ended_at=None,
    )


def _signed_time(text: object) -> float | None:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


class LocalSessions:
    def __init__(
        self,
        env: Any,
        terminal: tmux.Tmux | None,
        home: Path,
        fifo_dir: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        recorder: Callable[..., Any] = TerminalRecorder,
    ) -> None:
        self.env = env
        self.terminal = terminal
        self.home = home
        self.fifo_dir = fifo_dir
        self.clock = clock
        self.recorder = recorder
        self.adopted: dict[str, Adopted] = {}
        self.first_seen: dict[str, float] = {}
        self.reported: dict[str, str] = {}
        self.handled: dict[str, None] = {}

    def line(self, text: str) -> None:
        self.env.log(f"runner.local-sessions {text}")

    # -- reconcile -----------------------------------------------------------------------------------------------

    async def reconcile(self, desired: list[DesiredLocal]) -> None:
        wanted = {item.session_id: item for item in desired}
        for item in desired:
            await self._one(item)
        for session_id in [key for key in self.adopted if key not in wanted]:
            await self.release(session_id)

    async def _one(self, item: DesiredLocal) -> None:
        name = tmux.session_name(item.session_id)
        if item.state in ENDING:
            if item.state == "stopping":
                await self._stop(item)
            return
        found = None if self.terminal is None else await asyncio.to_thread(host.options, self.terminal, name)
        if found != (item.task_id, item.owner_id):
            if found is not None:
                self.line(f"not_adopted session_id={item.session_id} reason=options")
            await self._missing(item)
            return
        if item.session_id not in self.adopted:
            await self._adopt(item, name)
        if item.state == "requested":
            await self._report(item, "working")

    async def _missing(self, item: DesiredLocal) -> None:
        if item.session_id in self.adopted or item.state != "requested":
            await self.release(item.session_id)
            await self._report(item, "stopped")
            return
        first = self.first_seen.setdefault(item.session_id, self.clock())
        if self.clock() - first >= ADOPT_S:
            await self._report(item, "failed", FAILED_REASON)

    async def _adopt(self, item: DesiredLocal, name: str) -> None:
        terminal = self.terminal
        assert terminal is not None
        base = self.home / item.session_id
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fifo_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        journal = Journal(lambda: host.pane_size(terminal, name))
        recorder = self.recorder(journal, item.session_id, str(base), terminal, fifo_dir=str(self.fifo_dir))
        try:
            await asyncio.to_thread(recorder.start)
        except (OSError, tmux.TmuxError):
            self.line(f"record_failed session_id={item.session_id}")
            recorder = None
        self.adopted[item.session_id] = Adopted(item, journal, recorder, datetime.now(UTC))
        self.line(f"adopted session_id={item.session_id}")

    async def release(self, session_id: str) -> None:
        """Stop recording a session (its tmux session stays) and send its last output."""
        adopted = self.adopted.pop(session_id, None)
        if adopted is None:
            return
        if adopted.recorder is not None:
            await asyncio.to_thread(adopted.recorder.stop)
        await self._pump_one(adopted)

    async def _stop(self, item: DesiredLocal) -> None:
        if self.terminal is not None:
            await asyncio.to_thread(self.terminal.kill_session, tmux.session_name(item.session_id))
        await self.release(item.session_id)
        await self._report(item, "stopped")

    async def _report(self, item: DesiredLocal, state: str, reason: str | None = None) -> None:
        """One `session_transition` per state (the hub's state lags behind the runner's reports)."""
        if self.reported.get(item.session_id) == state:
            return
        self.reported[item.session_id] = state
        adopted = self.adopted.get(item.session_id)
        session = _session(item, state, adopted.created_at if adopted else datetime.now(UTC))
        at = self.env.at()
        async with self.env.transaction() as conn:
            await self.env.outbox.enqueue(conn, "session_transition", transition_body(session, state, reason, at, None))
            if state == "failed":
                status = {"state": "failed", "reason": reason}
                await session_event(conn, self.env.outbox, session, kind="session.status", body=status, ts=at)
        self.line(f"state session_id={item.session_id} state={state}")

    # -- recording -----------------------------------------------------------------------------------------------

    async def pump(self) -> None:
        """Every terminal body recorded since the last call becomes a `session.terminal` event."""
        for adopted in list(self.adopted.values()):
            await self._pump_one(adopted)

    async def _pump_one(self, adopted: Adopted) -> None:
        bodies = adopted.journal.take()
        if not bodies:
            return
        session = _session(adopted.desired, "working", adopted.created_at)
        at = self.env.at()
        async with self.env.transaction() as conn:
            for body in bodies:
                for piece in split_terminal(body):
                    await session_event(conn, self.env.outbox, session, kind=TERMINAL, body=piece, ts=at)

    # -- input and control ---------------------------------------------------------------------------------------

    async def type_input(self, event: Any) -> None:
        session_id = str(event.header.get("session", ""))
        adopted = self.adopted.get(session_id)
        data = event.body.get("data")
        signed = _signed_time(event.header.get("ts"))
        if adopted is None or self.terminal is None:
            reason = "not_adopted"
        elif event.author != adopted.desired.owner_id:
            reason = "author"
        elif signed is None or abs(self.env.wall() - signed) > FRESH_S:
            reason = "stale"
        elif event.event_id in self.handled:
            reason = "repeated"
        elif not isinstance(data, str) or not data:
            reason = "body"
        else:
            reason = None
        if reason is not None:
            self.line(f"input_dropped session_id={session_id or '-'} reason={reason}")
            return
        self.handled[event.event_id] = None
        while len(self.handled) > HANDLED_KEEP:
            self.handled.pop(next(iter(self.handled)))
        terminal = self.terminal
        assert terminal is not None
        assert isinstance(data, str)
        try:
            await asyncio.to_thread(terminal.send_keys, tmux.session_name(session_id), data, literal=True)
        except tmux.TmuxError:
            self.line(f"input_failed session_id={session_id}")

    async def control(self, session_id: str, action: str) -> bool:
        """Carry out `action` for an adopted session; False when it is no local session of this Mac."""
        adopted = self.adopted.get(session_id)
        if adopted is None or self.terminal is None:
            return False
        name = tmux.session_name(session_id)
        if action == "interrupt":
            with contextlib.suppress(tmux.TmuxError):
                await asyncio.to_thread(self.terminal.send_keys, name, "Escape")
        else:
            await self._stop(adopted.desired)
        return True


def build(context: Any) -> LocalSessions | None:
    """The manager of a daemon context (None while the device is not enrolled); without a usable tmux server it adopts
    nothing."""
    service = service_for(context)
    if service is None:
        return None
    uid = os.getuid()
    socket = host.socket_path(uid)
    binary = host.tmux_binary()
    terminal = None
    try:
        host.ensure_dir(socket, uid)
    except (OSError, host.LocalError):
        binary = None
    if binary is not None:
        terminal = host.terminal(socket, binary)
    config = context.config
    return LocalSessions(service.env, terminal, Path(config.home) / "local", Path(config.tmp_dir) / "local")


def existing(context: Any) -> LocalSessions | None:
    """The manager the daemon already built for `context` (the reconcile step and the daemon task build it), else
    None: a hint never builds one."""
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, LocalSessions) else None


def manager_for(context: Any) -> LocalSessions | None:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, LocalSessions):
        return found
    manager = build(context)
    if manager is not None:
        setattr(context, ATTRIBUTE, manager)
    return manager
