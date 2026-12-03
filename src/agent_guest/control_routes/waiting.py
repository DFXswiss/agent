"""The api.sock op of a waiting instruction (``waiting.py``, ``hook_addons/instruction_waiting.py``).

* op ``prompt.waiting {session_id} -> {notice: string | null}`` - the session notice that an instruction waits for a
  working main session, null for nothing to say

Unknown sessions answer ``not_found``, malformed arguments ``request_invalid``.
"""

from __future__ import annotations

from typing import Any

from agent_guest import waiting
from agent_guest.control import ControlContext
from agent_guest.state import StateError


def waiting_notice(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = args.get("session_id")
    if set(args) != {"session_id"} or not isinstance(session_id, str) or not session_id:
        raise StateError("request_invalid")
    return {"notice": waiting.notice(context, session_id)}


API_OPS = {"prompt.waiting": waiting_notice}
