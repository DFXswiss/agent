"""Which workflow runs a write of `prflow.live` names (ADR-1661 step 5): pure rules over what the mirror keeps.

The hub reads no run from GitHub for a write (KONZEPT E-93). `agent_hub.ghmirror.runs.pull_runs` answers the pull
request and the runs of the head as the mirror keeps them, and the functions here pick from them, by the kind of the
write:

- `ci_cancel`: the runs of a light workflow still going that come from the pull request's own branch (`_branch`) and
  name no other pull request; none while another open pull request has that branch or is at the same commit, whose
  checks they are as well (`head_shared`). A heavy suite, a visual update or another run a person started keeps going;
- `ci_rerun`: the red runs of a light workflow that belong to this pull request, at their first attempt only: a run that
  a person, a session or the CI already re-ran is never re-run a second time by the hub;
- `ci_approve`: the runs GitHub holds that are proven to be this pull request's (`_unproven`).

A run belongs to the pull request when it names exactly this number, or names none and comes from the pull request's own
branch while no other open pull request has that branch. A run that names another pull request, or this one among
others, is left alone.

**An approval fails closed.** The pull request must be open at exactly the write's head and branch (`head_moved`) and
base (`base_moved`), come from a named fork (`no_head_repo`) and be the only open one of that fork's branch
(`head_shared`). Of a held run the kept data must then prove, in this order: where it comes from (`run_unread`), an
event `pull_request` (`run_event`), exactly the branch (`run_branch`) and the fork (`run_fork`), the initial attempt
(`run_attempt`), made no earlier than the pull request (`run_before_pull`), and its link: it names exactly this pull
request with its head and its base's current commit (`run_link` otherwise), or it names none - as GitHub mostly answers
for a fork - and neither a reopening nor a change of the base followed it (`run_before_cycle`) and the base only moved
by pushes that were not forced since (`base_history`, `hub.core_branch.linear_since`). What is not proven is not
approved, and `Selection.refused` names why: a proven run is approved all the same, and a held run of another event,
branch or fork is another pull request's, named only when no run of this one was found.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from agent_hub.ghmirror.runs import PullRuns, Run

ACTIVE = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
RED = frozenset({"failure", "cancelled", "timed_out", "startup_failure"})
BASE_HISTORY = "base_history"
HEAD_SHARED = "head_shared"
BEHIND = frozenset({"head_moved", "base_moved"})
"""The refusals of a pull request the mirror keeps at another state, head or base than the reader: the live job asks
again later (`live._picked`)."""
FOREIGN = frozenset({"run_event", "run_branch", "run_fork"})
"""The reasons that say a held run is another pull request's."""


@dataclass(frozen=True)
class Selection:
    """The runs to write, and why a run - or the whole pull request - was left out."""

    ids: tuple[int, ...] = ()
    refused: str | None = None


@dataclass(frozen=True)
class Target:
    """The write the runs are picked for: its pull request, head, branch and base as the reader's row names them."""

    number: int
    head_sha: str
    head_ref: str
    base: str


def held(run: Run) -> bool:
    """GitHub holds the run for an approval."""
    return run.status == "action_required" or (run.status == "completed" and run.conclusion == "action_required")


def _branch(found: PullRuns, run: Run) -> bool:
    """The run comes from the pull request's own branch."""
    return (
        run.head_branch == found.head_ref
        and run.head_repository_id is not None
        and run.head_repository_id == found.head_repository_id
    )


def _own(found: PullRuns, run: Run, number: int) -> bool:
    """The run belongs to the pull request (module docstring)."""
    if run.linked_numbers:
        return run.linked_numbers == (number,)
    return not found.shared and _branch(found, run)


def _paths(workflows: Collection[str]) -> frozenset[str]:
    """The paths of workflow files named below `.github/workflows`, as the mirror keeps them."""
    return frozenset(f".github/workflows/{name}" for name in workflows)


def cancelled(found: PullRuns, number: int, workflows: Collection[str]) -> Selection:
    """The going runs of the light workflows `workflows` (module docstring)."""
    files = _paths(workflows)
    going = tuple(
        run.id
        for run in found.runs
        if run.status in ACTIVE
        and run.workflow_file in files
        and run.linked_numbers in ((), (number,))
        and _branch(found, run)
    )
    return Selection((), HEAD_SHARED) if going and (found.shared or found.beside) else Selection(going)


def rerun(found: PullRuns, number: int, workflows: Collection[str]) -> Selection:
    """The red runs of the light workflows `workflows` (file names below `.github/workflows`)."""
    files = _paths(workflows)
    return Selection(
        tuple(
            run.id
            for run in found.runs
            if run.workflow_file in files
            and run.status == "completed"
            and run.conclusion in RED
            and run.attempt == 1
            and _own(found, run, number)
        )
    )


def _pull_refused(found: PullRuns, target: Target) -> str | None:
    if found.state != "open" or found.head_sha != target.head_sha or found.head_ref != target.head_ref:
        return "head_moved"
    if found.base_ref != target.base:
        return "base_moved"
    if found.head_repository_id is None or found.head_repository_id == found.repository_id:
        return "no_head_repo"
    return HEAD_SHARED if found.shared else None


def _unproven(found: PullRuns, run: Run, target: Target, linear_since: datetime | None) -> str | None:
    """Why the kept data does not prove that the held run may be approved for the pull request; None when it does."""
    checks = (
        (run.event is None or run.head_branch is None or run.head_repository_id is None, "run_unread"),
        (run.event != "pull_request", "run_event"),
        (run.head_branch != target.head_ref, "run_branch"),
        (run.head_repository_id != found.head_repository_id, "run_fork"),
        (run.attempt != 1, "run_attempt"),
        (run.created_at is None or found.created_at is None or run.created_at < found.created_at, "run_before_pull"),
    )
    for failed, code in checks:
        if failed:
            return code
    if run.linked_numbers:
        named = (run.linked_numbers, run.linked_head_sha, run.linked_base_sha)
        return None if named == ((target.number,), target.head_sha, found.base_sha) else "run_link"
    made = run.created_at
    if made is None or (found.changed_at is not None and found.changed_at > made):
        return "run_before_cycle"
    return None if linear_since is not None and linear_since <= made else BASE_HISTORY


def approved(found: PullRuns, target: Target, linear_since: datetime | None) -> Selection:
    """The held runs that are proven to be the pull request's, and the first reason a run was left out (module
    docstring). `linear_since` is since when the base only moved by pushes that were not forced."""
    refused = _pull_refused(found, target)
    if refused is not None:
        return Selection((), refused)
    judged = [(run.id, _unproven(found, run, target, linear_since)) for run in found.runs if held(run)]
    ids = tuple(ident for ident, code in judged if code is None)
    codes = [code for _, code in judged if code is not None]
    own = [code for code in codes if code not in FOREIGN]
    if own:
        return Selection(ids, own[0])
    return Selection(ids, None if ids or not codes else codes[0])
