"""The rights profile of a session in the guest (ADR-094 section 3; ``sessions-create`` ``profile``).

The runner sends the session's effective profile ``{name, operations, reads}`` with ``POST /v1/sessions`` (null or
absent: no profile, every right). The guest is the third of three checks (hub, runner, guest) and never the only one:

* ``disallowed_tools(profile)``: the tools the agent is not offered at all (``--disallowedTools``): the work VM tools
  without ``workvm.request`` and the browser tools without ``browser.open`` among the allowed types, and the model's
  own ``WebSearch`` for the profile ``analysis`` (ADR-097 section 2: it holds metadata of several workgroups and needs
  no outside source) and ``orchestrator`` (E-48: it only monitors and instructs), and Claude Code's file-writing tools
  for the profile ``orchestrator`` (ADR-111 section 3; the PreToolUse policy denies ``Write`` and ``Edit`` of such a
  session as well, ``writes_files``). The PreToolUse hook denies every tool listed here, not only the file-writing
  ones (``control_routes/hooks.py``);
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
NO_WEB_SEARCH = frozenset({"analysis", ORCHESTRATOR})
"""Profiles whose sessions are not offered the model's own web search (ADR-097 section 2; the orchestrator only
monitors and instructs other sessions, E-48)."""
"""The profile of the hosted orchestrator (ADR-111 section 3): it orchestrates and never changes a file itself."""
FILE_WRITE_TOOLS = ("Edit", "NotebookEdit", "Write")
"""Claude Code's tools that write files: never offered to a session with the profile ``orchestrator``."""


def writes_files(profile: Mapping[str, Any] | None) -> bool:
    """Whether the session may write files in its workspace (every profile but ``orchestrator``)."""
    return profile is None or profile.get("name") != ORCHESTRATOR


def withholdable(tool_name: str) -> bool:
    """Whether a profile can withhold the tool at all (`disallowed_tools`): the hook looks the profile up only then."""
    platform = tool_name.removeprefix(PLATFORM_PREFIX) if tool_name.startswith(PLATFORM_PREFIX) else None
    if platform is not None:
        return any(platform.startswith(prefix) for prefix in TOOL_TYPES)
    return tool_name == WEB_SEARCH_TOOL or tool_name in FILE_WRITE_TOOLS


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
