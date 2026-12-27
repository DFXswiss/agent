"""The reads of the organization's skills on ``api.sock`` (ADR-433 section 4; ``skills.py``, the tool ``read_skill``).

* op ``skill.read {session_id, skill?, path?, offset, files_offset?} -> {result} | {refused}``: from the set installed
  at this start of the session, without the runner or the hub. Without ``skill`` the names and descriptions
  (``skills.listing``), with it a page of its ``SKILL.md`` or of the file ``path`` (``skills.page``), with
  ``files_offset`` the next of its file paths (``skills.paths``). ``refused`` is ``not_found`` for a skill or path the
  set does not have; it names no path of the machine. Every answered read is journaled as ``platform.read {tool,
  result_count}`` - the number of skills or paths listed, or 1 for a page - and never the skill, the path or the text.
"""

from __future__ import annotations

from typing import Any, TypeGuard

from agent_guest import sessions, skills
from agent_guest.control import ControlContext
from agent_guest.state import StateError

READ = "platform.read"
TOOL = "read_skill"


def _text(value: object) -> bool:
    return value is None or isinstance(value, str)


def _count(value: object) -> TypeGuard[int]:
    return type(value) is int and value >= 0


def read(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id, offset, files_offset = args.get("session_id"), args.get("offset"), args.get("files_offset")
    skill, path = args.get("skill"), args.get("path")
    if set(args) != {"session_id", "skill", "path", "offset", "files_offset"} or not isinstance(session_id, str):
        raise StateError("request_invalid")
    if not _text(skill) or not _text(path) or not _count(offset) or not (files_offset is None or _count(files_offset)):
        raise StateError("request_invalid")
    if context.state.session(session_id) is None:
        raise StateError("not_found")
    base = sessions.paths_of(context).session_dir(session_id)
    try:
        if skill is None:
            result = skills.listing(base, offset)
            count = len(result["skills"])
        elif files_offset is not None:
            result = skills.paths(base, skill, files_offset)
            count = len(result["files"])
        else:
            result = skills.page(base, skill, skills.SKILL_FILE if path is None else path, offset)
            count = 1
    except skills.Unknown:
        return {"refused": "not_found"}
    with context.journal.transaction() as db:
        context.journal.insert(db, READ, {"tool": TOOL, "result_count": count}, session_id)
    return {"result": result}


API_OPS = {"skill.read": read}
