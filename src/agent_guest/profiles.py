"""The rights profile of a session in the guest (ADR-094 section 3; ``sessions-create`` ``profile``).

The runner sends the session's effective profile ``{name, operations, reads}`` with ``POST /v1/sessions`` (null or
absent: no profile, every right), with the change ``ADR-1012-tools`` also what the hub decided the guest applies beyond
the types (``contracts/common.json#/$defs/device_agent_profile``, rule E-76): ``withheld_tools``, the agent's own tools
it neither offers nor allows, and ``brief``, the brief it gives a main session (``harness``). The guest applies them
without knowing the profile's name (the hub sends them for the main session of a task handled by an orchestrator
session, ADR-1012 section 2). The guest is the third of three checks (hub, runner, guest) and never the only one:

* ``disallowed_tools(profile)``: the tools the agent is not offered at all (``--disallowedTools``): the work VM tools
  without ``workvm.request``, the browser tools without ``browser.open`` and those that act in a page also without the
  right ``browser.input`` (ADR-912) among the allowed entries, the model's own ``WebSearch`` for the profile
  ``analysis`` (ADR-097 section 2: it holds metadata of several workgroups and needs no outside source), and every file
  tool that writes when ``withheld_tools`` names one (``withheld``, ``writes_files``; the contract allows only those
  three); for the profile ``orchestrator`` (ADR-320 section 3, ADR-912) also every file
  tool that writes, ``AskUserQuestion`` and every platform tool without a type of its own but its reads of tasks and
  its lookups (``ORCHESTRATOR_TOOLS``) - it works through the tools of its MCP server ``orchestrator`` and looks things
  up read only with what the hub's profile allows (the PreToolUse policy denies ``Write`` and ``Edit`` of such a
  session with its own sentence, ``writes_files``). A profile that withholds a file tool that writes writes no file in
  its workspace at all, so every file tool that writes is withheld with it. The PreToolUse hook
  denies every tool listed here, not only the file-writing ones (``control_routes/hooks.py``; a tool of
  ``withheld_tools`` by rule 2 like every withheld tool, ``Write`` and ``Edit`` of the hosted orchestrator with its own
  sentence, ``hosted``);
* ``refusal(profile, op_type)``: the local error of an operation the profile does not allow (``rights_denied``); the
  control process marks such a request ``local_check: "rejected"`` when it records it (``control_routes/pending.py``),
  so the runner registers it as rejected and never executes it.

Pure module: no clock, no files.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_guest.policy import PLATFORM_PREFIX, PLATFORM_TOOLS, WEB_SEARCH_TOOL

BROWSER_INPUT = "browser.input"
TOOL_TYPES: Mapping[str, str] = {
    "workvm_": "workvm.request",
    "browser_": "browser.open",
    "dfx_debug": "dfx.debug",
    **dict.fromkeys(
        (
            "browser_click",
            "browser_dialog",
            "browser_download",
            "browser_evaluate",
            "browser_hover",
            "browser_press",
            "browser_select",
            "browser_type",
            "browser_upload",
        ),
        BROWSER_INPUT,
    ),
}
"""Name prefixes of the platform tools that stand for an operation type or right (`contracts/ops/classes.json`
`tools`); a tool needs every entry it starts with, so the browser tools that act in a page need the right
`browser.input` next to `browser.open` (ADR-912)."""
ORCHESTRATOR = "orchestrator"
"""The profile of the hosted orchestrator (ADR-320 section 3): it captures tasks and manages other sessions through the
tools of its MCP server ``orchestrator`` and writes no code, documentation or review itself; it looks up code and web
pages read only (ADR-912) and coordinates pull requests and issues with the types of the hub's profile (ADR-2807)."""
NO_WEB_SEARCH = frozenset({"analysis"})
"""Profiles whose sessions are not offered the model's own web search (ADR-097 section 2). The orchestrator keeps it
since ADR-912 (where its model access offers it)."""
FILE_WRITE_TOOLS = ("Edit", "NotebookEdit", "Write")
"""Claude Code's tools that write files: never offered to a session that writes no file (``writes_files``)."""
ORCHESTRATOR_WITHHELD = ("AskUserQuestion", "Edit", "NotebookEdit", "Write")
"""Claude Code's own tools the orchestrator is not offered: no file is written, and a question to the user is asked in
its own chat, never as the operation ``human.question`` (ADR-320 section 3). ``Read``, ``Glob`` and ``Grep`` stay: it
reads a repository it checked out into its own workspace (ADR-912), within the workspace like every session."""
ORCHESTRATOR_READS = frozenset(
    {"get_context", "get_notifications", "get_reference", "get_task", "get_task_messages", "list_tasks", "read_skill"}
)
"""The platform tools the orchestrator keeps for its own work: reading its rules on demand (ADR-2944), the state and
messages of tasks and the organization's skills, which every session follows."""
ORCHESTRATOR_LOOKUPS = frozenset({"get_operation", "list_operations", "request_operation"})
"""The platform tools of its own operations - the read-only lookups (ADR-912) and the coordinating GitHub writes
(ADR-2807): requesting one of the types the hub's profile allows it and reading their results; every other type is
refused by hub, runner and guest."""
ORCHESTRATOR_TOOLS = ORCHESTRATOR_READS | ORCHESTRATOR_LOOKUPS
"""The platform tools without a type of their own the orchestrator is offered; every other one is withheld. The tools
that stand for a type or right (``TOOL_TYPES``: work VM, browser, ``dfx_debug``) follow the profile the hub sends, as
for every session: the browser tools that open and read a page with ``browser.open``, those that act in a page only
with ``browser.input``, which the built-in profile ``orchestrator`` does not have (ADR-912)."""


def _typed(tool: str) -> bool:
    return any(tool.startswith(prefix) for prefix in TOOL_TYPES)


def hosted(profile: Mapping[str, Any] | None) -> bool:
    """Whether the session is a hosted orchestrator of the user (the profile ``orchestrator``, ADR-320 section 3)."""
    return profile is not None and profile.get("name") == ORCHESTRATOR


def withheld(profile: Mapping[str, Any] | None) -> frozenset[str]:
    """The tools the hub withholds from the session (``withheld_tools``; none without a profile or the field)."""
    if profile is None:
        return frozenset()
    return frozenset(str(item) for item in profile.get("withheld_tools", ()))


def writes_files(profile: Mapping[str, Any] | None) -> bool:
    """Whether the session may write files in its workspace: not the hosted orchestrator, and no profile that withholds
    a file tool that writes (``withheld_tools``)."""
    return profile is None or not (hosted(profile) or withheld(profile) & set(FILE_WRITE_TOOLS))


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
        hidden.update(FILE_WRITE_TOOLS)
    if hosted(profile):
        hidden.update(ORCHESTRATOR_WITHHELD)
        hidden.update(
            PLATFORM_PREFIX + tool for tool in PLATFORM_TOOLS if not _typed(tool) and tool not in ORCHESTRATOR_TOOLS
        )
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
