"""MCP tool ``read_skill`` (03-api.md §8.1, ADR-433 section 4): the organization's skills of the session, on demand.

Answered by the guest itself, not forwarded: the control process reads the set it installed at this start of the
session (api.sock op ``skill.read``, ``control_routes/skills.py``) and journals the read without the skill's name. A
skill or path the set does not have is refused ``not_found`` with one and the same sentence, whatever was asked for,
also a name that is no valid text (a lone surrogate); arguments that do not go together (``PATH_ALONE``,
``FILES_OFFSET_ALONE``) are ``params_invalid``. An unreachable control process is ``unavailable``.
"""

from __future__ import annotations

from typing import Any

from agent_guest.apisock import ApiSockError
from agent_guest.mcp import Tool, ToolCall, ToolError, ToolRefused
from agent_guest.mcp_tools import _forward

NOT_FOUND = (
    "not_found",
    "The organization's skills of this session have no such skill or file. Without arguments read_skill lists the"
    " skills; the answer for a skill names its files.",
)
PATH_ALONE = "Name the skill the path belongs to."
FILES_OFFSET_ALONE = "files_offset goes with skill alone: it lists more files of that skill."


def read_skill(call: ToolCall) -> Any:
    given = call.arguments
    skill, path, files_offset = given.get("skill"), given.get("path"), given.get("files_offset")
    if files_offset is not None and (skill is None or path is not None or "offset" in given):
        raise ToolRefused(message=FILES_OFFSET_ALONE)
    if skill is None and path is not None:
        raise ToolRefused(message=PATH_ALONE)
    if not _forward.storable([skill, path]):  # api.sock cannot carry a lone surrogate, and no set has such a name
        raise ToolRefused(*NOT_FOUND)
    args = {
        "session_id": call.session_id,
        "skill": skill,
        "path": path,
        "offset": given.get("offset", 0),
        "files_offset": files_offset,
    }
    try:
        answer = call.control.call("skill.read", args)
    except ApiSockError:
        raise ToolError("unavailable", "The platform is not reachable right now. Try again later.") from None
    if "refused" in answer:
        raise ToolRefused(*NOT_FOUND)
    return answer["result"]


TOOL = Tool(
    name="read_skill",
    description="Read the skills of your organization, its rules and knowledge for a kind of work. Without arguments: "
    "the names and descriptions of the current skills. With skill: its SKILL.md, whose first page also names the "
    "skill's files; with path: that file of the skill. A long text comes in pages: while next_offset is not null, call "
    "again with it as offset. While next_files_offset is not null, the skill has more files: call with skill and it as "
    "files_offset. A file that is not UTF-8 text comes with encoding base64, its offsets counting bytes.",
    handler=read_skill,
)
