"""U-HUB-prflow runs (ADR-1661, "Addendum: the full writer"; `agent_hub.prflow.runs`): which runs a write names.

Pure rules over what the mirror keeps, without a database: a cancellation and a re-run take only runs that belong to
the pull request, a re-run only red first attempts of light workflows, and an approval fails closed - each condition
has its refusal, and what is missing proves nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.ghmirror.runs import PullRuns, Run
from agent_hub.prflow import runs

HEAD, OTHER, BASE = "a" * 40, "b" * 40, "c" * 40
MADE = datetime(2026, 12, 19, 10, tzinfo=UTC)
TARGET = runs.Target(7, HEAD, "feature", "develop")
SINCE = MADE - timedelta(days=1)


def run(ident: int = 1, **changes: Any) -> Run:
    """An initial `pull_request` run GitHub holds for the fork's head, linked to the pull request."""
    held = Run(
        id=ident,
        attempt=1,
        workflow_file=".github/workflows/heavy-suite.yml",
        status="completed",
        conclusion="action_required",
        linked_numbers=(7,),
        created_at=MADE,
        event="pull_request",
        head_branch="feature",
        head_repository_id=80,
        linked_head_sha=HEAD,
        linked_base_sha=BASE,
    )
    return held._replace(**changes)


def unlinked(ident: int = 1, **changes: Any) -> Run:
    """The same run without a link, as GitHub mostly answers for a fork."""
    return run(ident, **{"linked_numbers": (), "linked_head_sha": None, "linked_base_sha": None, **changes})


def pull(*found: Run, **changes: Any) -> PullRuns:
    kept = PullRuns(
        repository_id=70,
        state="open",
        head_ref="feature",
        head_sha=HEAD,
        head_repository_id=80,
        base_ref="develop",
        base_sha=BASE,
        created_at=MADE - timedelta(hours=1),
        changed_at=None,
        shared=False,
        beside=False,
        past=False,
        runs=found,
    )
    return kept._replace(**changes)


def test_every_held_initial_run_of_the_pull_request_is_approved_whatever_its_workflow() -> None:
    found = pull(run(1), run(2, status="action_required", conclusion=None), unlinked(3), run(4, conclusion="success"))
    assert runs.approved(found, TARGET, SINCE) == runs.Selection((1, 2, 3), None)
    assert runs.approved(pull(run(1, conclusion="success")), TARGET, SINCE) == runs.Selection()  # nothing is held


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"state": "closed"}, "head_moved"),
        ({"head_sha": OTHER}, "head_moved"),
        ({"head_ref": "other"}, "head_moved"),
        ({"base_ref": "main"}, "base_moved"),
        ({"head_repository_id": None}, "no_head_repo"),
        ({"head_repository_id": 70}, "no_head_repo"),  # the repository's own branch: nothing of a fork to approve
        ({"shared": True}, "head_shared"),
    ],
)
def test_an_approval_of_another_state_of_the_pull_request_names_no_run(changes: dict[str, Any], code: str) -> None:
    assert runs.approved(pull(run(), **changes), TARGET, SINCE) == runs.Selection((), code)
    assert (code in runs.BEHIND) is (code in {"head_moved", "base_moved"})


@pytest.mark.parametrize(
    ("held", "code"),
    [
        (run(event=None), "run_unread"),
        (run(head_branch=None), "run_unread"),
        (run(head_repository_id=None), "run_unread"),
        (run(event="push"), "run_event"),
        (run(event="pull_request_target"), "run_event"),
        (run(head_branch="other"), "run_branch"),
        (run(head_repository_id=81), "run_fork"),
        (run(attempt=2), "run_attempt"),
        (run(created_at=None), "run_before_pull"),
        (run(created_at=MADE - timedelta(hours=2)), "run_before_pull"),
        (run(linked_numbers=(6,)), "run_link"),
        (run(linked_numbers=(7, 6)), "run_link"),
        (run(linked_head_sha=OTHER), "run_link"),
        (run(linked_base_sha=OTHER), "run_link"),
        (run(linked_head_sha=None, linked_base_sha=None), "run_link"),
    ],
)
def test_a_held_run_the_kept_data_does_not_prove_is_refused_with_its_reason(held: Run, code: str) -> None:
    assert runs.approved(pull(held), TARGET, SINCE) == runs.Selection((), code)


@pytest.mark.parametrize(
    ("changed", "since", "code"),
    [
        (None, MADE, None),
        (-1, SINCE, None),  # reopened or retargeted before the run
        (0, SINCE, None),  # at the run's own time
        (1, SINCE, "run_before_cycle"),
        (None, MADE + timedelta(seconds=1), "base_history"),  # a forced push, or a delivery that is missing
        (None, None, "base_history"),
    ],
)
def test_an_unlinked_run_counts_only_for_an_unchanged_cycle_and_a_base_never_rewritten_since(
    changed: int | None, since: datetime | None, code: str | None
) -> None:
    at = None if changed is None else MADE + timedelta(seconds=changed)
    found = runs.approved(pull(unlinked(), changed_at=at), TARGET, since)
    assert found == runs.Selection((1,) if code is None else (), code)


@pytest.mark.parametrize(("changed", "code"), [(-1, None), (0, None), (1, "run_before_cycle")])
def test_a_linked_run_of_an_earlier_open_cycle_is_refused_although_the_head_stayed_the_same(
    changed: int, code: str | None
) -> None:
    """The link names the pull request, its head and its base, all of which a reopening at the same commit keeps."""
    found = pull(run(1), changed_at=MADE + timedelta(seconds=changed))
    assert runs.approved(found, TARGET, SINCE) == runs.Selection((1,) if code is None else (), code)
    again = pull(run(1), run(2, created_at=MADE + timedelta(seconds=2)), changed_at=MADE + timedelta(seconds=changed))
    assert runs.approved(again, TARGET, SINCE) == runs.Selection((1, 2) if code is None else (2,), code)


def test_an_unlinked_run_beside_an_ended_pull_request_of_the_same_branch_and_head_is_refused() -> None:
    """The held run may have been made for the pull request that ended meanwhile, for another base: only a run that
    names this pull request is approved."""
    assert runs.approved(pull(unlinked(), past=True), TARGET, SINCE) == runs.Selection((), "run_other_pull")
    both = pull(unlinked(1), run(2), past=True)
    assert runs.approved(both, TARGET, SINCE) == runs.Selection((2,), "run_other_pull")


def test_a_pull_request_without_its_time_or_base_commit_proves_nothing() -> None:
    assert runs.approved(pull(run(), created_at=None), TARGET, SINCE).refused == "run_before_pull"
    assert runs.approved(pull(run(), base_sha=None), TARGET, SINCE).refused == "run_link"


def test_a_proven_run_is_approved_beside_one_left_out_and_a_foreign_run_is_no_reason() -> None:
    assert runs.approved(pull(run(1), run(2, attempt=2)), TARGET, SINCE) == runs.Selection((1,), "run_attempt")
    assert runs.approved(pull(run(1), run(2, head_repository_id=81)), TARGET, SINCE) == runs.Selection((1,), None)
    foreign_first = pull(run(1, head_branch="other"), run(2, attempt=2))
    assert runs.approved(foreign_first, TARGET, SINCE) == runs.Selection((), "run_attempt")


@pytest.mark.parametrize(
    ("changes", "belongs"),
    [
        ({}, True),
        ({"linked_numbers": (6,)}, False),
        ({"linked_numbers": (7, 6)}, False),
        ({"linked_numbers": ()}, True),
        ({"linked_numbers": (), "head_branch": "other"}, False),
        ({"linked_numbers": (), "head_repository_id": 81}, False),
        ({"linked_numbers": (), "head_repository_id": None}, False),
        ({"linked_numbers": (), "head_branch": None}, False),
    ],
)
def test_a_cancellation_and_a_rerun_touch_only_the_pull_request_s_own_runs(
    changes: dict[str, Any], belongs: bool
) -> None:
    light = ".github/workflows/pr-check.yml"
    going = run(1, status="in_progress", conclusion=None, workflow_file=light, **changes)
    red = run(2, conclusion="failure", workflow_file=light, **changes)
    assert runs.cancelled(pull(going, red), 7, ["pr-check.yml"]).ids == ((1,) if belongs else ())
    assert runs.rerun(pull(going, red), 7, ["pr-check.yml"], (1, 2)).ids == ((2,) if belongs else ())


def test_an_unlinked_run_of_a_branch_two_pull_requests_share_belongs_to_neither() -> None:
    light = {"workflow_file": ".github/workflows/pr-check.yml"}
    red = unlinked(1, conclusion="failure", **light)
    assert runs.rerun(pull(red, shared=True), 7, ["pr-check.yml"], (1, 2)).ids == ()
    linked = run(2, conclusion="failure", **light)
    assert runs.rerun(pull(red, linked, shared=True), 7, ["pr-check.yml"], (1, 2)).ids == (2,)


@pytest.mark.parametrize("beside", ["shared", "beside"])
def test_nothing_is_cancelled_while_another_open_pull_request_has_the_branch_or_the_commit(beside: str) -> None:
    going = run(1, status="queued", conclusion=None, workflow_file=".github/workflows/pr-check.yml")
    assert runs.cancelled(pull(going, **{beside: True}), 7, ["pr-check.yml"]) == runs.Selection((), "head_shared")
    # without a run to cancel there is nothing to refuse
    assert runs.cancelled(pull(**{beside: True}), 7, ["pr-check.yml"]) == runs.Selection()


def test_a_cancellation_leaves_every_run_that_is_no_light_check_of_the_own_branch() -> None:
    light = {"status": "in_progress", "conclusion": None, "workflow_file": ".github/workflows/pr-check.yml"}
    found = pull(
        run(1, **light),
        run(2, **{**light, "workflow_file": ".github/workflows/heavy-suite.yml"}),
        run(3, **{**light, "workflow_file": ".github/workflows/artefact.yml"}),
        run(4, **{**light, "workflow_file": None}),
        run(5, **{**light, "head_branch": "other"}),  # linked to this one, but of another branch at the commit
        run(6, **{**light, "head_repository_id": 81}),
    )
    assert runs.cancelled(found, 7, ["pr-check.yml"]).ids == (1,)
    assert runs.cancelled(found, 7, []).ids == ()


def test_a_cancellation_takes_only_runs_that_still_go() -> None:
    states = ("queued", "in_progress", "waiting", "requested", "pending", "completed")
    light = ".github/workflows/pr-check.yml"
    found = pull(*(run(ident, status=status, workflow_file=light) for ident, status in enumerate(states, 1)))
    assert runs.cancelled(found, 7, ["pr-check.yml"]).ids == (1, 2, 3, 4, 5)


LIGHT = ".github/workflows/pr-check.yml"


def dispatched(ident: int, seconds: int = 1, **changes: Any) -> Run:
    """A light run of the own branch somebody started by hand or the hub started itself."""
    made = {"created_at": MADE + timedelta(seconds=seconds), "event": "workflow_dispatch", "workflow_file": LIGHT}
    return unlinked(ident, **{"status": "queued", "conclusion": None, **made, **changes})


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ([dispatched(1)], ((), "run_starter")),
        ([dispatched(1), dispatched(2, workflow_file=".github/workflows/static.yml")], ((), "run_starter")),
        ([dispatched(1, attempt=2)], ((), "run_starter")),
        ([dispatched(1, event=None)], ((), "run_unread")),
        ([dispatched(1, event="pull_request")], ((1,), None)),
        ([dispatched(1), dispatched(2, event="pull_request")], ((2,), "run_starter")),
    ],
)
def test_a_dispatched_run_is_never_cancelled_for_nothing_kept_says_who_started_it(
    found: list[Run], expected: tuple[tuple[int, ...], str | None]
) -> None:
    """GitHub names no run when it accepts a dispatch, and a person may start one in the same second as the hub."""
    assert runs.cancelled(pull(*found), 7, ["pr-check.yml", "static.yml"]) == runs.Selection(*expected)


def test_the_mirror_knows_what_an_attempt_did_two_minutes_after_its_end() -> None:
    attempt = (MADE, MADE + timedelta(seconds=2))
    assert runs.closed([], MADE)
    assert not runs.closed([attempt], attempt[1] + timedelta(seconds=120))
    assert runs.closed([attempt], attempt[1] + timedelta(seconds=121))


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ([], ()),  # nothing started
        ([dispatched(1)], ("pr-check.yml",)),
        ([dispatched(1, status="completed", conclusion="failure", attempt=2)], ("pr-check.yml",)),  # whatever it became
        ([dispatched(1, -5)], ("pr-check.yml",)),  # two clocks
        ([dispatched(1, -6)], ()),
        ([dispatched(1, 3600)], ("pr-check.yml",)),  # a later one of a person counts as well: nothing starts twice
        ([dispatched(1, event="pull_request")], ()),
        ([dispatched(1, workflow_file=".github/workflows/heavy-suite.yml")], ()),
        # what the mirror does not know may be the start
        ([dispatched(1, created_at=None)], ("pr-check.yml",)),
        ([dispatched(1, event=None)], ("pr-check.yml",)),
        ([dispatched(1, workflow_file=None)], ("pr-check.yml", "static.yml")),
    ],
)
def test_a_workflow_has_begun_once_the_mirror_shows_or_cannot_exclude_its_run(
    found: list[Run], expected: tuple[str, ...]
) -> None:
    assert runs.begun(pull(*found), ("pr-check.yml", "static.yml"), MADE) == expected


def test_an_approval_waits_for_runs_and_ends_once_they_were_released() -> None:
    later = MADE + timedelta(minutes=5)
    released = run(1, conclusion="success")
    assert runs.awaited(pull(), later)
    assert runs.awaited(pull(run(1, event="push", conclusion="success")), later)  # another run, none to approve yet
    assert runs.awaited(pull(released, changed_at=MADE + timedelta(minutes=1)), later)  # released in an earlier cycle
    assert not runs.awaited(pull(released), later)
    assert not runs.awaited(pull(run(1)), later)
    assert runs.awaited(pull(run(1)), MADE + timedelta(seconds=59))  # GitHub may still make the head's other runs


def test_a_held_run_a_newer_going_run_of_its_workflow_replaced_is_not_approved() -> None:
    newer = run(2, status="in_progress", conclusion=None)
    assert runs.approved(pull(run(1), newer), TARGET, SINCE) == runs.Selection()
    other = newer._replace(workflow_file=".github/workflows/other.yml")
    assert runs.approved(pull(run(1), other), TARGET, SINCE).ids == (1,)
    assert runs.approved(pull(run(3), newer), TARGET, SINCE).ids == (3,)


def test_a_rerun_takes_only_red_first_attempts_of_light_workflows() -> None:
    light = {"workflow_file": ".github/workflows/pr-check.yml"}
    found = pull(
        run(1, conclusion="failure", **light),
        run(2, conclusion="timed_out", **light),
        run(3, conclusion="success", **light),
        run(4, conclusion="failure", attempt=2, **light),  # a person, a session or the CI re-ran it already
        run(5, conclusion="failure"),  # a heavy suite
        run(6, conclusion="failure", workflow_file=None),
        run(7, status="in_progress", conclusion=None, **light),
    )
    every = range(1, 8)
    assert runs.rerun(found, 7, ["pr-check.yml"], every).ids == (1, 2)
    assert runs.rerun(found, 7, [], every).ids == ()
    # only those the triage of the head names, such as none that failed for an older head
    assert runs.rerun(found, 7, ["pr-check.yml"], (2, 4)).ids == (2,)
    assert runs.rerun(found, 7, ["pr-check.yml"], ()).ids == ()


@pytest.mark.parametrize(
    ("changes", "waits"),
    [
        ({}, True),
        ({"status": "queued"}, True),
        ({"linked_numbers": (), "linked_head_sha": None}, True),  # from the pull request's own branch
        ({"attempt": 2}, False),  # re-run already
        ({"status": "completed", "conclusion": "failure"}, False),
        ({"workflow_file": ".github/workflows/heavy-suite.yml"}, False),
        ({"workflow_file": None}, False),
        ({"linked_numbers": (8,)}, False),  # another pull request's
    ],
)
def test_a_rerun_waits_only_for_a_going_first_attempt_of_a_light_workflow(
    changes: dict[str, Any], *, waits: bool
) -> None:
    light = {"workflow_file": ".github/workflows/pr-check.yml", "status": "in_progress", "conclusion": None}
    found = pull(run(1, **{**light, **changes}), run(2, conclusion="failure"))
    assert runs.going(found, 7, ["pr-check.yml"]) is waits
