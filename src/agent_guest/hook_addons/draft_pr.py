"""Hook addon: open the draft pull request before the code (``draftpr.py``; contracts/changes/DRAFT-PR.md).

For a decorated ``PostToolUse`` of a file tool (``Write``, ``Edit``, ``MultiEdit``: ``file_path``; ``NotebookEdit``:
``notebook_path``) or of ``mcp__platform__request_operation`` with the type ``github.commit`` or ``github.push`` (its
``repo`` and ``branch``), the addon hands the change to the control process (api.sock op ``draft_pr.observe``); the
text it answers - the instruction to open the draft pull request now, or that the task is now flagged - becomes
``additionalContext``. It starts with the session notice prefix (``contracts/mcp/objects.json#/$defs/session_notice``)
and runs before ``notice`` and ``pings`` (module order), whose texts follow after a blank line. Every other tool,
event or argument shape says nothing. A failure of the op is counted by ``hooks.py`` as ``guest.error
hook_handler_failed``; the hook decision is unchanged.
"""

from __future__ import annotations

from typing import Any, TypeGuard

from agent_guest.hooks import HookAddon, HookCall
from agent_guest.server import ApiContext

FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
REQUEST_TOOL = "mcp__platform__request_operation"
COMMIT_TYPES = frozenset({"github.commit", "github.push"})
MAX_TEXT = 4096


def _text(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and 0 < len(value) <= MAX_TEXT and "\x00" not in value


def change(body: Any) -> dict[str, str] | None:
    """The ``draft_pr.observe`` arguments of a PostToolUse body (module docstring), None when it changes nothing."""
    tool = body.get("tool_name")
    arguments = body.get("tool_input")
    if not isinstance(arguments, dict):
        return None
    if tool in FILE_TOOLS:
        path = arguments.get(FILE_TOOLS[tool])
        return {"kind": "write", "path": path} if _text(path) else None
    params = arguments.get("params")
    if tool != REQUEST_TOOL or arguments.get("type") not in COMMIT_TYPES or not isinstance(params, dict):
        return None
    repo, branch = params.get("repo"), params.get("branch")
    return {"kind": "commit", "repo": repo, "branch": branch} if _text(repo) and _text(branch) else None


def handle(context: ApiContext, call: HookCall) -> str | None:
    if not call.decorate or call.body is None:
        return None
    found = change(call.body)
    if found is None:
        return None
    notice = context.control.call("draft_pr.observe", {"session_id": call.session_id, **found})["notice"]
    return notice if isinstance(notice, str) else None


ADDON = HookAddon(events=frozenset({"PostToolUse"}), handle=handle)
