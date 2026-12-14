"""Rights profiles as the runner reads them (ADR-094 sections 1-3; `contracts/common.json#/$defs/agent_profile`).

A profile is `{name, operations, reads}`: the operation types (and rights, ADR-912) a session may request or use and the
reach of its read tools (`task` ⊂ `workgroup` ⊂ `all`). None means no profile: every right (A1, E-11). The hub resolves
names and computes the effective profile of every session; the runner only reads them (`state.py`) and applies them.
From a hub that knows the runner announced `profile.tools` a profile also carries what the hub decided a device applies
beyond the types (`contracts/common.json#/$defs/device_agent_profile`, rule E-76, ADR-1012 section 2): `withheld_tools`
and `brief`, which the runner hands to a guest that knows them (`for_guest`), and `children_at_hub`. The runner never
decides anything by a profile's name:

- `allows(profile, op_type)`: may the session request the type (or use the right);
- `within(child, parent)`: a child's profile allows nothing its parent does not;
- `ceiling_at_hub(profile)`: the hub marked the profile `children_at_hub` (the computed `task_orchestrator`, ADR-1012
  section 2, whose children are bound by the task's ceiling without it): the hub decides a child profile it names,
  never `within`;
- `tool_type(tool)`: the operation type or right a platform MCP tool stands for (`contracts/ops/classes.json` `tools`:
  the browser tools that act in a page -> the right `browser.input`, every other `browser_*` -> `browser.open`,
  `workvm_*` -> `workvm.request`, `dfx_debug` -> `dfx.debug`), None for a read tool;
- `parse(value)`: a profile of the wire form (`ValueError` for anything else), None for null.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

REACHES = ("task", "workgroup", "all")
NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
TYPE_RE = re.compile(r"[a-z][a-z_]*(\.[a-z][a-z_]*)+")
BROWSER_INPUT = "browser.input"
RIGHTS = frozenset({BROWSER_INPUT})
"""The entries of a profile that are rights, no operation types (`contracts/ops/classes.json` `rights`, ADR-912)."""
TOOL_NAMES: Mapping[str, str] = dict.fromkeys(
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
)
"""The tools that stand for the right `browser.input` (`contracts/ops/classes.json` `tools`, ADR-912; a test
compares)."""
TOOL_PREFIXES: Mapping[str, str] = {"workvm_": "workvm.request", "browser_": "browser.open", "dfx_debug": "dfx.debug"}
REQUIRED = frozenset({"name", "operations", "reads"})
APPLIED = frozenset({"withheld_tools", "brief", "children_at_hub"})
"""The optional fields of `device_agent_profile`: what a device applies beyond the types (module docstring)."""
WITHHELD_TOOLS = frozenset({"Edit", "NotebookEdit", "Write"})
"""The tools `withheld_tools` may name (`contracts/common.json#/$defs/device_agent_profile`)."""
BRIEFS = frozenset({"orchestrator_session"})
"""The briefs `brief` may name (`contracts/common.json#/$defs/device_agent_profile`)."""


@dataclass(frozen=True)
class Profile:
    name: str
    operations: frozenset[str]
    reads: str
    withheld_tools: tuple[str, ...] = ()
    brief: str | None = None
    children_at_hub: bool = False

    def as_json(self) -> dict[str, Any]:
        """The profile as the hub sent it (the stored form)."""
        return {**self.for_guest(applied=True), **({"children_at_hub": True} if self.children_at_hub else {})}

    def for_guest(self, *, applied: bool) -> dict[str, Any]:
        """The `profile` of `POST /v1/sessions`: with `withheld_tools` and `brief` only for a guest that knows them
        (`applied`), never with `children_at_hub`, which only the runner reads."""
        found: dict[str, Any] = {"name": self.name, "operations": sorted(self.operations), "reads": self.reads}
        if applied and self.withheld_tools:
            found["withheld_tools"] = list(self.withheld_tools)
        if applied and self.brief is not None:
            found["brief"] = self.brief
        return found


def parse(value: object) -> Profile | None:
    """The profile of a wire value (module docstring)."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or not REQUIRED <= set(value) <= REQUIRED | APPLIED:
        raise ValueError("profile")
    name, operations, reads = value["name"], value["operations"], value["reads"]
    if not isinstance(name, str) or NAME_RE.fullmatch(name) is None or reads not in REACHES:
        raise ValueError("profile")
    if not isinstance(operations, list) or not all(_type(item) for item in operations):
        raise ValueError("profile")
    withheld, brief = value.get("withheld_tools", []), value.get("brief")
    if not isinstance(withheld, list) or not all(isinstance(item, str) and item in WITHHELD_TOOLS for item in withheld):
        raise ValueError("profile")
    if (brief is not None and brief not in BRIEFS) or value.get("children_at_hub", True) is not True:
        raise ValueError("profile")
    return Profile(
        name,
        frozenset(operations),
        str(reads),
        tuple(withheld),
        None if brief is None else str(brief),
        "children_at_hub" in value,
    )


def _type(item: object) -> bool:
    return isinstance(item, str) and TYPE_RE.fullmatch(item) is not None


def allows(profile: Profile | None, op_type: str) -> bool:
    return profile is None or op_type in profile.operations


def within(child: Profile, parent: Profile | None) -> bool:
    if parent is None:
        return True
    return child.operations <= parent.operations and REACHES.index(child.reads) <= REACHES.index(parent.reads)


def ceiling_at_hub(profile: Profile | None) -> bool:
    return profile is not None and profile.children_at_hub


def tool_type(tool: str) -> str | None:
    if tool in TOOL_NAMES:
        return TOOL_NAMES[tool]
    for prefix, op_type in TOOL_PREFIXES.items():
        if tool.startswith(prefix):
            return op_type
    return None


def reach(profile: Profile | None) -> str:
    return "all" if profile is None else profile.reads
