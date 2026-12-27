"""The session notice on ``api.sock`` (KOR-33, ADR-072 section 7; ``sessions.py``, ``hook_addons/notice.py``).

* op ``session.notice {session_id} -> {notice: string | null, mark?: string}``: the pending notice of a resumed or
  restored conversation - what changed and the session facts it does not know yet -, handed out once
  (``SessionManager.hand_notice``), and the next part of the session rules when it began under other ones
  (``rules_notice.py``), then with its ``mark``; ``null`` when nothing is pending.
* op ``session.notice_told {session_id, mark} -> {}``: the hook answer with that part went out; without it the same
  part goes out again.
"""

from __future__ import annotations

from typing import Any

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.state import StateError


def notice(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = args.get("session_id")
    if set(args) != {"session_id"} or not isinstance(session_id, str):
        raise StateError("request_invalid")
    text, mark = sessions.hand_notice(context, session_id)
    return {"notice": text} if mark is None else {"notice": text, "mark": mark}


def told(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id, mark = args.get("session_id"), args.get("mark")
    if set(args) != {"session_id", "mark"} or not isinstance(session_id, str) or not isinstance(mark, str):
        raise StateError("request_invalid")
    sessions.notice_told(context, session_id, mark)
    return {}


API_OPS = {"session.notice": notice, "session.notice_told": told}
