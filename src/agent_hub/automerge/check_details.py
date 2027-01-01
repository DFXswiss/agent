"""What the check rows of a head do not say themselves, kept with its facts under `KEY` for the tree of the merge
conditions (`agent_hub.mergepolicy.tree`); no part of auto-merge's facts key or decision (`hubfacts.facts_of`).

- `not_started`: the checks the trusted lifecycle requires that have no run yet, as `[name, waits]`: `waits` true while
  a run of their workflow is going and has not reached them. A required workflow without named checks stands under its
  file name.
- `helpers`: the names of the check runs that are no check of the head: those of a workflow the lifecycle ignores (the
  cancellers of ADR-957 among them), those of a skipped run of a workflow the base deleted (`hubfacts._left_out`) and
  the placeholders of a matrix that never expanded. A name another run carries as well stays a check.
- `time_limit`: GitHub's IDs of the check runs the time limit of their job stopped. GitHub concludes such a run like one
  a person cancelled; only its annotation says why (`agent_hub.coordinator.checks.ended_outside`).
- `runner`: GitHub's IDs of the check runs a proven failure of their runner or of GitHub ended (the same function, only
  there when there is one). The flow starts such a head once more (`agent_hub.prflow.facts.time_limited`).
- `ignores` (`HELD`): what the hub judged itself and holds the head, as `[name, reason]`: the rows of the list of test
  runs the pull request ignores and may not (`agent_hub.automerge.ignores`, ADR-3374; only there when it ignores one
  longer than `develop` does), and, by a reason of `HUB_REASONS` (ADR-3826), the control check the hub judged and that
  did not pass (`agent_hub.automerge.rules.database_notice`) and the aggregate status of the platform's light checks
  that does not count (`agent_hub.automerge.hubfacts`, "Light checks the platform runs"). `light` beside it is what the
  light checks alone say, without these verdicts (`ignores.LIGHT_KEY`). The tree of the merge conditions shows each
  entry where it shows the rows (`agent_hub.mergepolicy.tree.Tree.ignores`), so its request computes nothing for them.

It holds names and IDs of checks, which `hub.core_check` keeps as well, and names of rows of a list the hub keeps
(E-67).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from agent_hub.automerge.rules import checks, database_notice

KEY = "check_details"
HELD = "ignores"
"""The key of what the hub judged itself and holds the head (module docstring; `agent_hub.automerge.ignores.KEY`)."""
NOTICE_MISSING = database_notice.MISSING
"""A control check the hub judged did not pass: the text lacks the line it asks for."""
AGGREGATE_FOREIGN = "aggregate_foreign"
"""The aggregate status of the light checks stands on the head, but none of the CI controller's account."""
AGGREGATE_EARLIER = "aggregate_earlier"
"""The CI controller's newest aggregate status of the head judged another definition of the checks than the base's
current one (or names none): the controller checks the head again under the current one."""
AGGREGATE_UNREAD = "aggregate_unread"
"""The account of the CI controller, the base's definition of the checks or the statuses of the head did not read."""
HUB_REASONS = frozenset({NOTICE_MISSING, AGGREGATE_FOREIGN, AGGREGATE_EARLIER, AGGREGATE_UNREAD})
"""The reasons of `HELD` that are no row of the list of test runs (module docstring)."""
HELPERS = 100
"""The most names of helper jobs one head keeps."""


def hold(details: dict[str, Any], name: str, reason: str) -> None:
    """Keep under `HELD` that the hub holds the head for `name` with one of `HUB_REASONS`."""
    details.setdefault(HELD, []).append([name, reason])


def held(details: object, reason: str) -> bool:
    """Whether `details` (a kept value of `KEY`) hold the head for `reason`."""
    found = details.get(HELD) if isinstance(details, Mapping) else None
    pairs = found if isinstance(found, list) else ()
    return any(isinstance(one, list) and len(one) == 2 and one[1] == reason for one in pairs)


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
