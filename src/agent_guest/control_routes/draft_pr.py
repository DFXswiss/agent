"""The api.sock ops of the draft pull request before the code (``draftpr.py``; contracts/changes/DRAFT-PR.md).

* op ``draft_pr.observe {session_id, kind: "write", path}`` or ``{session_id, kind: "commit", repo, branch}`` ->
  ``{notice: string | null}`` - the PostToolUse addon ``hook_addons/draft_pr.py``
* op ``draft_pr.opened {session_id, repo, head}`` -> ``{}`` - the tool ``request_operation`` after a pull request
  of the task was opened

Unknown sessions answer ``not_found``, malformed arguments ``request_invalid``.
"""

from __future__ import annotations

from typing import Any

from agent_guest import draftpr
from agent_guest.control import ControlContext
from agent_guest.state import StateError

MAX_TEXT = 4096
FIELDS = {"write": {"session_id", "kind", "path"}, "commit": {"session_id", "kind", "repo", "branch"}}


def _texts(args: dict[str, Any], names: set[str]) -> bool:
    return all(isinstance(args[name], str) and 0 < len(args[name]) <= MAX_TEXT for name in names)


def observe(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    kind = args.get("kind")
    fields = FIELDS.get(kind) if isinstance(kind, str) else None
    if fields is None or set(args) != fields or not _texts(args, fields):
        raise StateError("request_invalid")
    return {"notice": draftpr.observe(context, args["session_id"], args)}


def opened(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    fields = {"session_id", "repo", "head"}
    if set(args) != fields or not _texts(args, fields):
        raise StateError("request_invalid")
    draftpr.opened(context, args["session_id"], args["repo"], args["head"])
    return {}


API_OPS = {"draft_pr.observe": observe, "draft_pr.opened": opened}
