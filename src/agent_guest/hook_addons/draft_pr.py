"""Hook addon: open the draft pull request before the code (``draftpr.py``; contracts/changes/DRAFT-PR.md).

For a decorated ``PostToolUse`` of a file tool (``Write``, ``Edit``, ``MultiEdit``: ``file_path``; ``NotebookEdit``:
``notebook_path``) the addon hands the written path to the control process (api.sock op ``draft_pr.observe``), and for
``mcp__platform__workvm_sync`` with ``direction`` ``from_vm`` or ``from_run`` a file below the directory it brought back
into the workspace (code made in a VM is a write as well; a directory above a checkout names no repository); for one
of ``mcp__platform__request_operation`` with the type ``github.commit`` it asks with ``path`` null for the notice the
tool left (an accepted commit with a change that was a first change; the tool knows the answer, the hook body does
not). Every other ``request_operation`` asks nothing, so a research task costs the control process nothing. The
text answered - the instruction to open the draft pull request now - becomes ``additionalContext``. It starts with the
session notice prefix (``contracts/mcp/objects.json#/$defs/session_notice``) and runs before ``notice`` and ``pings``
(module order), whose texts follow after a blank line. Every other tool, event or argument shape says nothing. A
failure of the op is counted by ``hooks.py`` as ``guest.error hook_handler_failed``; the hook decision is unchanged.
"""

from __future__ import annotations

from typing import Any

from agent_guest.hooks import HookAddon, HookCall
from agent_guest.server import ApiContext

FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
REQUEST_TOOL = "mcp__platform__request_operation"
COMMIT_TYPE = "github.commit"
SYNC_TOOL = "mcp__platform__workvm_sync"
SYNC_BACK = ("from_vm", "from_run")
"""The directions of ``workvm_sync`` that write into the workspace: from the work VM, from a test run (ADR-4574)."""
SYNCED = "*"
"""The file name ``written`` puts below a directory a ``workvm_sync`` brought back: it stands for its files, so a
directory at or below ``repos/<owner>/<name>`` names that repository (``draftpr.checkout_repo`` wants a file)."""
MAX_TEXT = 4096
NOTHING = object()
"""``written`` of a body that asks for nothing."""


def _path(value: Any, room: int = 0) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_TEXT - room and "\x00" not in value


def written(body: Any) -> object:
    """The ``draft_pr.observe`` ``path`` of a PostToolUse body: the written path of a file tool, a file below the
    directory a ``workvm_sync`` brought back, None for a ``github.commit`` request, ``NOTHING`` for anything else
    (module docstring)."""
    tool = body.get("tool_name")
    arguments = body.get("tool_input")
    if not isinstance(arguments, dict):
        return NOTHING
    if tool == REQUEST_TOOL:
        return None if arguments.get("type") == COMMIT_TYPE else NOTHING
    if tool == SYNC_TOOL:
        path = arguments.get("path")
        if arguments.get("direction") not in SYNC_BACK or not _path(path, len(SYNCED) + 1):
            return NOTHING
        return f"{str(path).rstrip('/')}/{SYNCED}"
    if tool not in FILE_TOOLS:
        return NOTHING
    path = arguments.get(FILE_TOOLS[tool])
    return path if _path(path) else NOTHING


def handle(context: ApiContext, call: HookCall) -> str | None:
    if not call.decorate or call.body is None:
        return None
    path = written(call.body)
    if path is NOTHING:
        return None
    notice = context.control.call("draft_pr.observe", {"session_id": call.session_id, "path": path})["notice"]
    return notice if isinstance(notice, str) else None


ADDON = HookAddon(events=frozenset({"PostToolUse"}), handle=handle)
