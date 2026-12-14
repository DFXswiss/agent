"""The closed lists of issue types (ADR-906 section 2; work package WM-03): the codes of the built-in types with their
levels, the icon codes a type takes and the colour names of an epic and of an own type.

A task's `issue_type` is one of `TYPES`: a built-in code, or `custom` with `type_id` naming an own type of the
organization (`hub.issue_type`), whose level is set when it is created. The level of a built-in type is fixed
(`BUILT_IN`). The icon codes are the hub's: the hub refuses any other code; the web client draws one icon per code
(work package WM-06), and a new code is added in both places in one pull request. The colour names are the eight of
the labels (ADR-455 section 3). The migration `20261212172315_issue_types` holds the same lists as its checks; a test
keeps them equal.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

EPIC, STANDARD, SUBTASK = "epic", "standard", "subtask"
LEVELS = (EPIC, STANDARD, SUBTASK)
"""The three levels, top first: a parent is exactly one level above its child."""
CUSTOM = "custom"
BUILT_IN: Mapping[str, str] = MappingProxyType(
    {"epic": EPIC, "story": STANDARD, "task": STANDARD, "bug": STANDARD, "subtask": SUBTASK}
)
"""The built-in types with their levels, in the order a topic without its own list offers them."""
TYPES = (*BUILT_IN, CUSTOM)
DEFAULT = "task"
"""The type of every task that names none (every existing task)."""
ICONS = (
    "epic",
    "story",
    "task",
    "bug",
    "subtask",
    "feature",
    "improvement",
    "spike",
    "research",
    "incident",
    "risk",
    "question",
    "chore",
    "test",
    "documentation",
    "design",
)
"""The icon codes a type takes; each built-in type has the icon of its own code."""
COLORS = ("gray", "red", "orange", "yellow", "green", "blue", "purple", "pink")


def above(level: str) -> str | None:
    """The level a parent of a task of `level` has; None for an epic, which has no parent."""
    index = LEVELS.index(level)
    return None if index == 0 else LEVELS[index - 1]
