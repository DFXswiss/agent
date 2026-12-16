"""In-memory state of the control process: session cache, assignment, pending calls (05-runner.md §4.4, §4.6 no. 1).

The ``session`` table is read once at start and afterwards changed only through ``State.save_session`` (called by
control routes such as ``POST /v1/sessions``); the cache is updated after the commit, never by re-reading the
database per request. Token lookup hashes nothing itself: the caller passes the SHA-256 of the bearer token and the
cache compares it with ``hmac.compare_digest`` against every stored hash (no early exit), so the time does not depend
on which session matches.

Interface:

* ``Session`` - row of the ``session`` table
* ``State(journal)`` - loads sessions and the persisted assignment/broken flags
* ``State.sessions()``, ``State.session(id)``, ``State.save_session(session, db=None)``
* ``State.resolve(token_sha256_hex) -> Session | None`` - only sessions that are not ``stopped``/``failed``
* ``State.assignment``, ``State.assign(vm_id, org_id, wg_id)`` - once per VM (``already_assigned``; ``state_conflict``
  when broken); repeating the same assignment is accepted
* ``State.broken``, ``State.mark_broken()``
* ``Pending(journal, state)`` - MCP calls waiting for the runner (02 section 5 ``pending``):
  ``create(session_id, kind, body) -> pending_id`` writes the pending row and its journal record
  (``operation.request``, ``platform.query`` or ``workvm.call`` with ``pending_id`` added) in one transaction;
  ``answer(pending_id, answer)`` stores the runner's answer once (an identical repeat is accepted, a different one is
  ``state_conflict``); ``wait(pending_id, timeout, session_id, final=False) -> answer | None`` blocks until answered,
  the time limit or ``close()``; with ``final`` a query or work VM call unanswered at the time limit ends at once
  (``unanswered``: the row is removed with ``guest.error pending_unanswered``, never an hour later as
  ``pending_expired``). With the journal's ``sealer`` the request and the answer are stored sealed under the session's
  journal key (``journalseal``, ADR-776 section 4); an answer that no longer opens (the session's folder locked) is
  no answer, and a call or answer of a session whose folder is locked is refused ``not_found`` (never stored in
  clear)
"""

from __future__ import annotations

import hmac
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Literal

from agent_guest import journalseal, screenshots
from agent_guest.clock import iso_ms, uuid7
from agent_guest.journal import Journal, canonical
from agent_guest.journalseal import ANSWER, REQUEST

INACTIVE_STATES = frozenset({"stopped", "failed"})
PENDING_KINDS = {
    "operation": "operation.request",
    "query": "platform.query",
    "workvm": "workvm.call",
    "relay": "hub.relay",
}
FINAL_KINDS = frozenset({"query", "workvm"})
"""The pending kinds whose tool waits once and then answers `timeout` (`mcp_tools._forward`, `mcp.forward_query`): no
answer can reach the session after that wait, so the call ends there (`Pending.unanswered`)."""
UNANSWERED = "pending_unanswered"
"""The `guest.error` code of a call that ended unanswered at its tool's time limit."""


class StateError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Session:
    id: str
    uid: int
    token_sha256: str
    state: str
    workspace: str
    claude_session_id: str | None
    created_at: str


class State:
    def __init__(self, journal: Journal) -> None:
        self.journal = journal
        self._lock = threading.Lock()
        with journal.transaction() as db:
            rows = db.execute(
                "SELECT id, uid, token_sha256, state, workspace, claude_session_id, created_at FROM session"
            ).fetchall()
            meta = dict(db.execute("SELECT key, value FROM guest_meta").fetchall())
        self._sessions = {row[0]: Session(*row) for row in rows}
        self._assignment: dict[str, str] | None = json.loads(meta["assignment"]) if "assignment" in meta else None
        self._broken = meta.get("broken") == "1"

    def sessions(self) -> list[Session]:
        with self._lock:
            return sorted(self._sessions.values(), key=lambda session: session.id)

    def session(self, session_id: str) -> Session | None:
        with self._lock:
            return self._sessions.get(session_id)

    def save_session(self, session: Session, db: sqlite3.Connection | None = None) -> None:
        """Insert or replace the row; the cache follows after the commit of the surrounding transaction."""
        if db is None:
            with self.journal.transaction() as own:
                self.save_session(session, own)
            return
        db.execute(
            "INSERT OR REPLACE INTO session (id, uid, token_sha256, state, workspace, claude_session_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                session.id,
                session.uid,
                session.token_sha256,
                session.state,
                session.workspace,
                session.claude_session_id,
                session.created_at,
            ),
        )
        self.journal.after_commit(lambda: self._cache(session))

    def _cache(self, session: Session) -> None:
        with self._lock:
            self._sessions[session.id] = session

    def forget_session(self, session_id: str, db: sqlite3.Connection) -> None:
        """Delete the row inside the caller's transaction (ADR-776: the purge of a closed task's session); the cache
        follows after the commit."""
        db.execute("DELETE FROM session WHERE id = ?", (session_id,))
        self.journal.after_commit(lambda: self._uncache(session_id))

    def _uncache(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def resolve(self, token_hash: str) -> Session | None:
        wanted = token_hash.encode("ascii", "replace")
        found: Session | None = None
        with self._lock:
            candidates = list(self._sessions.values())
        for session in candidates:
            if hmac.compare_digest(session.token_sha256.encode("ascii"), wanted):
                found = session
        if found is None or found.state in INACTIVE_STATES:
            return None
        return found

    @property
    def assignment(self) -> dict[str, str] | None:
        with self._lock:
            return None if self._assignment is None else dict(self._assignment)

    @property
    def broken(self) -> bool:
        with self._lock:
            return self._broken

    def assign(self, vm_id: str, org_id: str, wg_id: str) -> None:
        wanted = {"vm_id": vm_id, "org_id": org_id, "wg_id": wg_id}
        with self.journal.transaction() as db:
            with self._lock:
                current, broken = self._assignment, self._broken
            if current is not None:
                if current != wanted:
                    raise StateError("already_assigned")
                return
            if broken:
                raise StateError("state_conflict")
            db.execute("INSERT INTO guest_meta (key, value) VALUES ('assignment', ?)", (canonical(wanted),))
            self.journal.after_commit(lambda: self._set_assignment(wanted))

    def _set_assignment(self, value: dict[str, str]) -> None:
        with self._lock:
            self._assignment = value

    def mark_broken(self) -> None:
        with self.journal.transaction() as db:
            db.execute("INSERT OR REPLACE INTO guest_meta (key, value) VALUES ('broken', '1')")
            self.journal.after_commit(self._set_broken)

    def _set_broken(self) -> None:
        with self._lock:
            self._broken = True


class Pending:
    def __init__(self, journal: Journal, state: State) -> None:
        self.journal = journal
        self.state = state
        self._cond = threading.Condition()
        self._closed = False

    def create(
        self, session_id: str, kind: Literal["operation", "query", "workvm", "relay"], body: dict[str, Any]
    ) -> str:
        session = self.state.session(session_id)
        if session is None or session.state in INACTIVE_STATES:
            raise StateError("not_found")
        if kind not in PENDING_KINDS:
            raise StateError("request_invalid")
        now = self.journal.clock.now()
        pending_id = uuid7(now)
        record = {**body, "pending_id": pending_id}
        with self.journal.transaction() as db:
            db.execute(
                "INSERT INTO pending (id, session_id, kind, request, state, created_at)"
                " VALUES (?, ?, ?, ?, 'waiting', ?)",
                (pending_id, session_id, kind, self._sealed(session_id, REQUEST, canonical(record)), iso_ms(now)),
            )
            self.journal.insert(db, PENDING_KINDS[kind], record, session_id)
        return pending_id

    def _sealed(self, session_id: str, purpose: str, text: str) -> str:
        """A payload column under the session's journal key (``journalseal``, ADR-776 section 4); ``not_found`` for a
        session whose folder is locked (nothing of it is stored in clear; the runner counts a refused answer as
        delivered)."""
        sealer = self.journal.sealer
        try:
            return text if sealer is None else sealer.column(session_id, purpose, text)
        except journalseal.Locked:
            raise StateError("not_found") from None

    def _opened(self, session_id: str, purpose: str, stored: str) -> str | None:
        sealer = self.journal.sealer
        return stored if sealer is None else sealer.opened(session_id, purpose, stored)

    def answer(self, pending_id: str, answer: dict[str, Any]) -> None:
        text = canonical(answer)
        with self.journal.transaction() as db:
            row = db.execute(
                "SELECT session_id, state, answer, kind, request FROM pending WHERE id = ?", (pending_id,)
            ).fetchone()
            if row is None:
                raise StateError("not_found")
            session_id, state, stored, kind, request = row
            if state == "answered":
                # the same answer again is no change; one that does not open any more (a locked folder) is taken as it
                if self._opened(session_id, ANSWER, stored) not in (text, None):
                    raise StateError("state_conflict")
                return
            db.execute(
                "UPDATE pending SET state = 'answered', answer = ?, answered_at = ? WHERE id = ?",
                (self._sealed(session_id, ANSWER, text), iso_ms(self.journal.clock.now()), pending_id),
            )
            if kind == "workvm":
                self._screenshot(db, session_id, request, answer)
            self.journal.after_commit(self._wake)

    def _screenshot(self, db: sqlite3.Connection, session_id: str, request: str, answer: dict[str, Any]) -> None:
        """Record the file a screenshot tool's answer says it wrote (``screenshots``, ADR-072 addendum 2026-12-12)."""
        tool = json.loads(self._opened(session_id, REQUEST, request) or "{}").get("tool")
        path = screenshots.written(tool, answer)
        if path is not None:
            screenshots.record(db, self.journal.sealer, session_id, str(tool), path)

    def _wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _lookup(self, pending_id: str, session_id: str) -> dict[str, Any] | None:
        with self.journal.transaction() as db:
            row = db.execute("SELECT session_id, answer FROM pending WHERE id = ?", (pending_id,)).fetchone()
        if row is None or row[0] != session_id:
            raise StateError("not_found")
        text = None if row[1] is None else self._opened(session_id, ANSWER, row[1])
        return None if text is None else dict(json.loads(text))

    def wait(self, pending_id: str, timeout: float, session_id: str, final: bool = False) -> dict[str, Any] | None:
        """The answer within `timeout`, else None. With `final` (the tool's last wait for a call of a kind in
        `FINAL_KINDS`), a call still unanswered at the time limit ends here: `unanswered`."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while True:
                answer = self._lookup(pending_id, session_id)
                remaining = deadline - time.monotonic()
                if answer is not None or self._closed:
                    return answer
                if remaining <= 0:
                    return self.unanswered(pending_id, session_id) if final else None
                self._cond.wait(remaining)

    def unanswered(self, pending_id: str, session_id: str) -> dict[str, Any] | None:
        """End a call of a kind in `FINAL_KINDS` whose tool stopped waiting without an answer: the row is removed
        with `guest.error pending_unanswered` of its session in the same transaction, at the end of the tool's own
        wait instead of `PENDING_SECONDS` later (`pending_expired`); a later answer of the runner is refused
        `not_found` (the runner logs it as late). An answer that arrived meanwhile is returned instead; a call of
        another kind (an operation's answer may come after the tool's wait, `get_operation`) stays."""
        with self.journal.transaction() as db:
            row = db.execute(
                "SELECT session_id, state, answer, kind FROM pending WHERE id = ?", (pending_id,)
            ).fetchone()
            if row is None or row[0] != session_id:
                raise StateError("not_found")
            _, state, stored, kind = row
            if state == "answered":
                text = self._opened(session_id, ANSWER, stored)
                return None if text is None else dict(json.loads(text))
            if kind not in FINAL_KINDS:
                return None
            db.execute("DELETE FROM pending WHERE id = ?", (pending_id,))
            self.journal.insert(db, "guest.error", {"code": UNANSWERED}, session_id)
        return None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
