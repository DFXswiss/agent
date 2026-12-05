"""MCP tool ``get_metrics`` (03-api.md §8.1, ADR-097 §3, read scope ADR-089).

A read tool: forwarded to the runner as ``platform.query`` with the handler limit of 10 s; the runner reads the hub's
device route of the workgroup and checks at call time that the read stays in the session's own workgroup and the
organization level, whoever instructs it (ADR-636; ``workgroup_id``: only the own workgroup).
"""

from __future__ import annotations

from agent_guest.mcp_tools._forward import read_tool

TOOL = read_tool(
    "get_metrics",
    "Return the monitoring series of one metric of a session, workgroup VM or work VM of this session's workgroup "
    "(workgroup_id: only this one; a session reads no other workgroup) for a period at a step in seconds, at most "
    "1000 points.",
)
