"""The bridge of local sessions: `agent-platform local bridge` (ADR-308 second revision, decision 6).

One process per account, as the person, with the agent tool's own sign-in - the person's paired agent (ADR-082). No
device, no runner, nothing as root. `local start` and `local open` start it detached when it does not run (the lock
`<state dir>/bridge.lock`); it ends by itself `IDLE_EXIT_S` after the last session `s-*` of the private tmux server is
gone, so nothing of the platform runs while no local session runs. Its state lives next to the tmux socket
(`/tmp/dfx-agent-<uid>/<session>/`, 0700) and goes with a restart of the computer.

Every `TICK_S` the bridge

- **adopts** every tmux session `s-<id>` whose `@dfx_user` is the signed-in person: the hub's session must be a live
  local session of the task `@dfx_task`; it reports `working` (`POST /v1/sessions/{session}/local`) and the session's
  status line says `connected`; the answer may carry a control kept while the session was `requested`. One that does
  not take - another task at the hub, a session that is no local session, has ended or whose report the hub refuses -
  is not followed and not asked again while its tmux session lives: the task says so (`session.status` `failed`
  `agent_start_failed` with `details {local: "not_adopted", cause}`, where the hub still takes it) and so does the
  status line, never silently;
- follows Claude Code's transcript (`localtranscript.LocalTranscript`: one bounded read per tick) and writes its records
  as `session.output` and `session.tool` events, signed by the person's agent and clipped like the runner's
  (`agent_runner.sessions.clip`); the keys of the stored records are kept, so a restarted bridge sends nothing twice;
  a record the hub cannot take now stays pending, one it refuses for good (`_never_taken`) is dropped with a line;
- reads the session's `session.input` events and writes a text message into the session (one bracketed paste, then
  Enter) when it verifies (E1-E5), its author is the person or one of the person's agents (an agent is never more and
  never less than its user), its signed time is at most `FRESH_S` from the clock, it was not handled before (the last
  position is kept) and it has no control characters but line break and tab (`localhost.typable`); everything else is a
  line in the bridge's log;
- sends the heartbeat every `HEARTBEAT_S`; its answer carries a pending control: `interrupt` presses Escape, `stop`
  ends the tmux session (also for a session the hub ended because its task was closed: the hub answers its heartbeats
  with `stop` until the bridge reports the end, and a session closed before the bridge took it is asked until its
  tmux session is gone and ended the same way: its tmux session first, the report of its final state only once it is
  gone; a kill that fails is tried again every `HEARTBEAT_S`);
- ends a session whose tmux session is gone: the rest of its text log (`finish`: an open tool call as `interrupted`),
  then `stopped`. A session the hub ended otherwise (it refuses the heartbeat; the computer was away for
  `local_unreachable`) is no longer followed and nothing open is closed; its status line says so and that a new
  session is started with `local start` (`localhost.STATE_ENDED`).

One loop, one thread: the poll and the end of a session never run at once (review of #353).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from agent_guest import tmux
from agent_guest.transcript import Record
from agent_platform import localhost
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, pull, seal
from agent_platform.hub import segment
from agent_platform.localtranscript import LocalTranscript
from agent_platform.orgs import find_org
from agent_platform.sessions import session_row
from agent_runner.crypto.log.state import WG
from agent_runner.sessions.clip import clip

TICK_S = 1.0
HEARTBEAT_S = 30.0
INPUT_S = 2.0
IDLE_EXIT_S = 60.0
FRESH_S = 60.0
LOCK_FILE = "bridge.lock"
INPUT_FILE = "input-seq"
INPUT_KIND = "session.input"
LIVE = frozenset({"requested", "working"})
NOT_ADOPTED = "agent_start_failed"
FOR_GOOD = frozenset({400, 403, 404, 410, 413, 422})
"""Answers to a record of the text log that never change for the same record (invalid, not allowed, gone, too large);
every other refusal - a sign-in (401: clock skew after sleep, an expired session), a conflict, a rate limit, a 5xx -
keeps the record pending."""


@dataclass
class Followed:
    """An adopted local session."""

    session_id: str
    task_id: str
    wg_id: str
    org_id: str
    transcript: LocalTranscript | None
    input_after: int = 0
    beat_at: float = 0.0
    input_at: float = 0.0
    pending: list[Record] = field(default_factory=list)
    """Records read but not stored yet (the hub refused or was away): sent first at the next tick."""

    def place(self) -> tuple[str, str, str, str]:
        return self.org_id, self.wg_id, self.task_id, self.session_id


@dataclass
class Bridge:
    """The bridge of one account (module docstring); tests replace the terminal, the clocks and the log."""

    account: Account
    terminal: localhost.Terminal
    socket: Path
    uid: int
    home: str
    log: TextIO
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    followed: dict[str, Followed] = field(default_factory=dict)
    refused: set[str] = field(default_factory=set)
    """Sessions that did not take: not asked again while their tmux session lives."""
    stop_failed: dict[str, float] = field(default_factory=dict)
    """Ended sessions whose kill failed, with the time of the attempt: asked again every `HEARTBEAT_S`."""
    idle_since: float | None = None

    def line(self, text: str) -> None:
        self.log.write(f"{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')} local-bridge {text}\n")
        self.log.flush()

    # -- one tick ----------------------------------------------------------------------------------------------

    def tick(self) -> bool:
        """One round (module docstring); False once the bridge should end (no session for `IDLE_EXIT_S`)."""
        live = {session: (task, user) for session, task, user in localhost.sessions(self.terminal)}
        for session_id in [key for key in self.followed if key not in live]:
            self._ended(self.followed.pop(session_id))
        self.refused &= set(live)
        self.stop_failed = {key: at for key, at in self.stop_failed.items() if key in live}
        now = self.clock()
        mine = {session: task for session, (task, user) in live.items() if user == self.account.user_id}
        for session_id, task in mine.items():
            if session_id in self.followed or session_id in self.refused:
                continue
            if now - self.stop_failed.get(session_id, now - HEARTBEAT_S) < HEARTBEAT_S:
                continue  # its kill failed a moment ago: asked again with the heartbeat's pace
            self._adopt(session_id, task)
        for followed in list(self.followed.values()):
            self._follow(followed)
        now = self.clock()
        if mine:
            self.idle_since = None
            return True
        self.idle_since = now if self.idle_since is None else self.idle_since
        return now - self.idle_since < IDLE_EXIT_S

    # -- adopting ----------------------------------------------------------------------------------------------

    def _adopt(self, session_id: str, task: str) -> None:
        name = tmux.session_name(session_id)
        try:
            row = session_row(self.account, session_id)["session"]
        except PlatformError as error:
            if error.code == "hub_refused":  # unknown at the hub, or not the person's
                self._not_adopted(session_id, name, "session_unknown", report=False)
            return  # unreachable: asked again at the next tick
        if not row.get("local_session") or str(row.get("task_id")) != task:
            self._not_adopted(session_id, name, "options_mismatch", report=bool(row.get("local_session")))
            return
        if row.get("state") not in LIVE:
            self._ended_before_adoption(session_id, name)
            return
        wg = str(row["wg_id"])
        org = find_org(self.account, wg)
        cwd = localhost.session_path(self.terminal, name)
        transcript = None
        if cwd is None:
            self.line(f"log_unavailable session_id={session_id}")
        else:
            config = localhost.config_dir(self.terminal, name, self.home)
            base = localhost.state_dir(self.socket) / session_id
            with contextlib.suppress(FileExistsError):
                os.mkdir(base, 0o700)
            transcript = LocalTranscript(session_id, config, cwd, base, self.uid, clock=self.clock)
        followed = Followed(session_id, task, wg, org, transcript, input_after=self._input_after(session_id))
        answer = self._report(followed, "working")
        if answer is None:  # the hub refused it: not asked again while its tmux session lives
            self._not_adopted(session_id, name, "hub_refused", report=False)
            return
        self.followed[session_id] = followed
        localhost.show_state(self.terminal, name, localhost.STATE_ADOPTED)
        self.line(f"adopted session_id={session_id}")
        # a stop or interrupt sent while the session was still `requested` comes with this first answer
        self._control(followed, answer.get("control"))

    def _ended_before_adoption(self, session_id: str, name: str) -> None:
        """A session the hub ended before the bridge took it: with a kept stop (its task was closed) Claude Code ends
        on this computer too - the tmux session first, the report of the end only once it is gone (follow-up to
        #399); without one it is not adopted; an unreachable hub is asked again at the next tick."""
        stop = self._stop_kept(session_id)
        if stop is None:
            return
        if not stop:
            self._not_adopted(session_id, name, "session_ended", report=False)
            return
        if not self.terminal.kill_session(name) and self.terminal.has_session(name):
            # still running: the hub keeps its stop, so the bridge asks and kills again after `HEARTBEAT_S`
            if session_id not in self.stop_failed:
                self.line(f"stop_failed session_id={session_id}")
            self.stop_failed[session_id] = self.clock()
            return
        self.stop_failed.pop(session_id, None)
        with contextlib.suppress(PlatformError):  # the end: the hub's kept stop is done
            self.account.call("POST", f"/v1/sessions/{segment(session_id)}/local", {"state": stop})
        self.line(f"stopped_before_adoption session_id={session_id}")

    def _stop_kept(self, session_id: str) -> str | None:
        """An ended session for which the hub keeps a `stop` (its task was closed): its final state when the hub
        answers the report with the stop, '' when it refuses the report (ended without one), None when it cannot be
        asked now. The caller reports the end only after the tmux session is gone (follow-up to #399)."""
        path = f"/v1/sessions/{segment(session_id)}/local"
        try:
            answer = self.account.call("POST", path, {"state": "working"})
        except PlatformError as error:
            return "" if error.code == "hub_refused" else None
        if not (isinstance(answer, dict) and answer.get("control") == "stop"):
            return ""
        state = answer.get("state")
        return state if state in ("stopped", "failed") else "stopped"

    def _not_adopted(self, session_id: str, name: str, cause: str, *, report: bool) -> None:
        """A session that did not take: its status line, its task (where the hub still takes it) and the log."""
        self.refused.add(session_id)
        localhost.show_state(self.terminal, name, localhost.STATE_NOT_ADOPTED.format(cause=cause))
        self.line(f"not_adopted session_id={session_id} cause={cause}")
        if not report:
            return
        with contextlib.suppress(PlatformError):
            row = session_row(self.account, session_id)["session"]
            wg, task = str(row["wg_id"]), str(row["task_id"])
            org = find_org(self.account, wg)
            status = {"state": "failed", "reason": NOT_ADOPTED, "details": {"local": "not_adopted", "cause": cause}}
            self._post((org, wg, task, session_id), "session.status", status)
            self.account.call(
                "POST", f"/v1/sessions/{segment(session_id)}/local", {"state": "failed", "reason": NOT_ADOPTED}
            )

    # -- following ---------------------------------------------------------------------------------------------

    def _follow(self, followed: Followed) -> None:
        if followed.transcript is not None:
            self._send(followed, followed.transcript.step)
        now = self.clock()
        if now - followed.input_at >= INPUT_S:
            followed.input_at = now
            self._inputs(followed)
        if now - followed.beat_at >= HEARTBEAT_S:
            answer = self._report(followed, "working")
            if answer is None:
                self.followed.pop(followed.session_id, None)
                self.refused.add(followed.session_id)
                # Claude Code still runs, unlogged: the status line says so and what to do (review of #399)
                localhost.show_state(self.terminal, tmux.session_name(followed.session_id), localhost.STATE_ENDED)
                return
            self._control(followed, answer.get("control"))

    def _send(self, followed: Followed, read: Callable[[], list[Record]]) -> None:
        transcript = followed.transcript
        assert transcript is not None
        try:
            records = [*followed.pending, *read()]
        except OSError:
            self.line(f"log_failed session_id={followed.session_id}")
            return
        done: list[Record] = []
        try:
            for record in records:
                body = dict(clip(record.kind, record.body))
                try:
                    self._post(followed.place(), record.kind, body)
                except PlatformError as error:
                    if not _never_taken(error):
                        raise
                    # the hub will never take this record: dropped, so it does not hold back the ones after it
                    hub_error = error.fields.get("hub_error")
                    self.line(f"send_refused session_id={followed.session_id} kind={record.kind} hub_error={hub_error}")
                done.append(record)
        except PlatformError as error:
            self.line(f"send_failed session_id={followed.session_id} code={error.code}")
        finally:
            followed.pending = records[len(done) :]
            transcript.confirm(done)

    def _post(self, place: tuple[str, str, str, str], kind: str, body: dict[str, Any]) -> None:
        """One event of the session's text log at `place` = `(org, workgroup, task, session)`."""
        org, wg, task, session = place
        event = seal(self.account, org, (WG, wg), kind, body, wg=wg, task=task, session=session)
        try:
            post_event(self.account, event)
        except PlatformError as error:
            if error.fields.get("hub_error") not in ("epoch_stale", "log_fork"):
                raise
            self.account.forget(org)  # the workgroup's key or the log moved on: once more with the new ones
            post_event(self.account, seal(self.account, org, (WG, wg), kind, body, wg=wg, task=task, session=session))

    def _report(self, followed: Followed, state: str, reason: str | None = None) -> dict[str, Any] | None:
        """The state or heartbeat; None when the hub refused it (the session ended there or is not the person's)."""
        followed.beat_at = self.clock()
        body: dict[str, Any] = {"state": state, **({"reason": reason} if reason else {})}
        try:
            return self.account.call("POST", f"/v1/sessions/{segment(followed.session_id)}/local", body)
        except PlatformError as error:
            if error.code != "hub_refused":
                self.line(f"report_failed session_id={followed.session_id} code={error.code}")
                return {}  # unreachable for now: kept, asked again with the next heartbeat
            self.line(f"report_refused session_id={followed.session_id} hub_error={error.fields.get('hub_error')}")
            return None

    def _control(self, followed: Followed, action: object) -> None:
        name = tmux.session_name(followed.session_id)
        if action == "interrupt":
            with contextlib.suppress(tmux.TmuxError):
                self.terminal.send_keys(name, "Escape")
        elif action == "stop":
            self.terminal.kill_session(name)  # the next tick sees it gone: the end of its log, then `stopped`

    def _ended(self, followed: Followed) -> None:
        if followed.transcript is not None:
            self._send(followed, followed.transcript.finish)
        self._report(followed, "stopped")
        self.line(f"stopped session_id={followed.session_id}")

    # -- text messages -----------------------------------------------------------------------------------------

    def _input_path(self, session_id: str) -> Path:
        return localhost.state_dir(self.socket) / session_id / INPUT_FILE

    def _input_after(self, session_id: str) -> int:
        try:
            text = self._input_path(session_id).read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            return 0
        return int(text) if text.isdigit() else 0

    def _inputs(self, followed: Followed) -> None:
        query = {"kinds": INPUT_KIND, "task": followed.task_id, "session": followed.session_id}
        try:
            items, last = pull(self.account, followed.wg_id, query, followed.input_after)
        except PlatformError as error:
            self.line(f"input_unreadable session_id={followed.session_id} code={error.code}")
            return
        for item in items:
            self._input(followed, item)
        if last != followed.input_after:
            followed.input_after = last
            with contextlib.suppress(OSError):
                self._input_path(followed.session_id).write_text(f"{last}\n", encoding="ascii")

    def _input(self, followed: Followed, item: object) -> None:
        opened = open_item(self.account, followed.org_id, (WG, followed.wg_id), item)
        body = None if opened is None else opened.get("body")
        text = body.get("text") if isinstance(body, dict) else None
        if opened is None or opened.get("session") != followed.session_id:
            reason = "unverifiable"
        elif self.account.org_log(followed.org_id).state.acting(str(opened["author"])) != self.account.user_id:
            reason = "author"
        elif not _fresh(opened.get("ts"), self.wall()):
            reason = "stale"
        elif not isinstance(text, str) or not localhost.typable(text):
            reason = "body"  # empty, or a control character that would act as a key (E-46: text only)
        else:
            try:
                localhost.type_text(self.terminal, tmux.session_name(followed.session_id), text)
            except tmux.TmuxError:
                self.line(f"input_failed session_id={followed.session_id}")
            return
        self.line(f"input_dropped session_id={followed.session_id} reason={reason}")


def _never_taken(error: PlatformError) -> bool:
    """The hub refused a record of the text log for good (`FOR_GOOD`); anything else is asked again with the next
    tick."""
    return error.code == "hub_refused" and error.fields.get("status") in FOR_GOOD


def _fresh(stamp: object, now: float) -> bool:
    try:
        signed = datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return False
    return abs(now - signed) <= FRESH_S


@contextlib.contextmanager
def single(socket: Path) -> Iterator[bool]:
    """The bridge's lock (`<state dir>/bridge.lock`): True for the one bridge of the account, False when one runs."""
    path = localhost.state_dir(socket) / LOCK_FILE
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


def running(socket: Path) -> bool:
    """A bridge of the account runs (it holds the lock)."""
    with single(socket) as alone:
        return not alone


def run(bridge: Bridge, sleep: Callable[[float], None] = time.sleep) -> int:
    """The bridge's loop until it is idle (module docstring); the number of ticks."""
    ticks = 0
    bridge.line("started")
    while True:
        ticks += 1
        if not bridge.tick():
            bridge.line("idle_exit")
            return ticks
        sleep(TICK_S)
