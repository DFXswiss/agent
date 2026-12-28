"""What the check rows of a head do not say themselves, kept with its facts under `KEY` for the tree of the merge
conditions (`agent_hub.mergepolicy.tree`); no part of auto-merge's facts key or decision (`hubfacts.facts_of`).

- `not_started`: the checks the trusted lifecycle requires that have no run yet, as `[name, waits]`: `waits` true while
  a run of their workflow is going and has not reached them. A required workflow without named checks stands under its
  file name.
- `helpers`: the names of the check runs that are no check of the head: those of a workflow the lifecycle ignores (the
  cancellers of ADR-957 among them) and the placeholders of a matrix that never expanded. A name another run carries as
  well stays a check.
- `time_limit`: GitHub's IDs of the check runs the time limit of their job stopped. GitHub concludes such a run like one
  a person cancelled; only its annotation says why (`agent_hub.coordinator.checks.time_limited`).
- `ignores`: the rows of the list of test runs the pull request ignores and may not, as `[row, reason]`
  (`agent_hub.automerge.ignores`, ADR-3374); only there when it ignores one longer than `develop` does. `light` beside
  it is what the light checks alone say, without that verdict (`ignores.LIGHT_KEY`).
- `notice` (`NOTICE`): the control check the hub judged itself and that did not pass, as `[[name, reason]]`
  (`agent_hub.automerge.rules.database_notice`, ADR-3826); only there when it did not pass. `light` beside it is what
  the light checks alone say, without that judgement.

It holds names and IDs of checks, which `hub.core_check` keeps as well, and names of rows of a list the hub keeps
(E-67).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from agent_hub.automerge.rules import checks

KEY = "check_details"
NOTICE = "notice"
"""The key of the control check the hub judged and that did not pass (module docstring)."""
HELPERS = 100
"""The most names of helper jobs one head keeps."""


def not_started(
    config: Mapping[str, Any],
    workflows: Sequence[str],
    workflow_runs: Sequence[Mapping[str, Any]],
    runs: Sequence[Mapping[str, Any]],
    statuses: Sequence[Mapping[str, Any]],
) -> list[list[str | bool]]:
    """The required checks without any run (module docstring)."""
    lifecycle = config.get("lifecycle")
    required = lifecycle.get("required_checks", {}) if isinstance(lifecycle, Mapping) else {}
    found: list[list[str | bool]] = []
    for path in workflows:
        own = [run for run in workflow_runs if run["path"] == path]
        going = any(run["status"] != "completed" for run in own)
        names = required.get(path, [])
        for name in names:
            ran = any(checks.check_matches(run["name"], name) and not checks.placeholder(run) for run in runs)
            if not ran and not any(checks.check_matches(status["context"], name) for status in statuses):
                found.append([name, going])
        if not names and not own:
            found.append([path.rsplit("/", 1)[-1], False])
    return found


def helpers(runs: Sequence[Mapping[str, Any]], ignored: Collection[int]) -> list[str]:
    """The names that only helper jobs carry (module docstring)."""

    def helper(run: Mapping[str, Any]) -> bool:
        return checks.placeholder(run) or (run["suite"] is not None and run["suite"] in ignored)

    return sorted({run["name"] for run in runs if helper(run)} - {run["name"] for run in runs if not helper(run)})[
        :HELPERS
    ]
