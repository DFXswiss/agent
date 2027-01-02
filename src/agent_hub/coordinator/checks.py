"""The triage of the red checks of a head (ADR-1467): what the hub's build of auto-merge's facts adds for the pull
request of a task in the working mode `coordinator` (`hubfacts.build` with `triage`), so the coordinator neither wakes
the model for a failure that is no failure of the head nor before a red run was re-run once; and, while the switch
`hub_pr_orchestration` is on, for every other pull request too, whose red runs the hub's planner re-runs only on it
(`prflow.facts`).

- **Kind of a failed run** (`kind_of`): the hub reads the annotations of every failed check run of the head, at most
  `READS` of them per build (`GET /repos/{repo}/check-runs/{id}/annotations`, a conditional read of the reader's App;
  annotations are GitHub's, the hub keeps only the kind). A run whose first step says that the branch moved after the
  gate's check from an older head `<old>` to this head is `stale`: the CI gate of ADR-902 dispatched it for `<old>`, and
  it failed on purpose on the commit the branch had moved to, before any checkout. The core repositories word it in
  two forms (`MOVED`, compared without case): "the branch moved after the gate's check (<old> -> <head>)" under the
  title `ci after review 1` (DFXswiss/agent: `.github/workflows/platform-pr-check.yml`, `platform-static.yml`) and
  "The branch moved after the gate's check (dispatched for <old>, the branch is at <head>)" without a title
  (DFXswiss/app: `.github/workflows/pr.yml`). Another failure of the gate's first step or of the hold of ADR-692 - the
  titles `ci after review 1` and `review 1`, or a text of `GATE_TEXT` under any title - is `gate`: it is never re-run.
  A run whose annotations do not read, one beyond `READS`, and one that somebody or a newer run cancelled
  (`BY_SOMEBODY`) is `unread`, and so is one that would be `plain` while its annotations fill the one page the hub reads
  (`full`): what it does not see may say that the run is never to be re-run. Every other failed run is `plain`.
- **Red** (`red`): auto-merge's `red_checks` over the check runs and statuses of the head and of GitHub's merge commit,
  with the `stale` runs of the head left out.
- **Checks** (`checks`): auto-merge's `checks` fact over the same lists without the `stale` runs; `build` sets it to
  `failure` where auto-merge's gate rules hold the head (`gate_passes`, `light_passes`), as it does for `checks`.
- **Re-run** (`rerun`): the GitHub Actions runs to re-run once before the coordinator wakes the model, as
  `[[run id, attempt], ...]`, only when every red check left is a `plain` check run of the head whose workflow run of
  the head (`GET /repos/{repo}/actions/runs?head_sha=`, by its check suite) has finished below its third attempt (the
  bound of ADR-692: a run at its third attempt is left failed); a red status, a red run of the merge commit, a `gate`
  or `unread` run, or a run without its workflow run leaves it empty - the model has to look at it anyway. So does a
  value out of form (`checks.github_id`): the ID or the check suite of a red check run, the ID or the attempt of its
  workflow run, or the check suite of any workflow run of the head, which may be a second run of any suite.
- **Going** (`going`): true when the red runs would be re-run but a workflow run of them is still going - a job failed
  early while other jobs of its workflow run (DFXswiss/app's light workflow has several), or the build came between the
  end of the check run and the end of its workflow run. ADR-692 never re-runs a run still going, so `rerun` stays empty
  and the coordinator reads the head as pending (`store.checks_of`): it waits, at most `CHECKS_WAIT`, and orders the
  re-run once the run has finished.
- **Attempts** (`attempts`): the newest attempt of every workflow run of a red head, in the form of `rerun`, also where
  `rerun` is empty because something else is red as well: they say whether a run was re-run already, so a job lost with
  its session never starts it a further time (ADR-4700, `machine._rerun_over`). Not there while nothing is red, and
  while the workflow runs do not read.
- **Stale** (`stale`): the number of `stale` runs left out, for the measurement of ADR-1467.

A read that fails for any cause but the budget gives the fail-safe value (`unread`, no re-run): the coordinator then
wakes the model as before. A failure of the budget is raised (`rules.read.HOLDING`), as every read of the build does.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub.automerge.rules import checks
from agent_hub.automerge.rules.read import is_holding
from agent_hub.pulls.github_app import GitHubAppError

READS = 10
"""The annotation reads of one build at most: more failed runs of one head are `unread`."""
ANNOTATIONS = 50
"""The annotations of one check run the hub reads: one page (`annotations_of`, `full`)."""
MAX_ATTEMPT = 3
"""ADR-692: a run at its third attempt is left failed, so a check that keeps failing cannot loop."""
WORKFLOW_PAGES = 10
STALE, GATE, PLAIN, UNREAD = "stale", "gate", "plain", "unread"
GATE_TITLE = "ci after review 1"
"""The title of the error of the first step of the light workflows of ADR-902."""
HOLD_TITLE = "review 1"
"""The title of the error of the hold of ADR-692 (`scripts/review_hold.py`)."""
MOVED = re.compile(
    r"the branch moved after the gate's check \((?:dispatched for )?([0-9a-f]{40})(?: -> |, the branch is at )"
    r"([0-9a-f]{40})\)",
    re.IGNORECASE,
)
"""The gate's first step when the branch moved from the head it checked (group 1) to another commit (group 2), in the
words of DFXswiss/agent and of DFXswiss/app (module docstring)."""
GATE_TEXT = re.compile(
    r"the branch moved after the gate's check|not a release pull request|light checks start only after review 1",
    re.IGNORECASE,
)
"""The other texts of the gate's first step, which DFXswiss/app writes without a title."""


def failed(run: Mapping[str, Any]) -> bool:
    """A check run that finished with a conclusion auto-merge counts as red (`checks.checks_state`)."""
    return run.get("status") == "completed" and run.get("conclusion") not in checks.GOOD_CONCLUSIONS


def kind_of(annotations: object, head: str) -> str:
    """The kind of a failed run of `head` by its annotations (module docstring); `unread` for a list out of form, and in
    place of `plain` for a run somebody or a newer run cancelled (`BY_SOMEBODY`): no re-run undoes that."""
    if not isinstance(annotations, list):
        return UNREAD
    kind, otherwise = PLAIN, PLAIN
    for item in annotations:
        if not isinstance(item, dict):
            continue
        title, message = item.get("title"), item.get("message")
        text = message if isinstance(message, str) else ""
        moved = MOVED.search(text)
        if moved is not None and moved.group(2).lower() == head.lower() != moved.group(1).lower():
            return STALE
        if title in (GATE_TITLE, HOLD_TITLE) or GATE_TEXT.search(text) is not None:
            kind = GATE
        if BY_SOMEBODY.search(text) is not None:
            otherwise = UNREAD
    return otherwise if kind == PLAIN else kind


async def annotations_of(read: Any, repo: str, ident: int) -> object:
    """The first `ANNOTATIONS` annotations of a check run that ended, None when they do not read;
    `automerge.heavyrows` asks the same."""
    try:
        return await read.get(f"/repos/{repo}/check-runs/{ident}/annotations", {"per_page": ANNOTATIONS})
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None


def full(annotations: object) -> bool:
    """The annotations fill the page the hub reads, so there may be more: they prove what they say, never that nothing
    else was said, and no retry starts by itself on them."""
    return isinstance(annotations, list) and len(annotations) >= ANNOTATIONS


def _retry_kind(annotations: object, head: str) -> str:
    """`kind_of`, but `unread` in place of `plain` for a full page (`full`): only a `plain` run is re-run."""
    kind = kind_of(annotations, head)
    return UNREAD if kind == PLAIN and full(annotations) else kind


async def kinds(
    read: Any, repo: str, head: str, runs: Sequence[Mapping[str, Any]], verdicts: frozenset[str]
) -> dict[int, str]:
    """The kind of every failed check run of the head by its GitHub ID (module docstring, "Kind of a failed run"); a
    run without an ID is not listed (it stays red and is never re-run)."""
    found: dict[int, str] = {}
    for run in runs:
        ident = checks.github_id(run.get("id"))
        if not failed(run) or run.get("name") in verdicts or ident is None:
            continue
        found[ident] = UNREAD if len(found) >= READS else _retry_kind(await annotations_of(read, repo, ident), head)
    return found


TIME_LIMIT = re.compile(r"exceeded the maximum execution time", re.IGNORECASE)
"""GitHub's annotation of a job its `timeout-minutes` stopped."""


RUNNER_LOST = re.compile(
    r"lost communication with the server|the runner has received a shutdown signal"
    r"|the job was not (?:acquired|started)|github actions has encountered an internal error",
    re.IGNORECASE,
)
"""GitHub's annotations of a job that lost its runner, never got one, or that an error of GitHub ended."""
STOPPED = re.compile(r"the operation was cancell?ed", re.IGNORECASE)
"""GitHub's annotation of a job that was cancelled while it ran."""
BY_SOMEBODY = re.compile(r"cancell?ed by|higher priority waiting request", re.IGNORECASE)
"""GitHub's annotations of a run somebody, or a newer run of its concurrency group, cancelled: no runner failed."""
EXIT_CODE = re.compile(r"process completed with exit code (\d+)", re.IGNORECASE)
"""GitHub's annotation of a step that failed by itself."""
KILLED = frozenset({130, 137, 143})
"""The exit codes of a step a signal ended, as the end of its runner does; every other one is a failed step."""


def outside(conclusion: object, messages: Sequence[str]) -> bool:
    """A check run ended with `conclusion` by a proven failure of its runner or of GitHub, by its annotations: no step
    failed by itself, and nobody cancelled it."""
    if conclusion == "startup_failure":
        return True
    codes = {int(code) for message in messages for code in EXIT_CODE.findall(message)}
    if codes - KILLED or any(BY_SOMEBODY.search(message) for message in messages):
        return False
    lost = any(RUNNER_LOST.search(message) for message in messages)
    return lost or (conclusion == "cancelled" and any(STOPPED.search(message) for message in messages))


async def ended_outside(
    read: Any, repo: str, runs: Sequence[Mapping[str, Any]], verdicts: frozenset[str]
) -> dict[str, list[int]]:  # fmt: skip
    """GitHub's IDs of the check runs no check of the change ended, by the annotations of at most `READS` cancelled or
    failed ones: `time_limit`, those the time limit of their job stopped, and `runner`, only when there is one, those a
    proven failure of their runner or of GitHub ended (`outside`). One whose annotations do not read is not named, nor
    is one somebody or a newer run cancelled (`BY_SOMEBODY`), whatever else they say, nor one whose annotations fill the
    page (`full`): a later one may say that a person cancelled it or that a step failed, and a named run is started
    again by itself (`prflow.facts.time_limited`)."""
    ended = [
        run
        for run in runs
        if run.get("conclusion") in ("cancelled", "failure", "startup_failure")
        and run.get("name") not in verdicts
        and checks.github_id(run.get("id")) is not None
    ]
    limited: list[int] = []
    lost: list[int] = []
    for run in ended[:READS]:
        notes = await annotations_of(read, repo, run["id"])
        if not isinstance(notes, list) or full(notes):
            continue
        said = [item.get("message") for item in notes if isinstance(item, dict)]
        messages = [message for message in said if isinstance(message, str)]
        if any(BY_SOMEBODY.search(message) for message in messages):
            continue  # also beside a time limit or a lost runner: no start undoes what somebody cancelled
        if any(TIME_LIMIT.search(message) for message in messages):
            limited.append(run["id"])
        elif outside(run["conclusion"], messages):
            lost.append(run["id"])
    return {"time_limit": limited, **({"runner": lost} if lost else {})}


async def _workflow_runs(read: Any, repo: str, head: str) -> list[dict[str, Any]] | None:
    try:
        found = await read.items(
            f"/repos/{repo}/actions/runs", key="workflow_runs", params={"head_sha": head}, max_pages=WORKFLOW_PAGES
        )
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    return [item for item in found if isinstance(item, dict)]


def _number(value: object) -> int | None:
    """An ID or the number of an attempt as GitHub names it (`checks.github_id`); None for any other value, also for the
    suite of a check run that names one out of form (`hubfacts.ODD_SUITE`), which belongs to no workflow run."""
    return checks.github_id(value)


def attempts_of(workflow: Sequence[Mapping[str, Any]]) -> list[list[int]]:
    """The newest attempt of each workflow run (module docstring, "Attempts"), without one out of form."""
    named = ((_number(item.get("id")), _number(item.get("run_attempt"))) for item in workflow)
    found = {ident: attempt for ident, attempt in named if ident is not None and attempt is not None}
    return [[ident, attempt] for ident, attempt in sorted(found.items())]


def rerun(
    workflow: Sequence[Mapping[str, Any]] | None,
    red_runs: Sequence[Mapping[str, Any]],
    kinds_found: Mapping[int, str],
) -> tuple[list[list[int]], bool]:
    """The workflow runs to re-run and whether the re-run waits for a run still going (module docstring, "Re-run" and
    "Going"); `workflow` the workflow runs of the head (None: they did not read), `red_runs` its red check runs left
    after the `stale` ones, when nothing else is red."""
    suites: set[int] = set()
    for run in red_runs:
        ident, suite = _number(run.get("id")), _number(run.get("suite"))
        if ident is None or kinds_found.get(ident) != PLAIN or suite is None:
            return [], False
        suites.add(suite)
    if workflow is None:
        return [], False
    named = [item["check_suite_id"] for item in workflow if item.get("check_suite_id") is not None]
    if any(_number(suite) is None for suite in named):  # such a run may be a second one of any suite
        return [], False
    found: dict[int, int] = {}
    going = False
    for suite in suites:
        owned = [item for item in workflow if item.get("check_suite_id") == suite]
        ident = _number(owned[0].get("id")) if len(owned) == 1 else None
        attempt = _number(owned[0].get("run_attempt")) if len(owned) == 1 else None
        if ident is None or attempt is None or attempt >= MAX_ATTEMPT:
            return [], False
        if owned[0].get("status") != "completed":
            going = True  # ADR-692: a run still going is never re-run; the coordinator waits for its end
            continue
        found[ident] = attempt
    if going:
        return [], True
    return [[ident, attempt] for ident, attempt in sorted(found.items())], False


async def triage(
    read: Any, repo: str, head: str, *,
    head_runs: Sequence[Mapping[str, Any]], merge_runs: Sequence[Mapping[str, Any]],
    statuses: Sequence[Mapping[str, Any]], verdicts: frozenset[str], ran: frozenset[str],
    ignored: frozenset[int] | None, lifecycle: str | None, names: tuple[str, ...],
) -> dict[str, Any]:  # fmt: skip
    """`stale`, `red`, `checks`, `rerun`, `going` and, where they read, `attempts` of the head (module docstring); `ran`
    the names `ran_state` leaves out, `ignored` the suites of the ignored workflows (None: they did not read),
    `lifecycle` the state of the lifecycle's required workflows (None: it requires none; `failure` when their runs did
    not read) and `names` its required checks, as auto-merge's `checks` fact takes them - the required checks over the
    runs without the `stale` ones."""
    kinds_found = await kinds(read, repo, head, head_runs, verdicts)
    stale = {ident for ident, kind in kinds_found.items() if kind == STALE}
    kept = [run for run in head_runs if run.get("id") not in stale]
    runs = [dict(run) for run in (*kept, *merge_runs)]
    found_statuses = [dict(item) for item in statuses]
    red = checks.red_checks(runs, found_statuses, verdicts)
    required = (
        "success"
        if lifecycle is None
        else checks.worst((lifecycle, checks.required_state(names, runs, found_statuses)))
    )
    state = (
        "failure"
        if ignored is None
        else checks.checks_with(checks.ran_state(runs, found_statuses, ran, ignored), required)
    )
    again: list[list[int]] = []
    going = False
    red_kept = [run for run in kept if failed(run) and run.get("name") not in verdicts]
    red_other = [run for run in merge_runs if failed(run) and run.get("name") not in verdicts]
    red_statuses = [
        item for item in statuses if item.get("context") not in verdicts and item.get("state") in checks.BAD_STATUSES
    ]
    workflow = await _workflow_runs(read, repo, head) if red else None
    if red and red_kept and not red_other and not red_statuses:
        again, going = rerun(workflow, red_kept, kinds_found)
    found: dict[str, Any] = {"stale": len(stale), "red": red, "checks": state, "rerun": again, "going": going}
    return found if workflow is None else {**found, "attempts": attempts_of(workflow)}
