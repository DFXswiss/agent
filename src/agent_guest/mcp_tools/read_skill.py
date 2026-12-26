"""MCP tool ``read_skill`` (03-api.md §8.1, ADR-433 section 4): the organization's skills of the session, on demand.

Answered by the guest itself, not forwarded: the control process reads the set it installed at this start of the
session (api.sock op ``skill.read``, ``control_routes/skills.py``) and journals the read without the skill's name. A
skill or path the set does not have is refused ``not_found`` with one and the same sentence, whatever was asked for,
also a name that is no valid text (a lone surrogate); a file that is not UTF-8 text and a ``path`` without a ``skill``
are ``params_invalid``. An unreachable control process is ``unavailable``.
"""

from __future__ import annotations

from typing import Any

from agent_guest.apisock import ApiSockError
from agent_guest.mcp import Tool, ToolCall, ToolError, ToolRefused
from agent_guest.mcp_tools import _forward

REFUSALS = {
    "not_found": (
        "not_found",
        "The organization's skills of this session have no such skill or file. Without arguments read_skill lists the"
        " skills; the answer for a skill names its files.",
    ),
    "not_text": ("params_invalid", "This file of the skill is not UTF-8 text and cannot be read."),
}
PATH_ALONE = "Name the skill the path belongs to."


def read_skill(call: ToolCall) -> Any:
    skill, path = call.arguments.get("skill"), call.arguments.get("path")
    if skill is None and path is not None:
        raise ToolRefused(message=PATH_ALONE)
    if not _forward.storable([skill, path]):  # api.sock cannot carry a lone surrogate, and no set has such a name
        raise ToolRefused(*REFUSALS["not_found"])
    args = {"session_id": call.session_id, "skill": skill, "path": path, "offset": call.arguments.get("offset", 0)}
    try:
        answer = call.control.call("skill.read", args)
    except ApiSockError:
        raise ToolError("unavailable", "The platform is not reachable right now. Try again later.") from None
    if "refused" in answer:
        raise ToolRefused(*REFUSALS[answer["refused"]])
    return answer["result"]


TOOL = Tool(
    name="read_skill",
    description="Read the skills of your organization, its rules and knowledge for a kind of work. Without arguments: "
    "the names and descriptions of the current skills. With skill: its SKILL.md, whose first page also names the "
    "skill's files; with path: that file of the skill. A long text comes in pages: while next_offset is not null, call "
    "again with it as offset.",
    handler=read_skill,
)
