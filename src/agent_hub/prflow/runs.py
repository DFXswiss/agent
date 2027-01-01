"""Which workflow runs a write of `prflow.live` names (ADR-1661 step 5): pure rules over what the mirror keeps.

The hub reads no run from GitHub for a write (KONZEPT E-93). `agent_hub.ghmirror.runs.pull_runs` answers the pull
request and the runs of the head as the mirror keeps them, and the functions here pick from them, by the kind of the
write:

- `ci_cancel`: the runs of a light workflow still going that come from the pull request's own branch (`_branch`) and
  name no other pull request; none while another open pull request has that branch or is at the same commit, whose
  checks they are as well (`head_shared`). A heavy suite, a visual update or another run a person started keeps going:
  GitHub names no run when it accepts a dispatch and the mirror keeps no actor, so nothing kept says who started a run
  of the event `workflow_dispatch`; every one is left running (`run_starter`), also one the hub started itself, as is
  one whose event the mirror does not know (`run_unread`);
- `ci_rerun`: the red runs of a light workflow that belong to this pull request and that the triage of its head names
  (`coordinator.checks`, "Re-run"), so never a `stale` one beside them, at their first attempt only, by the triage and
  by the mirror: a run that a person, a session or the CI already re-ran is never re-run a second time by the hub, also
  while one of the two does not show the later attempt yet. It waits while a light run of the pull request still goes
  (`going`): a job that is red already makes the head red before its run has ended, and the head has one re-run only;
- `ci_approve`: the runs GitHub holds that are proven to be this pull request's (`_unproven`), but one a newer run of
  its workflow that still goes has replaced; `awaited` says when none is held yet.

A run belongs to the pull request when it names exactly this number, or names none and comes from the pull request's own
branch while no other open pull request has that branch. A run that names another pull request, or this one among
others, is left alone. `own` and `cancellable` say so of one run; the parity comparison asks them as well
(`parity_store`). Which runs the triage names they do not say: for a re-run the comparison takes that from the intent
(`plan.RERUNS`, `parity._selected`), so it expects no run the hub leaves alone.

**An approval fails closed.** The pull request must be open at exactly the write's head and branch (`head_moved`) and
base (`base_moved`), come from a named fork (`no_head_repo`) and be the only open one of that fork's branch
(`head_shared`). Of a held run the kept data must then prove, in this order: where it comes from (`run_unread`), an
event `pull_request` (`run_event`), exactly the branch (`run_branch`) and the fork (`run_fork`), the initial attempt
(`run_attempt`), made no earlier than the pull request (`run_before_pull`) nor than its last reopening or change of the
base, also when the head stayed the same (`run_before_cycle`), and its link: it names exactly this pull
request with its head and its base's current commit (`run_link` otherwise), or it names none - as GitHub mostly answers
for a fork - and no pull request of the same branch and head ended since this one was made, whose run it may be
(`run_other_pull`), and the base only
moved by pushes that were not forced since (`base_history`, `hub.core_branch.linear_since`). What is not proven is not
approved, and `Selection.refused` names why: a proven run is approved all the same, and a held run of another event,
branch or fork is another pull request's, named only when no run of this one was found.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from agent_hub.ghmirror.runs import PullRuns, Run

ACTIVE = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
RED = frozenset({"failure", "cancelled", "timed_out", "startup_failure"})
BASE_HISTORY = "base_history"
HEAD_SHARED = "head_shared"
BEHIND = frozenset({"head_moved", "base_moved"})
"""The refusals of a pull request the mirror keeps at another state, head or base than the reader: the live job asks
again later (`live._picked`)."""
DISPATCHED = "workflow_dispatch"
CLOCKS = timedelta(seconds=5)
"""How long before the hub's claim of a start GitHub's time of its run may lie (two clocks, `begun`)."""
KNOWN_AFTER = timedelta(seconds=120)
"""How long after a write the mirror, current as it is, knows what became of it (`closed`)."""
SETTLE = timedelta(seconds=60)
"""How long after the newest run of the head an approval waits, since GitHub makes the runs of a head one by one."""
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


def own(found: PullRuns, run: Run, number: int) -> bool:
    """The run belongs to the pull request (module docstring), so a re-run may name it."""
    if run.linked_numbers:
        return run.linked_numbers == (number,)
    return not found.shared and _branch(found, run)


def _from_branch(found: PullRuns, run: Run, number: int) -> bool:
    """The run comes from the pull request's own branch and names no other pull request."""
    return run.linked_numbers in ((), (number,)) and _branch(found, run)


def cancellable(found: PullRuns, run: Run, number: int) -> bool:
    """A cancellation may name the run while it goes, as far as its branch and links say (`cancelled`)."""
    return _from_branch(found, run, number) and not (found.shared or found.beside)


def _paths(workflows: Collection[str]) -> frozenset[str]:
    """The paths of workflow files named below `.github/workflows`, as the mirror keeps them."""
    return frozenset(f".github/workflows/{name}" for name in workflows)


def closed(tried: Sequence[tuple[datetime, datetime]], now: datetime) -> bool:
    """Every attempt of `tried`, its claim and its outcome, is so long ago that the mirror knows what it did."""
    return all(now > ended + KNOWN_AFTER for _, ended in tried)


def begun(found: PullRuns, workflows: Collection[str], since: datetime) -> tuple[str, ...]:
    """The files of `workflows` a start since `since` may have reached, although GitHub's answer to it is not known: a
    dispatched run of the head exists, whatever became of it. A run whose event, time or workflow the mirror does not
    know counts as one, so a workflow is started again only when the mirror shows that nothing started."""
    seen = {
        run.workflow_file
        for run in found.runs
        if run.event in (DISPATCHED, None) and (run.created_at is None or run.created_at >= since - CLOCKS)
    }
    return tuple(name for name in workflows if None in seen or seen & _paths((name,)))


def cancelled(found: PullRuns, number: int, workflows: Collection[str]) -> Selection:
    """The going runs of the light workflows `workflows`, never a dispatched one (module docstring)."""
    files = _paths(workflows)
    going = [
        run
        for run in found.runs
        if run.status in ACTIVE and run.workflow_file in files and _from_branch(found, run, number)
    ]
    if going and (found.shared or found.beside):
        return Selection((), HEAD_SHARED)
    left = {run.id: _not_ours(run) for run in going}
    return Selection(
        tuple(ident for ident, code in left.items() if code is None),
        next((code for code in left.values() if code is not None), None),
    )


def _not_ours(run: Run) -> str | None:
    """Why a going light run of the head is left running although the head is gone; None for one to cancel."""
    if run.event is None:
        return "run_unread"
    return "run_starter" if run.event == DISPATCHED else None


def going(found: PullRuns, number: int, workflows: Collection[str]) -> bool:
    """A run of the light workflows `workflows` that belongs to the pull request still goes at its first attempt; one at
    a later attempt was re-run already, so the re-run of the others does not wait for it."""
    files = _paths(workflows)
    return any(
        run.workflow_file in files and run.status in ACTIVE and run.attempt == 1 and own(found, run, number)
        for run in found.runs
    )


def rerun(found: PullRuns, number: int, workflows: Collection[str], named: Collection[int]) -> Selection:
    """The red runs of the light workflows `workflows` (file names below `.github/workflows`) among those the triage of
    the head names at their first attempt (`named`, `plan.Assessment.light_reruns`). The mirror has to show the first
    attempt too: either of the two may be behind, and a run one of them saw at a later attempt had its re-run."""
    files = _paths(workflows)
    return Selection(
        tuple(
            run.id
            for run in found.runs
            if run.id in named
            and run.workflow_file in files
            and run.status == "completed"
            and run.conclusion in RED
            and run.attempt == 1
            and own(found, run, number)
        )
    )


def _held(found: PullRuns) -> list[Run]:
    return [run for run in found.runs if held(run) and not _replaced(found, run)]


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
    made = run.created_at
    # a link names the pull request, never its open cycle: a run from before a reopening stays that cycle's
    if made is None or (found.changed_at is not None and found.changed_at > made):
        return "run_before_cycle"
    if run.linked_numbers:
        named = (run.linked_numbers, run.linked_head_sha, run.linked_base_sha)
        return None if named == ((target.number,), target.head_sha, found.base_sha) else "run_link"
    if found.past:
        return "run_other_pull"
    return None if linear_since is not None and linear_since <= made else BASE_HISTORY


def _own_first(found: PullRuns, run: Run) -> bool:
    """A `pull_request` run of the pull request's own branch made in its open cycle."""
    since = found.changed_at or found.created_at
    made = run.created_at
    if made is None or since is None or made < since:
        return False
    return run.event == "pull_request" and _branch(found, run)


def awaited(found: PullRuns, now: datetime) -> bool:
    """An approval has nothing to decide yet: GitHub made the newest run of the head within `SETTLE`, so another may
    follow, or it holds no run and the mirror keeps none of this open cycle that was released already."""
    own = [run for run in found.runs if _own_first(found, run)]
    if any(run.created_at is not None and now - run.created_at < SETTLE for run in own):
        return True
    return not own and not any(held(run) for run in found.runs)


def _replaced(found: PullRuns, run: Run) -> bool:
    """A newer run of the same workflow and branch still goes, so the held one is an old one of the head."""
    return run.workflow_file is not None and any(
        other.id > run.id
        and other.workflow_file == run.workflow_file
        and other.status in ACTIVE
        and other.event == run.event
        and _branch(found, other)
        for other in found.runs
    )


def approved(found: PullRuns, target: Target, linear_since: datetime | None) -> Selection:
    """The held runs that are proven to be the pull request's, and the first reason a run was left out (module
    docstring). `linear_since` is since when the base only moved by pushes that were not forced."""
    refused = _pull_refused(found, target)
    if refused is not None:
        return Selection((), refused)
    judged = [(run.id, _unproven(found, run, target, linear_since)) for run in _held(found)]
    ids = tuple(ident for ident, code in judged if code is None)
    codes = [code for _, code in judged if code is not None]
    own = [code for code in codes if code not in FOREIGN]
    if own:
        return Selection(ids, own[0])
    return Selection(ids, None if ids or not codes else codes[0])
