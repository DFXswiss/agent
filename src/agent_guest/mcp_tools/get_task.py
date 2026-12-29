"""MCP tool ``get_task`` (03-api.md §8.1, read scope ADR-089).

A read tool: forwarded to the runner as ``platform.query`` (answered by RUN-08 from its local state) with the handler
limit of 10 s; the runner checks that the task belongs to a workgroup the session may read (else ``not_found``). An
answer about another task than the one asked for is ``unavailable``.
"""

from __future__ import annotations

from typing import Any

from agent_guest.mcp import Tool, ToolCall
from agent_guest.mcp_tools import _forward


def get_task(call: ToolCall) -> Any:
    return _forward.checked_read(call, _forward.READ_WAIT_SECONDS, id=call.arguments["task_id"])


TOOL = Tool(
    name="get_task",
    description="Return a task of this session's workgroup (a session reads no other workgroup), with its sessions "
    "and operations; with ci true also the newest events of the platform's own CI checks of its pull requests (run, "
    "check, state, exit code, job and the last 8 KiB of the output of each red check, secrets masked), ci_check keeps "
    "one check, ci_run one run, ci_before reads older ones, and ci_log (a job_id of ci) "
    "returns the full log of that check page by page, from ci_log_offset on.",
    handler=get_task,
)
