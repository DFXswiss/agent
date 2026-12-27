"""Hook addon: the session notice on the first decorated answer after a resume or restore (KOR-33, ADR-072 section 7).

Claude Code keeps the system prompt of a conversation in its transcript and ignores ``--append-system-prompt-file``
on ``--resume``, and 2.1.330 sends no ``SessionStart`` hook (ADR-029). What changed - the runner's sentence of a
restore (``restore.note``) or the guest's sentence of a resume - and the session facts the conversation does not know
yet therefore reach it through the hook path Claude Code does add to the conversation: for ``PreToolUse``,
``PostToolUse`` and an accepted ``UserPromptSubmit`` (``call.decorate``; normally the resumed prompt itself) the
addon asks the control process for the pending notice (api.sock op ``session.notice``), which is handed out once and
becomes ``additionalContext`` (``contracts/mcp/objects.json#/$defs/session_notice``). It also tells what changed in the
organization's skills (ADR-433 section 4). It is bounded (``harness.NOTICE_CHARS``) so that the texts of one answer
stay within the 10 000 characters Claude Code adds of a hook's context; a longer one goes on in the next answers. A
conversation that began under other session rules gets the current ones after it, one part per answer
(``rules_notice.py``, ADR-3132); ``call.told`` confirms that part once the answer was written, else it goes out again.
It runs before the ping addon (module order), so a ping notice follows it after a blank line. ``Stop`` is never listed
and a blocked prompt consumes nothing (GST-03: only consume what can be delivered). A failure of the op is counted by
``hooks.py`` as ``guest.error hook_handler_failed``; the notice then stays pending for the next answer.
"""

from __future__ import annotations

from functools import partial

from agent_guest.hooks import HookAddon, HookCall
from agent_guest.server import ApiContext

EVENTS = frozenset({"PreToolUse", "PostToolUse", "UserPromptSubmit"})
TOLD_SECONDS = 0.04
"""The most the confirmation may hold the connection after the answer; a part whose confirmation got lost goes out
once more."""


def handle(context: ApiContext, call: HookCall) -> str | None:
    if not call.decorate:
        return None
    found = context.control.call("session.notice", {"session_id": call.session_id})
    notice, mark = found["notice"], found.get("mark")
    if mark is not None:
        args = {"session_id": call.session_id, "mark": mark}
        call.told.append(partial(context.control.call, "session.notice_told", args, timeout=TOLD_SECONDS))
    return notice if isinstance(notice, str) else None


ADDON = HookAddon(events=EVENTS, handle=handle)
