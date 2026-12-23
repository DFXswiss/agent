"""Control actions ``interrupt`` and ``suspend``, and the end of a turn (05-runner.md §5.5, §6.3, §13; 03-api.md §7.1).

``POST /v1/sessions/{id}/control`` is routed by ``control_routes/sessions.py`` (GST-02, which handles ``stop``); the
other actions are this module's ``CONTROL_ACTIONS``:

* ``interrupt`` - ``Escape`` into the pane (``delivery.Delivery.interrupt``, the only key besides prompt delivery,
  ADR-016). Only for a session whose agent runs (``agent_starting``, ``prompt_delivering``, ``working``, ``idle``),
  otherwise ``409 state_conflict``. Claude Code sends no Stop hook for an interrupted turn, so a ``working`` session
  becomes ``idle`` here. A second interrupt within ``INTERRUPT_GAP_SECONDS`` is answered without a key: two quick
  ``Escape`` presses open Claude Code's rewind dialog instead of interrupting.
* ``suspend`` - only from ``idle`` or ``prompt_delivering`` (``suspended`` again answers ``{}``; every other state
  ``409 state_conflict``; ``prompt_delivering`` is a session that waits in its terminal for a first turn, KONZEPT
  E-56, and the runner asks only when no prompt waits for it):
  stop the unit and close the window, keep directories and transcript (``sessions.stop_session(..., "suspended")``).
  Resume is a new ``POST /v1/sessions`` with ``resume_claude_session_id`` (GST-02, ``--resume``).
* ``end_turn`` - a ``working`` session whose Stop hook never came: ``idle`` without a key, only when it waits for input
  (``end_turn``); otherwise ``409 state_conflict``.

api.sock op ``session.turn_ended {session_id, claude_session_id: string | null, failed: bool, stop_error?, final_text?}
-> {state}``
(called by the ``hook_addons/idle.py`` addon for ``Stop`` and, with ``failed`` true and the error class
``stop_error``, ``StopFailure``): a ``working`` session becomes ``idle`` (``session.state idle`` with the Claude
session ID of the hook, kept in the session cache for a later resume, and for a failed turn ``stop_error``, FIX-02:
the runner continues a turn a model rate limit ended); a failed turn also returns the TUI to its input, its error is
journaled by the hook itself (``session.hook``). ``stop_error`` is only allowed with ``failed`` true and must be
one of ``policy.STOP_ERRORS``. For a subagent session (``depth`` > 0) the transition after a successful ``Stop`` also
calls every ``SUBAGENT_STOP`` callback of the ``control_routes`` modules (``callback(context, session_id)``, module
order, checked when called; a failing callback is logged and changes nothing): the completion hook of RUN-11 (05 §13:
the first Stop ends a subagent). The end of a turn also closes the session's compaction window (``turns.close``); a
compaction the client starts after it sends its own ``PreCompact``. The op answers the session state after the call.
``final_text`` (only with ``failed`` false) is the turn's final text of a ``Stop``: for a main session started with the
hub's moved-target rule the ``idle`` record names the rule's version as ``moved_target`` when the text matches it
(``agent_guest.moved_target``, ADR-1316 D-5); the text itself is neither journaled nor kept. For a main session
started with the hub's early-stop rule whose text the moved-target rule did not match, the ``idle`` record names
``early_stop {rule, cause}`` when the text ends the turn early while the last instruction of a person asked for work
(``agent_guest.early_stop``, pull request #2194); again only the rule's version and the kind, never the text.
"""

from __future__ import annotations

import re
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from agent_guest import contexts, delivery, early_stop, moved_target, registry, sessions, tmux
from agent_guest.clock import iso_ms
from agent_guest.control import ControlContext
from agent_guest.control_routes import turns
from agent_guest.policy import STOP_ERRORS
from agent_guest.state import StateError

INTERRUPT_GAP_SECONDS = 2.0
END_TURN_QUIET_SECONDS = 60.0
"""How long the conversation of a session must be quiet before ``end_turn`` takes its last answer as final. Not
``contexts.SETTLE_SECONDS`` (1 s): that waits for the last write of a turn whose end is known; this rules out a turn
that still streams its next block, which can take far longer than a second."""
BUSY_MARK = "esc to interrupt"
"""What Claude Code shows under a running turn (lower case): a pane that shows it still works."""
LIVE_STATES = frozenset({"agent_starting", "prompt_delivering", "working", "idle"})
_CLAUDE_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_INTERRUPTS = "_interrupts"
_interrupt_lock = threading.Lock()

SubagentStop = Callable[[ControlContext, str], None]


def _live(context: ControlContext, session_id: str) -> str:
    session = context.state.session(session_id)
    if session is None:
        raise StateError("not_found")
    return session.state


def _first_interrupt(context: ControlContext, session_id: str) -> bool:
    now = context.journal.clock.now()
    with _interrupt_lock:
        last: dict[str, float] = vars(context).setdefault(_INTERRUPTS, {})
        previous = last.get(session_id)
        if previous is not None and 0 <= now - previous < INTERRUPT_GAP_SECONDS:
            return False
        last[session_id] = now
        return True


def interrupt(context: ControlContext, session_id: str) -> None:
    if _live(context, session_id) not in LIVE_STATES:
        raise StateError("state_conflict")
    if not _first_interrupt(context, session_id):
        return
    if sessions.manager(context).agent_kind(session_id) != "claude":
        sessions.manager(context).interrupt_codex(session_id)
        return
    try:
        delivery.manager(context).interrupt(session_id)
    except (tmux.TmuxError, OSError, subprocess.SubprocessError):
        raise StateError("state_conflict") from None
    mark_idle(context, session_id, None)


SUSPENDABLE = frozenset({"idle", "prompt_delivering"})
"""States from which `suspend` stops a session (module docstring)."""


def suspend(context: ControlContext, session_id: str) -> None:
    state = _live(context, session_id)
    if state == "suspended":
        return
    if state not in SUSPENDABLE:
        raise StateError("state_conflict")
    if sessions.manager(context).agent_kind(session_id) != "claude":
        raise StateError("state_conflict")
    # Under the pane lock: a delivery never types into a session that is being suspended.
    with delivery.manager(context).pane_lock(session_id):
        if _live(context, session_id) not in SUSPENDABLE:
            raise StateError("state_conflict")
        sessions.stop_session(context, session_id, "suspended")


def end_turn(context: ControlContext, session_id: str) -> None:
    """The runner noticed a ``working`` session whose conversation ended with a final answer and did not change for
    its checkpoint interval: the Stop hook of that turn may never have come (2026-12-03, resumed sessions stood
    ``working`` for hours). The turn is ended - ``idle`` journaled, nothing typed into the pane - only when, under the
    pane's lock (no delivery types meanwhile), the session is ``working``, its conversation ends with a final answer
    and was not written for ``END_TURN_QUIET_SECONDS`` (``contexts.waits_for_input``), and the pane shows an input
    box and no running turn (``BUSY_MARK``) - both must hold, so a changed screen of the TUI ends nothing; otherwise
    ``state_conflict``. Text in the box does not count: the TUI may show a hint in an empty box, nothing is typed
    here, and a delivery empties the box before it types."""
    if _live(context, session_id) != "working":
        raise StateError("state_conflict")
    manager = delivery.manager(context)
    with manager.pane_lock(session_id):
        session = context.state.session(session_id)
        if session is None or session.state != "working":
            raise StateError("state_conflict")
        if not contexts.waits_for_input(session, END_TURN_QUIET_SECONDS):
            raise StateError("state_conflict")
        try:
            screen = manager.pane.capture(tmux.session_name(session_id))
        except (tmux.TmuxError, OSError, subprocess.SubprocessError):
            raise StateError("state_conflict") from None
        if delivery.input_box(screen) is None or BUSY_MARK in screen.lower():
            raise StateError("state_conflict")  # no input box, or a turn still runs: nothing is ended
        if not mark_idle(context, session_id, None):
            raise StateError("state_conflict")  # its Stop hook came meanwhile: the turn ended on its own


CONTROL_ACTIONS = {"interrupt": interrupt, "suspend": suspend, "end_turn": end_turn}


def mark_idle(
    context: ControlContext,
    session_id: str,
    claude_session_id: str | None,
    stop_error: str | None = None,
    moved_target: int | None = None,
    *,
    early: dict[str, Any] | None = None,
) -> bool:
    """``working`` -> ``idle`` (journal and cache in one transaction, with the ``stop_error`` of a failed turn, the
    version of the moved-target rule its final text matched, ``moved_target``, and the early stop it ended with,
    ``early_stop``); ``False`` when the session was not working."""
    at = iso_ms(context.journal.clock.now())
    with context.journal.transaction() as db:
        session = context.state.session(session_id)
        if session is None:
            raise StateError("not_found")
        if session.state != "working":
            return False
        if claude_session_id is not None:
            session = replace(session, claude_session_id=claude_session_id)
        context.state.save_session(replace(session, state="idle"), db)
        body: dict[str, Any] = {"state": "idle", "at": at}
        if session.claude_session_id is not None:
            body["claude_session_id"] = session.claude_session_id
        if stop_error is not None:
            body["stop_error"] = stop_error
        if moved_target is not None:
            body["moved_target"] = moved_target
        if early is not None:
            body["early_stop"] = early
        context.journal.insert(db, "session.state", body, session_id)
    return True


def _moved_target(context: ControlContext, session_id: str, final_text: str | None) -> int | None:
    """The version of the hub's moved-target rule the final text of a main session's turn matches
    (``agent_guest.moved_target``, ADR-1316 D-5); None for a subagent, a session started without a rule, a turn without
    a final text or one that does not match. A rule that cannot be applied changes nothing about the turn's end."""
    if final_text is None or _subagent(context, session_id):
        return None
    try:
        return moved_target.matches(moved_target.rule_of(sessions.manager(context)._meta(session_id)), final_text)
    except Exception:  # the end of the turn never fails for the check
        sys.stderr.write("agent-guest-control: moved-target check failed\n")
        traceback.print_exc(file=sys.stderr)
        return None


def _early_stop(context: ControlContext, session_id: str, final_text: str | None) -> dict[str, Any] | None:
    """The early stop the final text of a main session's turn ends with, ``{rule, cause}`` (``agent_guest.early_stop``,
    pull request #2194); None for a subagent, a session started without the rule, a turn without a final text, one
    whose last instruction of a person asked only for an answer, a plan or a stop, or one that ends no early stop. A
    rule that cannot be applied changes nothing about the turn's end."""
    if final_text is None or _subagent(context, session_id):
        return None
    try:
        rule = early_stop.rule_of(sessions.manager(context)._meta(session_id))
        return early_stop.matched(context, rule, session_id, final_text)
    except Exception:  # the end of the turn never fails for the check
        sys.stderr.write("agent-guest-control: early-stop check failed\n")
        traceback.print_exc(file=sys.stderr)
        return None


def subagent_stop_handlers() -> list[SubagentStop]:
    """``SUBAGENT_STOP`` of every ``control_routes`` module (a sequence of callables), in module order."""
    found: list[SubagentStop] = []
    for module in registry.modules(registry.CONTROL_ROUTES):
        value = getattr(module, "SUBAGENT_STOP", ())
        if not isinstance(value, list | tuple) or not all(callable(item) for item in value):
            raise registry.RegistryError("registry_invalid", f"{module.__name__}.SUBAGENT_STOP")
        found.extend(value)
    return found


def _subagent(context: ControlContext, session_id: str) -> bool:
    identity = sessions.manager(context)._meta(session_id).get("identity")
    depth = identity.get("depth") if isinstance(identity, dict) else None
    return type(depth) is int and depth > 0


def turn_ended(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id, claude_session_id = args.get("session_id"), args.get("claude_session_id")
    failed, stop_error = args.get("failed"), args.get("stop_error")
    final_text = args.get("final_text")
    if set(args) - {"stop_error", "final_text"} != {"session_id", "claude_session_id", "failed"}:
        raise StateError("request_invalid")
    if not isinstance(session_id, str) or not isinstance(failed, bool):
        raise StateError("request_invalid")
    if stop_error is not None and (not failed or stop_error not in STOP_ERRORS):
        raise StateError("request_invalid")
    if final_text is not None and (failed or not isinstance(final_text, str)):
        raise StateError("request_invalid")
    if claude_session_id is not None and not (
        isinstance(claude_session_id, str) and _CLAUDE_ID_RE.fullmatch(claude_session_id)
    ):
        raise StateError("request_invalid")
    turns.close(context, session_id)
    matched = _moved_target(context, session_id, final_text)
    # a turn end the moved-target rule matched gets that answer alone (ADR-497); only another one can be an early stop
    early = _early_stop(context, session_id, final_text) if matched is None else None
    ended = mark_idle(context, session_id, claude_session_id, stop_error, matched, early=early)
    if ended and not failed and _subagent(context, session_id):
        _subagent_stopped(context, session_id, subagent_stop_handlers())
    return {"state": _live(context, session_id)}


def _subagent_stopped(context: ControlContext, session_id: str, handlers: Sequence[SubagentStop]) -> None:
    for handler in handlers:
        try:
            handler(context, session_id)
        except Exception:
            sys.stderr.write("agent-guest-control: subagent stop handler failed\n")
            traceback.print_exc(file=sys.stderr)


API_OPS = {"session.turn_ended": turn_ended}
