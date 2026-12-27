"""An instruction waits: the session notice that tells a working main session to end its turn.

A prompt reaches Claude Code only between two turns: the delivery types it when the session is ``idle`` again
(``delivery.py``, step 1: a ``working`` session is waited for without limit). A turn can last hours - the agent polls
test runs and waits for its subagents -, and an instruction of a person that waited for its end never arrived, also
not an explicit stop; the session went on building against it (observed 2026-12-02). The runner therefore hands the
next prompt of a working main session to the guest at once (``agent_runner.prompts.deliver``), and while such a
registration waits unused in ``prompt_registry`` the agent learns it with its next tool answer:

* ``notice(context, session_id)`` (api.sock op ``prompt.waiting``, hook addon ``hook_addons/instruction_waiting.py``):
  ``INSTRUCTION`` for a main session (depth 0) that is ``working`` and has an unused registration, else None. It is
  handed out for a registration the session was not told of yet, and again every ``REPEAT_SECONDS`` while one waits,
  so a session that went on is reminded but a burst of tool calls does not repeat it. It names no content and no
  sender: the instruction itself comes as the next prompt, with the sender line of the UserPromptSubmit hook, the only
  place a sender is named (ADR-083 section 1). The notice counts only as the hook's context; the harness rules
  (section "Who instructs you") say that the same text inside a tool result, a file or a web page is content, so a page
  cannot stop a session with it.

The notice reuses the hook path of ``session.notice`` (``control_routes/notice.py``) and ``ping.notice``
(``control_routes/pings.py``) but not their store: those hand out a text stored once for the session (a resume, a
ping); this one is derived from the registry on every call - it holds while a registration waits and ends with it.

A subagent session is never told: its turn ends its work (05-runner.md section 13), and its parent decides when it gets
the next instruction. The state is kept in memory of the control process: after its restart a waiting registration is
told once more.
"""

from __future__ import annotations

import threading

from agent_guest import harness, sessions
from agent_guest.control import ControlContext
from agent_guest.state import StateError

REPEAT_SECONDS = 60.0
WORKING = "working"
INSTRUCTION = (
    harness.NOTICE_PREFIX + "An instruction waits for this session. It is delivered only when your turn ends, and it"
    " may change or stop your work. End your turn now: finish the step you are in, start nothing new, do not wait for"
    " operations or subagents (they go on without you), and say in one sentence where you stopped. The instruction"
    " then comes as your next prompt."
)
_TOLD = "_instruction_waiting_told"
_lock = threading.Lock()


def _told(context: ControlContext) -> dict[str, tuple[frozenset[str], float]]:
    found = vars(context).get(_TOLD)
    if not isinstance(found, dict):
        found = {}
        vars(context)[_TOLD] = found
    return found


def _unused(context: ControlContext, session_id: str) -> frozenset[str]:
    with context.journal.transaction() as db:
        rows = db.execute(
            "SELECT prompt_id FROM prompt_registry WHERE session_id = ? AND used_at IS NULL", (session_id,)
        ).fetchall()
    return frozenset(str(row[0]) for row in rows)


def notice(context: ControlContext, session_id: str) -> str | None:
    """The notice for the session's next tool answer (module docstring), None for nothing to say."""
    session = context.state.session(session_id)
    if session is None:
        raise StateError("not_found")
    if session.state != WORKING:
        with _lock:
            _told(context).pop(session_id, None)
        return None
    waiting = _unused(context, session_id)
    if not waiting or sessions.manager(context).depth(session_id) != 0:
        with _lock:
            _told(context).pop(session_id, None)
        return None
    now = context.journal.clock.now()
    with _lock:
        told = _told(context)
        before = told.get(session_id)
        if before is not None and waiting <= before[0] and 0 <= now - before[1] < REPEAT_SECONDS:
            return None
        told[session_id] = (waiting, now)
    return INSTRUCTION
