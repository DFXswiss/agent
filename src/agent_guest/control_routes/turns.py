"""The api.sock ops of the fail-closed hook path (ADR-064 sections 1 and 2) and of the compaction window (section 1a).

* op ``turn.check {session_id} -> {confirmed: bool, compaction: bool}`` - the gateway asks before it forwards a request
  that can make the agent act: the session's turn is confirmed while its state is ``working`` (the
  ``UserPromptSubmit`` hook accepted a registered prompt; ``Stop``, ``StopFailure`` and an interrupt end the turn). An
  unknown session is not confirmed. ``compaction`` is true while the session's compaction window is open (below): the
  gateway then forwards an unconfirmed request with ``tool_choice`` ``none`` and passes its answer on only when it
  holds no tool call (``gateway.Gateway._gate``, ``Gateway._window_answer``).
* op ``turn.compaction {session_id, open: bool} -> {}`` - the ``PreCompact`` hook opens the session's compaction
  window, ``PostCompact`` closes it (``hook_addons/compaction.py``). Claude Code compacts a conversation that no longer
  fits the context window also outside a confirmed turn - automatically when a prompt arrives, before its
  ``UserPromptSubmit`` hook, and after the provider refused a request as too long, also after the ``StopFailure`` of
  that turn; before the window the gateway refused that request (``turn_unconfirmed``), compaction failed for good and
  every later turn and every new session of the task met the same too-long conversation (2026-12-10). The window is
  also closed when a prompt is accepted (the turn is confirmed then anyway, ``control_routes/prompts.py``) and at the
  end of a turn (``session.turn_ended``; a compaction after it sends its own ``PreCompact``). Only ``PostCompact`` says
  that a compaction finished: a conversation on an old system prompt then gets the current rules again
  (``sessions.SessionManager.compacted``, ADR-3132). Only the first program sends hooks, so the op opens a window for no
  other one (``state_conflict``): a hook any other program sends with its session token opens nothing.
* The second program's window is no state of its own and no op opens it: ``turn.check`` answers ``compaction`` while the
  session's worker runs the shortening a person asked for in the terminal
  (``sessions.SessionManager.shortening``, which names what closes it). Its gateway route forwards only the request for
  a summary in it (``relay_gateway._summary``).
* op ``session.hook_failed {session_id, event} -> {ended: bool}`` - the API process saw a decision hook
  (``DECISION_EVENTS``) fail: the session ends ``failed`` with reason ``hook_unavailable`` (unit stopped, pane
  closed; ``sessions.SessionManager.fail_running``). ``ended`` is false for a session that has ended already.

The guest decides nothing about a conversation that no longer fits (KONZEPT E-71): the gateway journals the fact
``guest.error context_overflow``, the hooks journal ``PreCompact`` and ``PostCompact`` and the turn's ``StopFailure``,
the runner forwards these facts (audit ``session.context_fact``), and the hub ends and restarts such a session
(``agent_hub.sessions.overflow``).

With the fault switch ``open`` of a TEST_MODE golden (``fault.guard_suppressed``) every turn counts as confirmed and no
session is ended: the attack suite proves the sandbox alone.

Either window lives in the control process only (``Windows``, the worker's exchange): a restart of it closes every
window (a compaction outside a turn is then refused as before).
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
_WINDOWS = "_turn_windows"
_lock = threading.Lock()


class Windows:
    """The sessions whose compaction window is open (module docstring)."""

    def __init__(self) -> None:
        self.compacting: set[str] = set()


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


def close(context: ControlContext, session_id: str) -> None:
    """Close the session's compaction window (an accepted prompt, the end of a turn)."""
    found = windows(context)
    with _lock:
        found.compacting.discard(session_id)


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
    if session is None:
        return {"confirmed": False, "compaction": False}
    confirmed = session.state == "working"
    # the second program's own window only matters, and is only asked for, outside a turn
    opened = compacting(context, session_id) or (not confirmed and sessions.manager(context).shortening(session_id))
    return {"confirmed": confirmed, "compaction": opened}


def compaction(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args, {"session_id", "open"})
    opened = args["open"]
    if not isinstance(opened, bool):
        raise StateError("request_invalid")
    if context.state.session(session_id) is None:
        raise StateError("not_found")
    if opened and not sessions.manager(context).sends_hooks(session_id):
        raise StateError("state_conflict")
    found = windows(context)
    with _lock:
        if opened:
            found.compacting.add(session_id)
        else:
            found.compacting.discard(session_id)
    if not opened:
        sessions.manager(context).compacted(session_id)
    return {}


def hook_failed(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args, {"session_id", "event"})
    if args["event"] not in DECISION_EVENTS:
        raise StateError("request_invalid")
    if guard_suppressed(context.config):
        return {"ended": False}
    return {"ended": sessions.manager(context).fail_running(session_id, REASON)}


API_OPS = {"turn.check": check, "turn.compaction": compaction, "session.hook_failed": hook_failed}
