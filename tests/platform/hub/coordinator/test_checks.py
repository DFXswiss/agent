"""U-HUB-coordinator triage: the coordinator's view of the red checks of a coordinated head (ADR-1467 section 1 and 2;
`agent_hub.coordinator.checks`) - GitHub as an in-memory read, every answer form of the two reads it adds."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_hub.coordinator import checks
from agent_hub.pulls.github_app import GitHubAppError

REPO = "o/r"
HEAD = "a" * 40
OLD = "b" * 40
MOVED = f"the branch moved after the gate's check ({OLD} -> {HEAD}); the new head needs its own dispatch"
APP_MOVED = (
    f"The branch moved after the gate's check (dispatched for {OLD}, the branch is at {HEAD}); post Review 1 for the"
    " new head."
)
"""DFXswiss/app's first step of its light jobs (`.github/workflows/pr.yml`, `::error::` without a title)."""
APP_NOT_RELEASE = (
    "Not a release pull request (head o/r:feature into staging, compared case-sensitively); light checks start only"
    " after Review 1."
)
VERDICTS = frozenset({"agent/approval"})


@dataclass
class Answers:
    """GitHub as the triage reads it: answers by path, a failure where it is an exception; every read is counted."""

    answers: dict[str, Any] = field(default_factory=dict)
    reads: list[str] = field(default_factory=list)

    def _found(self, path: str) -> Any:
        self.reads.append(path)
        found = self.answers.get(path, GitHubAppError("not_found", 404))
        if isinstance(found, Exception):
            raise found
        return found

    async def get(self, path: str, params: Any = None) -> Any:
        return self._found(path)

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> Any:
        found = self._found(path)
        return found[key] if key is not None else found


def run_(ident: int, conclusion: str = "failure", *, name: str = "check", suite: int | None = 1) -> dict[str, Any]:
    return {"id": ident, "name": name, "status": "completed", "conclusion": conclusion, "suite": suite}


def notes(ident: int) -> str:
    return f"/repos/{REPO}/check-runs/{ident}/annotations"


def workflow(ident: int, suite: int, attempt: int = 1, status: str = "completed") -> dict[str, Any]:
    return {"id": ident, "check_suite_id": suite, "run_attempt": attempt, "status": status}


RUNS = f"/repos/{REPO}/actions/runs"


def triage(read: Answers, head_runs: list[dict[str, Any]], **change: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "head_runs": head_runs,
        "merge_runs": [],
        "statuses": [],
        "verdicts": VERDICTS,
        "ran": VERDICTS | {"agent/migrations"},
        "ignored": frozenset(),
        "lifecycle": None,
        "names": (),
        **change,
    }
    return asyncio.run(checks.triage(read, REPO, HEAD, **params))


@pytest.mark.parametrize(
    ("annotations", "kind"),
    [
        ([{"title": "ci after review 1", "message": MOVED}], "stale"),
        ([{"title": "other"}, "x", {"title": "ci after review 1", "message": MOVED.upper()}], "stale"),
        # DFXswiss/app words it without a title (.github/workflows/pr.yml)
        ([{"title": None, "message": APP_MOVED}], "stale"),
        ([{"title": "", "message": APP_MOVED.replace(OLD, HEAD)}], "gate"),
        ([{"message": APP_NOT_RELEASE}], "gate"),
        # the gate's run of this very head moved to another commit: no failure of an older head on this head
        ([{"title": "ci after review 1", "message": MOVED.replace(HEAD, "c" * 40)}], "gate"),
        ([{"title": "ci after review 1", "message": f"the branch moved after the gate's check ({HEAD} -> {HEAD})"}],
         "gate"),
        ([{"title": "ci after review 1", "message": None}], "gate"),
        ([{"title": "review 1", "message": "no Review 1 comment names the head"}], "gate"),
        ([{"title": "test failed", "message": "assert 1 == 2"}, {"title": None, "message": None}], "plain"),
        ([], "plain"),
        # somebody, or a newer run, cancelled it: red before, `plain`, so the coordinator ordered its re-run
        ([{"message": "The run was canceled by @dev-one."}, {"message": "The operation was canceled."}], "unread"),
        ([{"message": "Canceling since a higher priority waiting request for 'x' exists"}], "unread"),
        ([{"message": "The operation was canceled."}], "plain"),
        ([{"message": "The run was canceled by @dev-one."}, {"title": "review 1", "message": "no Review 1"}], "gate"),
        ({"not": "a list"}, "unread"),
        (None, "unread"),
    ],
)  # fmt: skip
def test_the_kind_of_a_failed_run(annotations: object, kind: str) -> None:
    assert checks.kind_of(annotations, HEAD) == kind
    assert checks.kind_of(annotations, HEAD.upper()) == kind  # GitHub's SHA in the message is lower case


def test_failed_is_auto_merges_red() -> None:
    assert checks.failed(run_(1))
    assert checks.failed(run_(1, "timed_out"))
    assert not checks.failed(run_(1, "success"))
    assert not checks.failed(run_(1, "skipped"))
    assert not checks.failed({**run_(1), "status": "in_progress"})


def test_a_stale_failure_is_left_out_and_counted() -> None:
    read = Answers({notes(1): [{"title": "ci after review 1", "message": MOVED}]})
    found = triage(read, [run_(1)])
    assert found == {"stale": 1, "red": False, "checks": "none", "rerun": [], "going": False}  # no check ran yet
    assert read.reads == [notes(1)]  # nothing red is left: the workflow runs are not read
    read.answers[notes(1)] = [{"title": None, "message": APP_MOVED}]  # DFXswiss/app's words
    assert triage(read, [run_(1)])["stale"] == 1


def test_a_stale_failure_beside_a_newer_run_of_the_same_name() -> None:
    """The gate's run of the new head is still running: the stale one is left out, the head is pending, not red; once
    it passed, the required check `check` passes without the stale run."""
    read = Answers({notes(1): [{"title": "ci after review 1", "message": MOVED}]})
    found = triage(read, [run_(1), {**run_(2), "status": "in_progress", "conclusion": None}])
    assert found == {"stale": 1, "red": False, "checks": "pending", "rerun": [], "going": False}
    required = {"lifecycle": "success", "names": ("check",)}
    assert triage(read, [run_(1), run_(2, "success")], **required)["checks"] == "success"
    read.answers[notes(1)] = []  # the same failure as a plain one keeps the required check red
    assert triage(read, [run_(1), run_(2, "success")], **required)["checks"] == "failure"


def test_a_plain_failure_is_re_run_once_below_the_third_attempt() -> None:
    read = Answers({notes(1): [], notes(2): [], RUNS: {"workflow_runs": [workflow(50, 1), workflow(60, 2, 2), "x"]}})
    found = triage(read, [run_(1), run_(2, suite=2), run_(3, "success", suite=1)])
    named = [[50, 1], [60, 2]]
    assert found == {
        "stale": 0,
        "red": True,
        "checks": "failure",
        "rerun": named,
        "going": False,
        "attempts": named,
    }
    read.answers[RUNS] = {"workflow_runs": [workflow(50, 1, 3)]}
    assert triage(read, [run_(1)])["rerun"] == []  # the third attempt is left failed (ADR-692)
    read.answers[RUNS] = {"workflow_runs": [workflow(50, 1), {**workflow(60, 2), "check_suite_id": None}]}
    assert triage(read, [run_(1)])["rerun"] == [[50, 1]]  # a run GitHub names no suite of stops no other one's re-run


def test_a_red_run_whose_workflow_run_is_still_going_waits_for_its_end() -> None:
    """Review 2 of #1467: a job that failed early while the other jobs of its workflow run go on (DFXswiss/app) is
    never re-run while going (ADR-692) - the triage says `going` instead, and orders the re-run once it ended; a run
    at its third attempt beside it leaves nothing to wait for."""
    read = Answers({notes(1): [], notes(2): []})
    read.answers[RUNS] = {"workflow_runs": [workflow(50, 1, status="in_progress"), workflow(60, 2)]}
    found = triage(read, [run_(1), run_(2, suite=2)])
    assert (found["red"], found["rerun"], found["going"]) == (True, [], True)
    read.answers[RUNS] = {"workflow_runs": [workflow(50, 1, status="in_progress"), workflow(60, 2, 3)]}
    capped = triage(read, [run_(1), run_(2, suite=2)])
    assert (capped["rerun"], capped["going"]) == ([], False)
    read.answers[RUNS] = {"workflow_runs": [workflow(50, 1), workflow(60, 2)]}
    assert triage(read, [run_(1), run_(2, suite=2)])["rerun"] == [[50, 1], [60, 1]]


@pytest.mark.parametrize(
    ("answers", "head_runs", "change"),
    [
        # a failure of the gate's first step or of ADR-692's hold: never re-run
        ({notes(1): [{"title": "review 1", "message": "no Review 1 comment"}]}, [run_(1)], {}),
        ({notes(1): [{"title": None, "message": APP_NOT_RELEASE}]}, [run_(1)], {}),
        # a person cancelled it, although its workflow run could be re-run
        (
            {
                notes(1): [{"message": "The run was canceled by @dev-one."}],
                RUNS: {"workflow_runs": [workflow(50, 1)]},
            },
            [run_(1, "cancelled")],
            {},
        ),
        # annotations that do not read
        ({notes(1): GitHubAppError("unavailable", 502)}, [run_(1)], {}),
        # a run without its check suite, or whose suite has no workflow run, or two, or one still going
        ({notes(1): []}, [run_(1, suite=None)], {}),
        ({notes(1): [], RUNS: {"workflow_runs": []}}, [run_(1)], {}),
        ({notes(1): [], RUNS: {"workflow_runs": [workflow(50, 1), workflow(51, 1)]}}, [run_(1)], {}),
        ({notes(1): [], RUNS: {"workflow_runs": [{**workflow(50, 1), "id": "x"}]}}, [run_(1)], {}),
        ({notes(1): [], RUNS: {"workflow_runs": [{**workflow(50, 1), "run_attempt": 0}]}}, [run_(1)], {}),
        # an ID out of form names no workflow run; red before, also for a suite out of form (`hubfacts.ODD_SUITE`)
        ({notes(1): [], RUNS: {"workflow_runs": [{**workflow(50, 1), "id": True}]}}, [run_(1)], {}),
        ({notes(1): [], RUNS: {"workflow_runs": [workflow(0, 1)]}}, [run_(1)], {}),
        ({notes(1): [], RUNS: {"workflow_runs": [workflow(50, 0)]}}, [run_(1, suite=0)], {}),
        ({notes(1): [], RUNS: {"workflow_runs": [workflow(2**63, 1)]}}, [run_(1)], {}),
        # a suite out of form equals none of a check run (red before), and its run may be a second one of any suite
        *(
            ({notes(1): [], RUNS: {"workflow_runs": [*more, {**workflow(51, 1), **odd}]}}, [run_(1)], {})
            for odd in ({"check_suite_id": True}, {"check_suite_id": 1.0})
            for more in ([], [workflow(50, 1)])
        ),
        ({notes(1): [], RUNS: GitHubAppError("unavailable", 502)}, [run_(1)], {}),
        # something else is red as well: the model has to look anyway
        ({notes(1): []}, [run_(1)], {"merge_runs": [run_(9, suite=None)]}),
        ({notes(1): []}, [run_(1)], {"statuses": [{"context": "agent/ci", "state": "error"}]}),
        # only a red status: nothing to re-run
        ({}, [], {"statuses": [{"context": "agent/ci", "state": "failure"}]}),
        # only a run of the merge commit
        ({}, [], {"merge_runs": [run_(9, suite=None)]}),
        # a red run without an ID is no run the hub can name
        ({}, [{**run_(1), "id": None}], {}),
    ],
)
def test_nothing_is_re_run_where_the_model_has_to_look(
    answers: dict[str, Any], head_runs: list[dict[str, Any]], change: dict[str, Any]
) -> None:
    found = triage(Answers(answers), head_runs, **change)
    assert (found["red"], found["rerun"], found["going"]) == (True, [], False)


@pytest.mark.parametrize(
    ("annotations", "change"),
    [
        ([], {"statuses": [{"context": "agent/ci", "state": "failure"}]}),
        ([], {"merge_runs": [run_(9, suite=None)]}),
        ([{"title": "review 1", "message": "no Review 1 comment"}], {}),
    ],
    ids=["a red status", "a red run of the merge commit", "a gate"],
)
def test_the_attempts_are_named_where_nothing_is_re_run(
    annotations: list[dict[str, Any]], change: dict[str, Any]
) -> None:
    """Red on the old state: the triage said nothing of an attempt 2 that failed beside another red check, so a job
    `rerun` lost with its session came again for attempt 1 (ADR-4700)."""
    odd = [{**workflow(70, 3), "id": "x"}, {**workflow(80, 4), "run_attempt": None}, "x"]
    read = Answers({notes(1): annotations, RUNS: {"workflow_runs": [workflow(60, 2), workflow(50, 1, 2), *odd]}})
    found = triage(read, [run_(1)], **change)
    assert (found["rerun"], found["going"], found["attempts"]) == ([], False, [[50, 2], [60, 1]])
    read.answers[RUNS] = GitHubAppError("unavailable", 502)
    assert "attempts" not in triage(read, [run_(1)], **change)  # nobody knows them, which is not that there are none


def test_the_verdicts_are_no_red_runs_and_are_not_read() -> None:
    read = Answers()
    found = triage(read, [run_(1, name="agent/approval")])
    assert found == {"stale": 0, "red": False, "checks": "none", "rerun": [], "going": False}
    assert read.reads == []
    assert triage(read, [], statuses=[{"context": "agent/approval", "state": "failure"}])["red"] is False


def test_the_lifecycle_and_the_ignored_suites_decide_checks_as_for_auto_merge() -> None:
    read = Answers()
    assert triage(read, [run_(1, "success")], lifecycle="pending")["checks"] == "pending"
    assert triage(read, [run_(1, "success")], lifecycle="failure")["checks"] == "failure"  # runs that did not read
    assert triage(read, [run_(1, "success")], lifecycle="success", names=("lint",))["checks"] == "pending"
    assert triage(read, [run_(1, "success")], lifecycle="success", names=("check",))["checks"] == "success"
    assert triage(read, [run_(1, "success")], ignored=None)["checks"] == "failure"  # the ignored suites did not read
    ignored = [run_(1, "success"), run_(2, "cancelled", suite=7)]
    assert triage(read, ignored, ignored=frozenset({7}))["checks"] == "success"  # a run of an ignored workflow
    assert triage(read, ignored)["checks"] == "failure"


def test_at_most_reads_annotations_per_build() -> None:
    runs = [run_(ident, suite=ident) for ident in range(1, checks.READS + 3)]
    read = Answers({notes(ident): [] for ident in range(1, checks.READS + 3)})
    read.answers[RUNS] = {"workflow_runs": [workflow(100 + ident, ident) for ident in range(1, checks.READS + 3)]}
    found = triage(read, runs)
    assert len([path for path in read.reads if path.endswith("/annotations")]) == checks.READS
    assert found["rerun"] == []  # the runs beyond the bound are unread: never re-run


LOST = "The self-hosted runner lost communication with the server. Verify the machine is running."
SHUTDOWN = "The runner has received a shutdown signal."
STOPPED = "The operation was canceled."
FAILED_STEP = "Process completed with exit code 1."
SIGNALLED = "Process completed with exit code 143."


@pytest.mark.parametrize(
    ("conclusion", "messages", "outside"),
    [
        ("startup_failure", [], True),
        ("failure", [LOST], True),
        ("failure", [SHUTDOWN, SIGNALLED], True),
        ("failure", ["The job was not acquired by Runner of type hosted even after multiple attempts"], True),
        ("failure", ["GitHub Actions has encountered an internal error when running your job."], True),
        ("cancelled", [SHUTDOWN, STOPPED], True),
        ("cancelled", [STOPPED], True),
        # a step failed by itself: a failing test, whatever happened to the runner afterwards
        ("failure", [FAILED_STEP], False),
        ("failure", [LOST, FAILED_STEP], False),
        ("cancelled", [STOPPED, FAILED_STEP], False),
        ("failure", [STOPPED], False),
        ("failure", [SIGNALLED], False),  # a signal alone proves no runner's end
        ("failure", ["assert 1 == 2"], False),
        ("failure", [], False),
        # somebody, or a newer run, cancelled it
        ("cancelled", ["The run was canceled by @dev-one.", STOPPED], False),
        ("cancelled", ["Canceling since a higher priority waiting request for 'x' exists", STOPPED], False),
        ("cancelled", [], False),
    ],
)
def test_only_a_proven_failure_of_the_runner_or_of_github_is_outside_the_change(
    conclusion: str, messages: list[str], outside: bool
) -> None:
    assert checks.outside(conclusion, messages) is outside


def test_the_runs_a_time_limit_and_a_runner_ended_are_named_apart() -> None:
    limit = "The job running on runner x has exceeded the maximum execution time of 20 minutes."
    read = Answers(
        {
            notes(1): [{"message": limit}, {"message": STOPPED}],
            notes(2): [{"message": LOST}, {"message": None}, "x"],
            notes(3): [{"message": FAILED_STEP}],
            notes(4): {"not": "a list"},
            notes(6): [],
        }
    )
    red = [run_(1, "cancelled"), run_(2), run_(3), run_(4), run_(5), run_(6, "startup_failure")]
    others = [run_(7, "success"), run_(8, name="agent/approval"), {**run_(9), "id": None}, run_(10, "timed_out")]

    def ended(runs: list[dict[str, Any]]) -> dict[str, list[int]]:
        return asyncio.run(checks.ended_outside(read, REPO, runs, VERDICTS))

    assert ended([*red, *others]) == {"time_limit": [1], "runner": [2, 6]}
    assert read.reads == [notes(ident) for ident in range(1, 7)]
    assert ended([run_(3)]) == {"time_limit": []}  # the kept facts stay as they were without one
    read.reads.clear()
    ended([run_(ident) for ident in range(1, checks.READS + 3)])
    assert len(read.reads) == checks.READS
    read.answers[notes(1)] = GitHubAppError("rate_limited", 403)
    with pytest.raises(GitHubAppError, match="rate_limited"):
        ended(red)


class Paged(Answers):
    """GitHub as it pages: of a list only the first page, as long as the caller asked for."""

    async def get(self, path: str, params: Any = None) -> Any:
        return self._found(path)[: int(params["per_page"])]


BY_A_PERSON = {"message": "The run was canceled by @dev-one."}


@pytest.mark.parametrize(
    ("first", "named"),
    [
        (STOPPED, {"time_limit": [], "runner": [1]}),
        ("The job has exceeded the maximum execution time of 20 minutes.", {"time_limit": [1]}),
    ],
)
def test_a_run_whose_annotations_fill_the_page_is_not_started_again(first: str, named: dict[str, list[int]]) -> None:
    """The person's cancellation stands on the second page. Red before: the run was named as ended from outside, so the
    hub started again what a person had cancelled."""
    page = [{"message": first}, *({"message": f"note {number}"} for number in range(1, checks.ANNOTATIONS))]
    read = Paged({notes(1): [*page, BY_A_PERSON]})

    def ended() -> dict[str, list[int]]:
        return asyncio.run(checks.ended_outside(read, REPO, [run_(1, "cancelled")], VERDICTS))

    assert ended() == {"time_limit": []}
    read.answers[notes(1)] = page  # exactly one page: the hub cannot tell that nothing follows
    assert ended() == {"time_limit": []}
    read.answers[notes(1)] = page[:-1]  # all of them were read
    assert ended() == named


LIMIT = {"message": "The job has exceeded the maximum execution time of 20 minutes."}
NEWER_RUN = {"message": "Canceling since a higher priority waiting request for 'x' exists"}


@pytest.mark.parametrize("cancelled", [BY_A_PERSON, NEWER_RUN])
@pytest.mark.parametrize("other", [LIMIT, {"message": LOST}])
def test_a_cancelled_run_is_not_started_again_whatever_else_ended_it(
    cancelled: dict[str, str], other: dict[str, str]
) -> None:
    """Red before for the time limit: it was asked first, so the cancellation beside it did not count."""
    for page in ([cancelled, other], [other, cancelled]):
        read = Answers({notes(1): page})
        assert asyncio.run(checks.ended_outside(read, REPO, [run_(1, "cancelled")], VERDICTS)) == {"time_limit": []}


def test_a_plain_failure_whose_annotations_fill_the_page_is_not_re_run() -> None:
    """What makes the run one that is never re-run stands on the second page. Red before: it was re-run."""
    page = [{"message": f"note {number}"} for number in range(checks.ANNOTATIONS)]
    read = Paged({notes(1): [*page, {"title": "review 1", "message": "no Review 1 comment names the head"}]})
    read.answers[RUNS] = {"workflow_runs": [workflow(50, 1)]}
    assert triage(read, [run_(1)])["rerun"] == []
    read.answers[notes(1)] = page[:-1]
    assert triage(read, [run_(1)])["rerun"] == [[50, 1]]
    read.answers[notes(1)] = [{"title": "ci after review 1", "message": MOVED}, *page]
    assert triage(read, [run_(1)])["stale"] == 1  # what the page says is proven, however much follows


@pytest.mark.parametrize("path", [notes(1), RUNS])
def test_the_budget_holds_the_triage(path: str) -> None:
    read = Answers({notes(1): [], RUNS: {"workflow_runs": [workflow(50, 1)]}})
    read.answers[path] = GitHubAppError("rate_limited", 403)
    with pytest.raises(GitHubAppError, match="rate_limited"):
        triage(read, [run_(1)])
