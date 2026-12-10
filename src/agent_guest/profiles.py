"""The rights profile of a session in the guest (ADR-094 section 3; ``sessions-create`` ``profile``).

The runner sends the session's effective profile ``{name, operations, reads}`` with ``POST /v1/sessions`` (null or
absent: no profile, every right). The guest is the third of three checks (hub, runner, guest) and never the only one:

* ``disallowed_tools(profile)``: the tools the agent is not offered at all (``--disallowedTools``): the work VM tools
  without ``workvm.request`` and the browser tools without ``browser.open`` among the allowed types, and the model's
  own ``WebSearch`` for the profile ``analysis`` (ADR-097 section 2: it holds metadata of several workgroups and needs
  no outside source); for the profile ``orchestrator`` (ADR-320 section 3, ADR-912) also every file tool that writes,
  ``AskUserQuestion`` and every platform tool but its reads of tasks, its read-only lookups and the browser tools that
  open and read a page (``ORCHESTRATOR_TOOLS``) - it works through the tools of its MCP server ``orchestrator`` and
  looks things up read only (the PreToolUse policy denies ``Write`` and ``Edit`` of such a session with its own
  sentence, ``writes_files``). The PreToolUse hook denies every tool listed here, not only the file-writing ones
  (``control_routes/hooks.py``);
* ``refusal(profile, op_type)``: the local error of an operation the profile does not allow (``rights_denied``); the
  control process marks such a request ``local_check: "rejected"`` when it records it (``control_routes/pending.py``),
  so the runner registers it as rejected and never executes it.

Pure module: no clock, no files.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_guest.policy import PLATFORM_PREFIX, PLATFORM_TOOLS, WEB_SEARCH_TOOL

TOOL_TYPES: Mapping[str, str] = {"workvm_": "workvm.request", "browser_": "browser.open", "dfx_debug": "dfx.debug"}
"""Name prefixes of the platform tools that stand for an operation type (`contracts/ops/classes.json` `tools`)."""
ORCHESTRATOR = "orchestrator"
"""The profile of the hosted orchestrator (ADR-320 section 3, the owner's decision of 2026-12-01): it captures tasks and
manages other sessions through the tools of its MCP server ``orchestrator`` and does no work itself; since ADR-912 (the
owner's decision of 2026-12-10) it may look up code and web pages itself, read only."""
NO_WEB_SEARCH = frozenset({"analysis"})
"""Profiles whose sessions are not offered the model's own web search (ADR-097 section 2). The orchestrator keeps it
since ADR-912 (where its model access offers it)."""
FILE_WRITE_TOOLS = ("Edit", "NotebookEdit", "Write")
"""Claude Code's tools that write files: never offered to a session with the profile ``orchestrator``."""
ORCHESTRATOR_WITHHELD = ("AskUserQuestion", "Edit", "NotebookEdit", "Write")
"""Claude Code's own tools the orchestrator is not offered: no file is written, and a question to the user is asked in
its own chat, never as the operation ``human.question`` (ADR-320 section 3). ``Read``, ``Glob`` and ``Grep`` stay: it
reads a repository it checked out into its own workspace (ADR-912), within the workspace like every session."""
ORCHESTRATOR_READS = frozenset({"get_context", "get_notifications", "get_task", "get_task_messages", "list_tasks"})
"""The platform tools the orchestrator keeps for its own work: reading the state and messages of tasks."""
ORCHESTRATOR_LOOKUPS = frozenset({"get_operation", "list_operations", "request_operation"})
"""The platform tools of its read-only lookups (ADR-912): requesting one of the types its profile allows (the GitHub
reads, ``github.checkout``, ``browser.open``, ``browser.close``; every other type is refused by hub, runner and guest)
and reading their results."""
ORCHESTRATOR_BROWSER_READS = frozenset(
    {"browser_navigate", "browser_screenshot", "browser_scroll", "browser_snapshot", "browser_tabs", "browser_wait"}
)
"""The platform browser tools it keeps (ADR-912): open a page and read it. Click, hover, type, select, press, evaluate,
upload, download and dialog stay withheld (the runner's copy ``agent_runner.profiles.model.ORCHESTRATOR_BROWSER_READS``
refuses them as well; a test holds both equal)."""
ORCHESTRATOR_TOOLS = ORCHESTRATOR_READS | ORCHESTRATOR_LOOKUPS | ORCHESTRATOR_BROWSER_READS
"""Every platform tool the orchestrator is offered; every other one is withheld."""


def writes_files(profile: Mapping[str, Any] | None) -> bool:
    """Whether the session may write files in its workspace (every profile but ``orchestrator``)."""
    return profile is None or profile.get("name") != ORCHESTRATOR


def operations(profile: Mapping[str, Any] | None) -> frozenset[str] | None:
    """The allowed operation types, None without a profile."""
    if profile is None:
        return None
    return frozenset(str(item) for item in profile.get("operations", ()))


def disallowed_tools(profile: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The tools the session is not offered (module docstring), sorted."""
    allowed = operations(profile)
    if allowed is None:
        return ()
    hidden = {
        PLATFORM_PREFIX + tool
        for tool in PLATFORM_TOOLS
        for prefix, op_type in TOOL_TYPES.items()
        if tool.startswith(prefix) and op_type not in allowed
    }
    if profile is not None and profile.get("name") in NO_WEB_SEARCH:
        hidden.add(WEB_SEARCH_TOOL)
    if not writes_files(profile):
        hidden.update(ORCHESTRATOR_WITHHELD)
        hidden.update(PLATFORM_PREFIX + tool for tool in PLATFORM_TOOLS if tool not in ORCHESTRATOR_TOOLS)
    return tuple(sorted(hidden))


def refusal(profile: Mapping[str, Any] | None, op_type: object) -> dict[str, Any] | None:
    """The local error of an operation type the profile does not allow, None when it is allowed."""
    allowed = operations(profile)
    if allowed is None or op_type in allowed:
        return None
    name = profile.get("name") if profile is not None else None
    return {
        "code": "rights_denied",
        "message": f"This session works with the rights profile {name}, which does not allow this operation type.",
    }
