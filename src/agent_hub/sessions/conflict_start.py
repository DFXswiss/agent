"""The order `conflict_free_start` of the device state (ADR-2039, rule E-76).

While the switch `conflict_free_start` is on, the hub orders the executors of `github.create_pull_request` and
`github.create_branch` to refuse a head that does not merge into the current head of its base without conflicts, and it
names the working branch a new branch is checked against: `{"working_branches": [...]}`, the names in the hub's order,
the first that exists in the repository counts, `DEFAULT_BRANCH` the repository's default branch as the named last
resort (`order`, from the one constant `WORKING_BRANCHES`). The runner carries it out
(`agent_runner.github.start_conflicts`) and adds no name and no order of its own. Off, the field is null and both
executors write as before. A constant of the configuration: no statement reads it.
"""

from __future__ import annotations

from typing import Any

from agent_hub.features import CONFLICT_FREE_START

FIELD = "conflict_free_start"
WORKING_BRANCHES = ("develop",)
"""The working branch of a repository that has one of these names, in this order (CONTRIBUTING: "Branch from
develop")."""
DEFAULT_BRANCH = ":default"
"""The entry that names the repository's default branch, the last resort when no name of `WORKING_BRANCHES` exists (no
branch name holds a colon)."""


def order(features: Any) -> dict[str, list[str]] | None:
    """The field's value for the switches `features`: the order while `conflict_free_start` is on, else None."""
    if not features.enabled(CONFLICT_FREE_START):
        return None
    return {"working_branches": [*WORKING_BRANCHES, DEFAULT_BRANCH]}
