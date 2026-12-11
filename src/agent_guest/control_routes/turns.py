"""The api.sock ops of the fail-closed hook path (ADR-064 sections 1 and 2) and of the compaction window.

* op ``turn.check {session_id} -> {confirmed: bool, compaction: bool}`` - the gateway asks before it forwards a request
  that can make the agent act: the session's turn is confirmed while its state is ``working`` (the
  ``UserPromptSubmit`` hook accepted a registered prompt; ``Stop``, ``StopFailure`` and an interrupt end the turn). An
  unknown session is not confirmed. ``compaction`` is true while the session's compaction window is open (below): the
  gateway then forwards an unconfirmed request with ``tool_choice`` ``none``, so its answer cannot make the agent act.
* op ``turn.compaction {session_id, open: bool} -> {}`` - the ``PreCompact`` hook opens the session's compaction
  window, ``PostCompact`` closes it (``hook_addons/compaction.py``). Claude Code compacts a conversation that no longer
  fits the context window also outside a confirmed turn - automatically when a prompt arrives, before its
  ``UserPromptSubmit`` hook, and after the provider refused a request as too long; before the window the gateway
  refused that request (``turn_unconfirmed``), compaction failed for good and every later turn and every new session
  of the task met the same too-long conversation (2026-12-10). The window is also closed when a prompt is accepted (the
  turn is confirmed then anyway, ``control_routes/prompts.py``) and at the end of a turn (``session.turn_ended``).
* op ``turn.overflow {session_id} -> {}`` - the gateway saw the provider refuse a request of the session because its
  prompt is too long for the model's context window: journaled ``guest.error context_overflow`` (it reaches the task
  history, ADR-064 section 5) and kept for the end of the turn. A failed turn (``StopFailure``) that ends while such an
  overflow is kept, with no finished compaction since (``PostCompact`` drops it), leaves a conversation the model can
  no longer take: the session ends ``failed`` with the reason ``context_overflow`` (``session.turn_ended``), and the hub
  decides what follows (it starts the session again with a new conversation, ``agent_hub.sessions.recovery`` and
  ``agent_hub.contexts.start_failures``).
* op ``session.hook_failed {session_id, event} -> {ended: bool}`` - the API process saw a decision hook
  (``DECISION_EVENTS``) fail: the session ends ``failed`` with reason ``hook_unavailable`` (unit stopped, pane
  closed; ``sessions.SessionManager.fail_running``). ``ended`` is false for a session that has ended already.

With the fault switch ``open`` of a TEST_MODE golden (``fault.guard_suppressed``) every turn counts as confirmed and no
session is ended: the attack suite proves the sandbox alone.

The window and the kept overflow live in the control process only (``Windows``): a restart of it closes every window
(a compaction then is refused as before) and forgets the overflows (the turn then ends ``idle`` as before).
"""

from __future__ import annotations

import threading
from typing import Any

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.fault import guard_suppressed
from agent_guest.state import StateError

DECISION_EVENTS = frozenset({"UserPromptSubmit", "PreToolUse", "Stop", "StopFailure"})
REASON = "hook_unavailable"
OVERFLOW = "context_overflow"
"""The ``guest.error`` code of a request the provider refused as too long, and the failure reason of a session whose
failed turn ended with such a refusal and no finished compaction (module docstring)."""
_WINDOWS = "_turn_windows"
_lock = threading.Lock()


class Windows:
    """The sessions whose compaction window is open and those with a kept overflow (module docstring)."""

    def __init__(self) -> None:
        self.compacting: set[str] = set()
        self.overflowed: set[str] = set()


def windows(context: ControlContext) -> Windows:
    with _lock:
        found = vars(context).get(_WINDOWS)
        if not isinstance(found, Windows):
            found = vars(context)[_WINDOWS] = Windows()
        return found


def compacting(context: ControlContext, session_id: str) -> bool:
    found = windows(context)
    with _lock:
        return session_id in found.compacting


def close(context: ControlContext, session_id: str) -> bool:
    """Close the session's compaction window and take its kept overflow; whether an overflow was kept."""
    found = windows(context)
    with _lock:
        found.compacting.discard(session_id)
        kept = session_id in found.overflowed
        found.overflowed.discard(session_id)
        return kept


def _session_id(args: dict[str, Any], names: set[str]) -> str:
    session_id = args.get("session_id")
    if set(args) != names or not isinstance(session_id, str):
        raise StateError("request_invalid")
    return session_id


def check(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args, {"session_id"})
    if guard_suppressed(context.config):
        return {"confirmed": True, "compaction": False}
    session = context.state.session(session_id)
    confirmed = session is not None and session.state == "working"
    return {"confirmed": confirmed, "compaction": session is not None and compacting(context, session_id)}


def compaction(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args, {"session_id", "open"})
    opened = args["open"]
    if not isinstance(opened, bool):
        raise StateError("request_invalid")
    if context.state.session(session_id) is None:
        raise StateError("not_found")
    found = windows(context)
    with _lock:
        if opened:
            found.compacting.add(session_id)
        else:
            # a finished compaction: the conversation fits again, an overflow before it no longer counts
            found.compacting.discard(session_id)
            found.overflowed.discard(session_id)
    return {}


def overflow(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args, {"session_id"})
    if context.state.session(session_id) is None:
        raise StateError("not_found")
    found = windows(context)
    with _lock:
        found.overflowed.add(session_id)
    context.journal.append("guest.error", {"code": OVERFLOW}, session_id)
    return {}


def hook_failed(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args, {"session_id", "event"})
    if args["event"] not in DECISION_EVENTS:
        raise StateError("request_invalid")
    if guard_suppressed(context.config):
        return {"ended": False}
    return {"ended": sessions.manager(context).fail_running(session_id, REASON)}


API_OPS = {
    "turn.check": check,
    "turn.compaction": compaction,
    "turn.overflow": overflow,
    "session.hook_failed": hook_failed,
}
