"""The reads of the organization's skills on ``api.sock`` (ADR-433 section 4; ``skills.py``, the tool ``read_skill``).

* op ``skill.read {session_id, skill?, path?, offset} -> {result} | {refused}``: from the set installed at this start of
  the session, without the runner or the hub. Without ``skill`` the names and descriptions (``skills.listing``), with it
  a page of its ``SKILL.md`` or of the file ``path`` (``skills.page``). ``refused`` is ``not_found`` for a skill or path
  the set does not have and ``not_text`` for a file that is not UTF-8; neither names a path of the machine.
  Every answered read is journaled as ``platform.read {tool, result_count}`` - the number of skills listed, or 1 for a
  page - and never the skill, the path or the text.
"""

from __future__ import annotations

from typing import Any

from agent_guest import sessions, skills
from agent_guest.control import ControlContext
from agent_guest.state import StateError

READ = "platform.read"
TOOL = "read_skill"


def _text(value: object) -> bool:
    return value is None or isinstance(value, str)


def read(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id, offset = args.get("session_id"), args.get("offset")
    skill, path = args.get("skill"), args.get("path")
    if set(args) != {"session_id", "skill", "path", "offset"} or not isinstance(session_id, str):
        raise StateError("request_invalid")
    if not _text(skill) or not _text(path) or type(offset) is not int or offset < 0:
        raise StateError("request_invalid")
    if context.state.session(session_id) is None:
        raise StateError("not_found")
    base = sessions.paths_of(context).session_dir(session_id)
    try:
        if skill is None:
            result = skills.listing(base, offset)
        else:
            result = skills.page(base, skill, skills.SKILL_FILE if path is None else path, offset)
    except skills.Unknown:
        return {"refused": "not_found"}
    except skills.NotText:
        return {"refused": "not_text"}
    count = len(result["skills"]) if skill is None else 1
    with context.journal.transaction() as db:
        context.journal.insert(db, READ, {"tool": TOOL, "result_count": count}, session_id)
    return {"result": result}


API_OPS = {"skill.read": read}
