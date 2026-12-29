"""MCP tool ``list_workgroup_operations`` (03-api.md §8.1, ADR-097 §3, read scope ADR-089).

A read tool: forwarded to the runner as ``platform.query`` with the handler limit of 10 s; the runner reads the hub's
device route of the workgroup and checks at call time that the read stays in the session's own workgroup and the
organization level, whoever instructs it (ADR-636; ``workgroup_id``: only the own workgroup). ``list_operations`` stays
the read of this task.
"""

from __future__ import annotations

from agent_guest.mcp_tools._forward import read_tool

TOOL = read_tool(
    "list_workgroup_operations",
    "Return the operations of every task of this session's workgroup (workgroup_id: only this one), "
    "newest first, optionally filtered by period, type or state, or with group_by type their counts "
    "per type, state and error code instead; page with before. view refused_starts: why VM starts of "
    "the workgroup (work VMs, test.run) got no VM instead - the hub's last reason, the cores asked, "
    "need and free of disk and memory and all cores of the asking device; null where the hub kept nothing. "
    "view devices: which devices take its test VMs now and with how many cores. view goes without "
    "type, state and group_by.",
)
