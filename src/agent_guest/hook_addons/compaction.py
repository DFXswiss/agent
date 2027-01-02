"""Hook addon: ``PreCompact`` opens the session's compaction window, ``PostCompact`` closes it (``turns`` of
``control_routes``).

Claude Code sends ``PreCompact`` before it compacts a conversation - by itself (``trigger`` ``auto``: when a prompt
arrives with a conversation near the end of the context window, or after the provider refused a request as too long)
or for ``/compact`` - and waits for the answer, then sends its summary request; ``PostCompact`` follows a finished
compaction. While the window is open the gateway forwards a request that is not part of a confirmed turn with
``tool_choice`` ``none`` instead of refusing it, and passes its answer on only without a tool call
(``gateway.Gateway._gate``, ``gateway.Gateway._window_answer``), so the summary request goes out and its answer still
cannot make the agent act (ADR-064 section 1a). The addon calls the api.sock op ``turn.compaction`` and
returns no text; ``PostCompact`` also makes a conversation on an old system prompt get the current rules again
(ADR-3132). The answer to Claude Code stays ``{}``. A failure of the call is counted by ``hooks.py`` as
``guest.error hook_handler_failed``; the window then stays as it was (a compaction outside a turn is refused as before).
Only the first program has hooks: for a session of another one the op opens no window.
"""

from __future__ import annotations

from agent_guest.hooks import HookAddon, HookCall
from agent_guest.server import ApiContext

OPENS = "PreCompact"
CLOSES = "PostCompact"


def handle(context: ApiContext, call: HookCall) -> str | None:
    context.control.call("turn.compaction", {"session_id": call.session_id, "open": call.event == OPENS})
    return None


ADDON = HookAddon(events=frozenset({OPENS, CLOSES}), handle=handle)
