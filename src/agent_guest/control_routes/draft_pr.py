"""The api.sock ops of the draft pull request before the code (``draftpr.py``; contracts/changes/DRAFT-PR.md).

* op ``draft_pr.observe {session_id, path: string | null}`` -> ``{notice: string | null}`` - the PostToolUse addon
  ``hook_addons/draft_pr.py``: the written path of a file tool (null for a ``request_operation`` call) and the notice
  for that hook answer
* op ``draft_pr.event {session_id, kind: "commit" | "opened", repo}`` -> ``{}`` - the tool ``request_operation`` after
  an accepted ``github.commit`` / ``github.push`` or an opened pull request

Unknown sessions answer ``not_found``, malformed arguments ``request_invalid``.
"""

from __future__ import annotations

from typing import Any

from agent_guest import draftpr
from agent_guest.control import ControlContext
from agent_guest.state import StateError

MAX_TEXT = 4096
KINDS = frozenset({draftpr.COMMIT, draftpr.OPENED})


def _text(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_TEXT


def observe(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path")
    if set(args) != {"session_id", "path"} or not _text(args["session_id"]) or not (path is None or _text(path)):
        raise StateError("request_invalid")
    return {"notice": draftpr.observe(context, args["session_id"], path)}


def event(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    fields = {"session_id", "kind", "repo"}
    if set(args) != fields or not _text(args["kind"]) or args["kind"] not in KINDS:
        raise StateError("request_invalid")
    if not _text(args["session_id"]) or not _text(args["repo"]):
        raise StateError("request_invalid")
    draftpr.event(context, args["session_id"], args["kind"], args["repo"])
    return {}


API_OPS = {"draft_pr.observe": observe, "draft_pr.event": event}
