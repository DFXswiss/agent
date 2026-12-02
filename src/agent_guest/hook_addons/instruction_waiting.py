"""Hook addon: an instruction waits, end the turn (``waiting.py``).

For a decorated ``PostToolUse`` the addon asks the control process whether an instruction waits for the session
(api.sock op ``prompt.waiting``); the session notice it answers becomes ``additionalContext``, so a working main
session learns it with the answer of its next tool call - also while it only waits for operations or subagents, whose
tools answer at least every 30 seconds. It runs after ``draft_pr`` and before ``notice`` and ``pings`` (module order),
whose texts follow after a blank line. A failure of the op is counted by ``hooks.py`` as ``guest.error
hook_handler_failed``; the hook decision is unchanged.
"""

from __future__ import annotations

from agent_guest.hooks import HookAddon, HookCall
from agent_guest.server import ApiContext


def handle(context: ApiContext, call: HookCall) -> str | None:
    if not call.decorate:
        return None
    notice = context.control.call("prompt.waiting", {"session_id": call.session_id}).get("notice")
    return notice if isinstance(notice, str) else None


ADDON = HookAddon(events=frozenset({"PostToolUse"}), handle=handle)
