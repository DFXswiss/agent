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
- `passed`: the workflows that passed on the head, by their path, only there beside a run of `time_limit` or `runner`:
  the newest run of the head that was not skipped succeeded, and none of its check runs is such an ended one. Where no
  order tells which run is the newest, each that may be it has to (`checks.latest`), here and below. That start leaves
  them out (`agent_hub.prflow.live._kept_going`).
- `running`: the workflows that still run on the head, by their path, under the same condition: that newest run, or
  one that may be it, has not completed, and none of its own check runs is such an ended one, whatever became of
  another run that may be the newest. That start leaves them out as well; a run that lost a job cannot pass any more, so
  a workflow without any other that runs is started again at once. Only a known check suite ties an ended check run to
  a workflow run, here, above and below: one that names none stops no workflow.
- `first_loss`: true, and only there, when each workflow whose newest run with a job lost a check run that way, but
  those of `running` and `retried`, ran once on the head: none of them was started once more yet
  (`agent_hub.prflow.plan._restarted`). Each attempt of a run counts, but for its last one when that had no job
  (`_times`): a run that was skipped decides nothing beside one that was not, yet its earlier attempts count.
- `retried`: the other workflows that ran more than once on the head, counted in the same way, by their path, under the
  same condition: neither passed nor running, so each had its second run. An ended check run without a suite is tied to
  none of them, so `first_loss` cannot tell; the further start of the head leaves them out
  (`agent_hub.prflow.live._chosen`).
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
PASSED = "passed"
"""The key of the workflows that passed beside a run something outside the change ended (module docstring)."""
RUNNING = "running"
"""The key of the workflows that still run beside such a run (module docstring)."""
FIRST_LOSS = "first_loss"
"""The key that says that no workflow such an end stopped was started once more yet (module docstring)."""
RETRIED = "retried"
"""The key of the workflows that ran more than once beside such a run and ended without passing (module docstring)."""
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


def _times(runs: Sequence[Mapping[str, Any]]) -> int:
    """How often a workflow ran by its `runs` of the head: every attempt of a run counts, since GitHub keeps a re-run
    under the run it repeats, but for the last one of a run that ended without a job (`checks.without_job`): nothing
    ran. What became of an earlier attempt the list of runs does not say, so each of them counts. A run whose attempt
    did not read has one."""
    return sum((checks.github_id(run.get("attempt")) or 1) - checks.without_job(run) for run in runs)


def with_workflows(
    details: dict[str, Any], workflow_runs: Sequence[dict[str, Any]] | None, runs: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The `details` with `PASSED`, `RUNNING`, `FIRST_LOSS` and `RETRIED` where they belong (module docstring), by the
    workflow runs of the head alone (None: they did not read) and its check `runs`."""
    ended = {*details.get("time_limit", ()), *details.get("runner", ())}
    if not ended or workflow_runs is None:
        return details
    # without a suite nothing ties a check run to a workflow: two missing IDs are no match
    stopped = {run["suite"] for run in runs if run["id"] in ended and run["suite"] is not None}
    passed: list[str] = []
    running: list[str] = []
    retried: list[str] = []
    lost: list[int] = []  # of each workflow an end stopped, how often it ran (`_times`)
    for path in sorted({str(run["path"]) for run in workflow_runs if _times([run])}):
        own = [run for run in workflow_runs if run["path"] == path]
        # each one that may be the newest, as `checks.workflows_state` judges them
        last = checks.latest([run for run in own if not checks.skipped(run)] or own)
        if any(run["status"] != "completed" and run["suite"] not in stopped for run in last):
            running.append(path)  # also beside a stopped one: a start would run it twice
        elif any(run["suite"] in stopped for run in last):
            lost.append(_times(own))
        elif all(run["conclusion"] == "success" for run in last):
            passed.append(path)
        elif _times(own) > 1:
            retried.append(path)
        elif any(run["suite"] in stopped for run in own):
            lost.append(1)  # what came after its one lost run had no job, so nothing started it once more
    first = bool(lost) and set(lost) == {1}
    found: dict[str, Any] = {PASSED: passed, RUNNING: running, FIRST_LOSS: first, RETRIED: retried}
    return {**details, **{key: value for key, value in found.items() if value}}


def first_loss(kept: Mapping[str, Any]) -> bool:
    """Whether the kept facts of a head say `FIRST_LOSS`; false where they do not name it."""
    details = kept.get(KEY)
    return isinstance(details, Mapping) and details.get(FIRST_LOSS) is True


def helpers(runs: Sequence[Mapping[str, Any]], ignored: Collection[int]) -> list[str]:
    """The names that only helper jobs carry (module docstring)."""

    def helper(run: Mapping[str, Any]) -> bool:
        return checks.placeholder(run) or (run["suite"] is not None and run["suite"] in ignored)

    return sorted({run["name"] for run in runs if helper(run)} - {run["name"] for run in runs if not helper(run)})[
        :HELPERS
    ]
