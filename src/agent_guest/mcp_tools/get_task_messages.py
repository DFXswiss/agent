"""MCP tool ``get_task_messages`` (03-api.md §8.1, read scope ADR-089).

A read tool: forwarded to the runner as ``platform.query`` (answered by RUN-08 from its local state) with the handler
limit of 10 s; the runner checks at call time that the read stays in the session's own workgroup and the organization
level, whoever instructs it (ADR-636).
"""

from __future__ import annotations

from agent_guest.mcp_tools._forward import read_tool

TOOL = read_tool(
    "get_task_messages",
    "Return the chat messages (prompts and outputs) of a task of this session's workgroup (a session reads no other "
    "workgroup), in order; page with after.",
)
