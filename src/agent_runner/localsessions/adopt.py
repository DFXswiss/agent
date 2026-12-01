"""Adopting, following and writing into the local sessions of this Mac (ADR-308 section 7; 05-runner.md section 18).

`LocalSessions` (one per daemon context, `manager_for`) works on the private tmux server of the Mac's owner
(`host.py`); it never creates a tmux session - only the owner's own `agent-platform local start` does (B2: a hostile hub
cannot start anything on the Mac).

- `reconcile(desired)` (reconcile step 55, with the `local_sessions` of the device state):
  * a desired session whose tmux session `s-<id>` exists with `@dfx_task` = its task and `@dfx_user` = its owner is
    **adopted**: its text log is followed, and a `requested` one reports `working`;
  * a `requested` one whose tmux session does not appear (or names another task or user) within `ADOPT_S` of its first
    sight fails with `agent_start_failed` and the `session.status` of the failure, whose `details` say that a local
    session was not taken over and why (`local: not_adopted`, `cause`: `options_mismatch` - the tmux session names
    another task or user -, `session_missing` or `tmux_unavailable`); the task shows that text, and a tmux session that
    exists shows it in its status line (`host.show_state`), so its terminal never runs a Claude Code the platform
    reports as failed without saying so. An adopted one shows "connected" there;
  * `stopping` ends the tmux session and reports `stopped`; an adopted or working one whose tmux session is gone
    (Claude Code exited, the owner ended it, the Mac restarted) reports `stopped` - both send the text log to its end
    (`LocalTranscript.finish`: an open tool call ends as `interrupted`);
  * an adopted session the hub no longer lists is released: what is complete of its text log is sent, its tmux session
    stays (it belongs to the owner) and nothing open is closed.
- Text log, never a terminal recording (KONZEPT E-46): `LocalTranscript` (`transcript.py`) reads Claude Code's
  transcript of the session; `pump()` (the daemon task `local-sessions`) turns its records into `session.output` and
  `session.tool` events (`sessions.events.session_event`, clipped like the guest's by `sessions.clip`). One lock per
  session (`Adopted.lock`) serialises the pump and the release of the reconcile step, which run in different tasks:
  the reader and the parser are not thread-safe, and nothing is sent after a release. When the daemon stops
  (`suspend`) only what is complete is sent: Claude Code runs on, and a tool call open now gets its real result after
  the restart.
- `type_input(event)` (inbox consumer of `session.input`): writes the text of a verified event into the session
  (`host.type_text`: one bracketed paste, then Enter) when it names an adopted session, its author is the session's
  owner (the `@dfx_user` checked at the adoption), its signed time is at most `FRESH_S` from the device clock, its
  event ID was not handled before and its text has no control characters but line break and tab (`host.typable`:
  text only, never keys); otherwise a fact line.
- `control(session_id, action)` (hint `session.control`): `interrupt` presses Escape, `stop` ends the tmux session.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import pwd
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_guest import tmux
from agent_guest.transcript import Record
from agent_runner.localsessions import host
from agent_runner.localsessions.desired import DesiredLocal
from agent_runner.localsessions.transcript import LocalTranscript
from agent_runner.sessions.clip import clip
from agent_runner.sessions.events import session_event
from agent_runner.sessions.records import LocalSession, transition_body
from agent_runner.sessions.service import service_for

ATTRIBUTE = "local_sessions"
ADOPT_S = 60.0
FRESH_S = 60.0
HANDLED_KEEP = 4096
FAILED_REASON = "agent_start_failed"
ENDING = frozenset({"stopping", "stopped", "failed"})


@dataclass
class Adopted:
    desired: DesiredLocal
    transcript: LocalTranscript | None
    created_at: datetime
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """Held around every read of the text log and its events (`_pump_one`): the pump and a release never overlap."""
    released: bool = False
    """Set under the lock by the release: a pump that waited for the lock sends nothing after it."""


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


def _home(uid: int) -> str:
    """The home directory of the account the runner runs as (the Mac's owner, ADR-074)."""
    try:
        return pwd.getpwuid(uid).pw_dir
    except KeyError:
        return str(Path.home())


class LocalSessions:
    def __init__(
        self,
        env: Any,
        terminal: tmux.Tmux | None,
        home: Path,
        *,
        uid: int | None = None,
        user_home: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.env = env
        self.terminal = terminal
        self.home = home
        self.uid = os.getuid() if uid is None else uid
        self.user_home = _home(self.uid) if user_home is None else user_home
        self.clock = clock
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
            cause = "tmux_unavailable" if self.terminal is None else "session_missing"
            await self._missing(item, cause if found is None else "options_mismatch")
            return
        if item.session_id not in self.adopted:
            await self._adopt(item, name)
        if item.state == "requested":
            await self._report(item, "working")

    async def _missing(self, item: DesiredLocal, cause: str) -> None:
        if item.session_id in self.adopted or item.state != "requested":
            await self.release(item.session_id, ended=True)
            await self._report(item, "stopped")
            return
        first = self.first_seen.setdefault(item.session_id, self.clock())
        if self.clock() - first >= ADOPT_S:
            if self.reported.get(item.session_id) != "failed":
                self.line(f"not_adopted session_id={item.session_id} cause={cause} state=failed")
                if cause == "options_mismatch":  # the tmux session is there: its terminal says it, not only the task
                    await self._show(item.session_id, host.STATE_NOT_ADOPTED.format(cause=cause))
            await self._report(item, "failed", FAILED_REASON, {"local": "not_adopted", "cause": cause})

    async def _show(self, session_id: str, text: str) -> None:
        if self.terminal is not None:
            await asyncio.to_thread(host.show_state, self.terminal, tmux.session_name(session_id), text)

    async def _adopt(self, item: DesiredLocal, name: str) -> None:
        terminal = self.terminal
        assert terminal is not None
        base = self.home / item.session_id
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        cwd = await asyncio.to_thread(host.session_path, terminal, name)
        transcript = None
        if cwd is None:
            self.line(f"log_unavailable session_id={item.session_id}")
        else:
            config = await asyncio.to_thread(host.config_dir, terminal, name, self.user_home)
            transcript = LocalTranscript(item.session_id, config, cwd, base, self.uid)
        self.adopted[item.session_id] = Adopted(item, transcript, datetime.now(UTC))
        self.line(f"adopted session_id={item.session_id}")
        await self._show(item.session_id, host.STATE_ADOPTED)

    async def release(self, session_id: str, *, ended: bool = False) -> None:
        """Stop following a session (its tmux session stays). `ended` (its tmux session is gone or it is stopped): its
        text log to the end, open tool calls as `interrupted`; else only what is complete - Claude Code may run on."""
        adopted = self.adopted.pop(session_id, None)
        if adopted is None:
            return
        await self._pump_one(adopted, final=ended, last=True)

    async def suspend(self) -> None:
        """The daemon stops: what is complete of every text log is sent, nothing open is closed - the sessions run on
        and are adopted again after the restart, where an open tool call gets its real result."""
        for session_id in list(self.adopted):
            await self.release(session_id)

    async def _stop(self, item: DesiredLocal) -> None:
        if self.terminal is not None:
            await asyncio.to_thread(self.terminal.kill_session, tmux.session_name(item.session_id))
        await self.release(item.session_id, ended=True)
        await self._report(item, "stopped")

    async def _report(
        self, item: DesiredLocal, state: str, reason: str | None = None, details: dict[str, str] | None = None
    ) -> None:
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
                status: dict[str, Any] = {"state": "failed", "reason": reason}
                if details:
                    status["details"] = dict(details)
                await session_event(conn, self.env.outbox, session, kind="session.status", body=status, ts=at)
        self.line(f"state session_id={item.session_id} state={state}")

    # -- text log ------------------------------------------------------------------------------------------------

    async def pump(self) -> None:
        """Every record of the text logs completed since the last call becomes an event."""
        for adopted in list(self.adopted.values()):
            await self._pump_one(adopted)

    async def _pump_one(self, adopted: Adopted, final: bool = False, *, last: bool = False) -> None:
        """One bounded read of the text log (`final`: to its end) and its events, under the session's lock; `last`
        marks the release, after which nothing is sent any more."""
        async with adopted.lock:
            if adopted.released:
                return
            adopted.released = last
            transcript = adopted.transcript
            if transcript is None:
                return
            try:
                records: list[Record] = await asyncio.to_thread(transcript.finish if final else transcript.step)
            except OSError:
                self.line(f"log_failed session_id={adopted.desired.session_id}")
                return
            if not records:
                return
            session = _session(adopted.desired, "working", adopted.created_at)
            at = self.env.at()
            async with self.env.transaction() as conn:
                for record in records:
                    body = dict(clip(record.kind, record.body))
                    await session_event(conn, self.env.outbox, session, kind=record.kind, body=body, ts=at)
            transcript.confirm(records)

    # -- input and control ---------------------------------------------------------------------------------------

    async def type_input(self, event: Any) -> None:
        session_id = str(event.header.get("session", ""))
        adopted = self.adopted.get(session_id)
        text = event.body.get("text")
        signed = _signed_time(event.header.get("ts"))
        if adopted is None or self.terminal is None:
            reason = "not_adopted"
        elif event.author != adopted.desired.owner_id:
            reason = "author"
        elif signed is None or abs(self.env.wall() - signed) > FRESH_S:
            reason = "stale"
        elif event.event_id in self.handled:
            reason = "repeated"
        elif not isinstance(text, str) or not host.typable(text):
            reason = "body"  # empty, or a control character that would act as a key (E-46: text only)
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
        assert isinstance(text, str)
        try:
            await asyncio.to_thread(host.type_text, terminal, tmux.session_name(session_id), text)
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
    return LocalSessions(service.env, terminal, Path(context.config.home) / "local", uid=uid)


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
