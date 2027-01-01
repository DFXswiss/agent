"""The verdict on the rows of the heavy runs, from the run that judged them (`agent_hub.automerge.heavyrows`, ADR-3478):
what counts, what is unjudged and what owes none, and the facts of the build that follow it up to the coordinator's
next step, with the real gate rule of the light checks."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
import yaml

from agent_hub.automerge import heavyrows, heldchecks, hubfacts
from agent_hub.automerge.conditions import Conditions, first_missing, ready_wanted
from agent_hub.automerge.rules import checks, gate
from agent_hub.coordinator import checks as coordinator_checks
from agent_hub.coordinator import machine, store
from agent_hub.operations import readying
from agent_hub.prflow import facts as prflow_facts
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform import dispatch_status
from tests.platform.hub.automerge import test_decision as decisions
from tests.platform.hub.automerge.test_hubfacts_build import (
    CONFIG,
    HEAD,
    NOW,
    NUMBER,
    REPO,
    Answers,
    Rules,
    pull,
    rules,
    run_,
    world,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.coordinator import test_machine as machines

__all__ = ["rules"]

ROOT = Path(__file__).resolve().parents[4]
PATH, JOB = heavyrows.WORKFLOW, heavyrows.JOB
CHECK = ".github/workflows/check.yml"
RUNS, LIGHT = f"/repos/{REPO}/actions/runs", f"/repos/{REPO}/commits/{HEAD}/check-runs"
STATUSES = f"/repos/{REPO}/commits/{HEAD}/status"
NOTES = f"/repos/{REPO}/check-runs/22/annotations"


def note(level: str, title: str = checks.HEAVY_ROWS) -> dict[str, Any]:
    return {"annotation_level": level, "title": title, "message": "x"}


START, LATER, LAST = (f"2026-12-15T{hour}:00:00Z" for hour in (10, 11, 12))


def attempt(ident: int, started: str | None = START, **more: Any) -> dict[str, Any]:
    """The job `JOB` in one attempt of its workflow run: a copy keeps the start of the original."""
    return {**run_(JOB, ident=ident, **more), "started_at": started}


@pytest.fixture
def owing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check stands in the workflow the lifecycle of the tests requires, and GitHub's two lists differ as they do:
    `read.answers["late"]` holds the IDs only the second list has, `read.answers["lost"]` those it lacks. A run of the
    light workflow has as many attempts as jobs, and the last one by ID is the job of its latest attempt, unless
    `read.answers["attempts"]` names the attempt of a suite's run and that attempt's jobs."""
    monkeypatch.setattr(heavyrows, "WORKFLOW", CHECK)
    items = Answers.items

    async def listed(self: Answers, path: str, *, params: Any = None, **more: Any) -> Any:
        """GitHub's list of check runs: the newest attempt of each job and workflow run, or with `filter=all` all."""
        jobs: dict[Any, list[int]] = {}
        for one in self.answers[LIGHT]["check_runs"] if isinstance(self.answers[LIGHT], dict) else ():
            if isinstance(one, dict) and one["name"] == JOB:
                jobs.setdefault((one["check_suite"] or {}).get("id"), []).append(one["id"])
        latest = {suite: (len(ids), [max(ids)]) for suite, ids in jobs.items()} | self.answers.get("attempts", {})
        if path.endswith("/jobs"):
            suite, number = int(path.split("/")[-4]), int(path.split("/")[-2])  # a run has the ID of its suite here
            kept = latest.get(suite, (1, []))[1]
            if isinstance(kept, Exception):
                raise kept
            return [
                one if isinstance(one, (str, dict)) else {"id": one, "name": JOB, "run_attempt": number} for one in kept
            ]
        found = await items(self, path, params=params, **more)
        if path == RUNS:
            asked = (params or {}).get("check_suite_id")
            hidden = self.answers.get("unlisted", [])
            if asked is not None:
                return [run for run in [*found, *hidden] if run["check_suite_id"] == asked]
            return [{**run, "run_attempt": latest.get(run["check_suite_id"], (1, []))[0]} for run in found]
        if path != LIGHT:
            return found
        if params and params.get("filter") == "all":
            lost = self.answers.get("lost", ())
            listed = [run for run in found if not isinstance(run, dict) or run["name"] == params["check_name"]]
            return [
                run
                for run in listed
                if not isinstance(run, dict) or (run["status"] == params["status"] and run["id"] not in lost)
            ]
        early = [run for run in found if isinstance(run, dict) and run["id"] not in self.answers.get("late", ())]
        newest = {
            (run["name"], (run["check_suite"] or {}).get("id")): run
            for run in sorted(early, key=lambda run: int(run["id"]))
        }
        return list(newest.values())

    monkeypatch.setattr(Answers, "items", listed)


def judged(notes: Any, *, conclusion: str = "success", status: str = "completed") -> Answers:
    """The head with its light workflow, whose job `JOB` (ID 22) has the annotations `notes`."""
    read = world()
    old, last = attempt(21, conclusion="failure"), attempt(22, LATER, conclusion=conclusion, status=status)
    read.answers[LIGHT] = {"check_runs": [run_("check"), last, old]}
    read.answers[NOTES] = notes
    read.answers[f"/repos/{REPO}/check-runs/21/annotations"] = [note("failure")]
    return read


def built(read: Answers, *, triage: bool = False, asked: bool = True) -> dict[str, Any]:
    """The facts of the head in a repository whose setting asks for the verdict, or with `asked` false does not."""
    build = hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=triage, verified_rows=asked)
    return asyncio.run(build).facts


def rows(read: Answers) -> str | None:
    """`heavyrows.state` over the lists of `read`."""

    async def asked() -> str | None:
        listed = await hubfacts.check_lists(read, REPO, HEAD)
        runs = await hubfacts.workflow_runs(read, REPO, HEAD, NUMBER)
        found = read.pulls[0]
        return await heavyrows.state(read, REPO, found, HEAD, asked=True, head_runs=listed and listed[0], runs=runs)

    return asyncio.run(asked())


def test_the_job_and_the_title_are_those_of_the_workflow() -> None:
    """The hub reads what the workflow writes: the file, the name of the job and the title of the annotation."""
    job = yaml.safe_load((ROOT / PATH).read_text(encoding="utf-8"))["jobs"]["platform"]
    [step] = [step for step in job["steps"] if step.get("name") == dispatch_status.LISTS_STEP]
    assert job["name"] == JOB
    assert '"::$level title=$context::$description"' in step["run"]
    assert dispatch_status.ROWS_CONTEXT == checks.HEAVY_ROWS


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    ("notes", "found"),
    [
        ([note("notice"), note("warning", "response times check")], "success"),
        ([note("warning")], "open"),  # a run has no row yet: no result, neither red nor green
        ([note("failure")], "failure"),  # `::error`: a run failed, or the script could not judge
        ([note("notice"), note("warning")], "open"),
        ([note(cast(Any, None))], "pending"),  # no documented level is no verdict: neither open nor green
        ([note("error")], "pending"),
        ([note("warning"), note("debug")], "pending"),
        ([{"title": checks.HEAVY_ROWS, "message": "x"}], "pending"),
        ([note("warning"), note("failure")], "failure"),
        ([], "pending"),
        ([note("notice", "another")], "pending"),
        (["no annotation"], "pending"),
        ({"message": "no list"}, "pending"),
        (GitHubAppError("unavailable", 502), "pending"),
    ],
)
def test_the_annotations_of_the_newest_job_decide(notes: Any, found: str) -> None:
    read = judged(notes)
    read.files[CHECK] = f"title: {checks.HEAVY_ROWS}"
    assert rows(read) == found


@pytest.mark.usefixtures("owing")
def test_only_a_job_of_the_light_workflow_at_the_head_counts() -> None:
    """A run of the same name from another workflow, a job that runs and a head without the job prove nothing."""
    assert rows(judged([note("notice")], status="in_progress")) == "pending"
    foreign = judged([note("notice")])
    foreign.answers[LIGHT] = {"check_runs": [run_(JOB, suite=77, ident=22), run_(JOB, suite=None, ident=23)]}
    assert rows(foreign) == "pending"
    assert rows(world()) == "pending"
    unread: list[dict[str, Any]] = [
        {"head_runs": None, "runs": []},
        {"head_runs": [], "runs": None},
        {"head_runs": [], "runs": []},
    ]
    for lists in unread:
        state = heavyrows.state(world(), REPO, pull(), HEAD, asked=True, **lists)
        assert asyncio.run(state) == "pending", lists


@pytest.mark.usefixtures("owing")
def test_a_branch_older_than_the_check_owes_no_verdict() -> None:
    """Only a job that passed without the annotation, and whose own workflow does not name the check, says that."""
    old = judged([])
    old.files[CHECK] = "name: check"
    assert rows(old) is None
    old.files[CHECK] = None  # no file at the head: not proven
    assert rows(old) == "pending"
    old.files[CHECK] = GitHubAppError("unavailable", 502)
    assert rows(old) == "pending"
    red = judged([], conclusion="failure")
    red.files[CHECK] = "name: check"
    assert rows(red) == "pending"


@pytest.mark.parametrize("ident", [0, -1, 2**63, True, "21"])
def test_an_attempt_without_an_id_in_form_is_none(ident: Any) -> None:
    """Red before for a number: one too large stood as the last job of its second."""
    assert heavyrows._attempt(attempt(21)) is not None
    assert heavyrows._attempt({**attempt(21), "id": ident}) is None
    assert heavyrows._attempt({**attempt(21), "check_suite": {"id": ident}}) is None


def rerun(*earlier: dict[str, Any], notes: Any, newest: dict[str, Any] | None = None) -> Answers:
    """The head after a re-run of its failed jobs: `newest`, by default a copy without annotations, and the jobs
    `earlier`, whose annotations are `notes`, but those of the job 20: none."""
    read = judged([])
    read.files[CHECK] = f"title: {checks.HEAVY_ROWS}"
    read.answers[LIGHT] = {"check_runs": [run_("check"), newest or attempt(22), *earlier]}
    read.answers[f"/repos/{REPO}/check-runs/21/annotations"] = notes
    read.answers[f"/repos/{REPO}/check-runs/20/annotations"] = [note("notice")]
    return read


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    ("notes", "found"),
    [
        ([note("notice")], "success"),
        ([note("failure")], "failure"),
        ([note("warning")], "open"),
        ([], "success"),  # a copy of a copy: the original is one attempt further back
        (GitHubAppError("unavailable", 502), "pending"),
    ],
)
def test_a_copied_job_says_what_its_original_said(notes: Any, found: str) -> None:
    """A re-run of only the failed jobs lists the job that passed anew, without its annotations."""
    assert rows(rerun(attempt(21), attempt(20), notes=notes)) == found


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    "other",
    [
        attempt(21, suite=77),  # another workflow run
        attempt(21, "2026-12-15T09:00:00Z"),  # a job that ran by itself
        attempt(21, None),
        attempt(21, conclusion="failure"),
        attempt(23),  # no earlier one
        {**attempt(21), "name": "another job"},
    ],
)
def test_only_the_very_job_a_copy_was_made_of_speaks_for_it(other: dict[str, Any]) -> None:
    newest = attempt(24) if other["id"] == 23 else None
    read = rerun(other, notes=[note("notice")], newest=newest)
    if newest is not None:
        read.answers[f"/repos/{REPO}/check-runs/24/annotations"] = []
        read.answers[f"/repos/{REPO}/check-runs/23/annotations"] = []
    assert rows(read) == "pending"


@pytest.mark.usefixtures("owing")
def test_a_copy_proves_nothing_without_the_attempts_of_its_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The attempts are asked for by name and status, so no mirror without start times answers; a list that does not
    read proves nothing, and a failure that holds the reader is raised."""
    asked: list[Any] = []
    items = Answers.items

    def answering(code: str) -> None:
        async def listed(self: Answers, path: str, *, params: Any = None, **more: Any) -> Any:
            if params and "filter" in params:
                asked.append((path, params))
                raise GitHubAppError(code, 403)
            return await items(self, path, params=params, **more)

        monkeypatch.setattr(Answers, "items", listed)

    answering("unavailable")
    assert rows(rerun(attempt(21), notes=[note("notice")])) == "pending"
    assert asked == [(LIGHT, {"check_name": JOB, "filter": "all", "status": "completed"})]
    kept = cast(Any, SimpleNamespace(runs=(), statuses=()))
    mirror = heldchecks.Head(REPO, NUMBER, HEAD, kept, whole=True)
    assert mirror.answer(LIGHT, (("check_name", JOB), ("filter", "all"))) == []
    assert mirror.answer(LIGHT, tuple(asked[0][1].items())) is None
    answering("rate_limited")
    with pytest.raises(GitHubAppError):
        rows(rerun(attempt(21), notes=[note("notice")]))


GREEN, RED = [note("notice")], [note("failure")]
OTHER = {"id": 90, "name": "check", "run_attempt": 2}
"""Another job of the second attempt of a run."""


def two_runs(*listed: tuple[dict[str, Any], Any], second: str | None = "success", **lists: Any) -> Answers:
    """The head with two runs of its light workflow, of the check suites 1 and 2: every attempt of the job with its
    annotations. The list of the latest runs names the highest ID of each suite, as GitHub's does. `second` is how the
    second run ended, None while it goes; `lists` as `owing` reads them (`late`, `lost`)."""
    read = judged([])
    read.files[CHECK] = f"title: {checks.HEAVY_ROWS}"
    [run] = [one for one in read.answers[RUNS]["workflow_runs"] if one["path"] == CHECK]
    ended = {"status": "in_progress" if second is None else "completed", "conclusion": second}
    read.answers[RUNS] = {"workflow_runs": [run, {**run, "id": 2, "check_suite_id": 2, **ended}]}
    read.answers.update(lists)
    read.answers[LIGHT] = {"check_runs": [one for one, _notes in listed]}
    for one, notes in listed:
        read.answers[f"/repos/{REPO}/check-runs/{one['id']}/annotations"] = notes
    return read


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    ("first", "second", "copied", "found"),
    [
        (GREEN, RED, [], "failure"),
        (GREEN, RED, GREEN, "failure"),  # a copy that kept its annotations
        (RED, GREEN, [], "success"),
        (RED, GREEN, RED, "success"),
        (GREEN, [], [], "pending"),  # the last job has no verdict, and no other run speaks for it
    ],
)
def test_the_job_that_ran_last_decides_and_never_a_later_copy(first: Any, second: Any, copied: Any, found: str) -> None:
    """Review 1 of #3595 at 3ad6455a: run A judged the rows, then run B, then the failed jobs of run A ran again, so the
    copy of its job has the highest ID."""
    jobs = (attempt(21), first), (attempt(31, LATER, suite=2), second), (attempt(41), copied)
    assert rows(two_runs(*jobs)) == found


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("copied", [[], GREEN])
def test_a_copy_with_a_start_of_its_own_never_turns_the_rows_green(copied: Any) -> None:
    """GitHub does not document that a copy keeps the start of its original."""
    copy = attempt(41, LAST), copied
    red = attempt(31, LATER, suite=2), RED
    assert rows(two_runs((attempt(21), GREEN), red, copy)) == "pending"
    unread = attempt(31, LATER, suite=2), GitHubAppError("unavailable", 502)
    assert rows(two_runs((attempt(21), GREEN), unread, copy)) == "pending"
    many = [
        (attempt(100 + second, f"2026-12-15T11:00:{second:02}Z", suite=2), GREEN)
        for second in range(1 + coordinator_checks.READS)
    ]
    assert rows(two_runs((attempt(21), GREEN), *many, copy)) == "pending"  # more than one build reads
    alone = judged(copied)  # one workflow run: without annotations nobody can tell what the copy was made of
    alone.files[CHECK] = f"title: {checks.HEAVY_ROWS}"
    alone.answers[LIGHT] = {"check_runs": [attempt(21), attempt(22, LAST)]}
    alone.answers[f"/repos/{REPO}/check-runs/21/annotations"] = GREEN
    assert rows(alone) == ("success" if copied else "pending")


@pytest.mark.usefixtures("owing")
def test_a_run_started_anew_ends_a_red_verdict() -> None:
    """A new run has no earlier attempt, so it is no copy; and a run that judged the rows green disputes nothing."""
    red = attempt(21), RED
    assert rows(two_runs(red, (attempt(31, LATER, suite=2), GREEN))) == "success"
    again = attempt(41, LAST), GREEN
    assert rows(two_runs((attempt(21), GREEN), (attempt(31, LATER, suite=2), GREEN), again)) == "success"


@pytest.mark.usefixtures("owing")
def test_two_runs_say_nothing_while_one_goes_or_without_their_starts() -> None:
    going: Any = attempt(31, LATER, suite=2, status="in_progress"), []
    assert rows(two_runs((attempt(21), GREEN), going, (attempt(41), GREEN))) == "pending"
    assert rows(two_runs((attempt(21), GREEN), (attempt(31, None, suite=2), GREEN))) == "pending"


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    ("notes", "second", "lists", "found"),
    [
        (RED, "success", {"late": {31}}, "failure"),  # the newer run's red verdict, which the first list lacked
        (GREEN, "success", {"late": {31}}, "success"),
        (RED, "success", {"late": {31}, "lost": {31}}, "pending"),  # neither list has its job
        (GREEN, "failure", {"late": {31}, "lost": {31}}, "pending"),
        (GREEN, None, {"late": {31}, "lost": {31}}, "pending"),  # it goes and has no job yet
        (GREEN, "cancelled", {"late": {31}, "lost": {31}}, "success"),  # it ended before it had a job
        (RED, "cancelled", {"late": {31}}, "failure"),  # it had one before it was cancelled
        (RED, "success", {"lost": {31}}, "pending"),  # the second list lacks a job the first one named
        (GREEN, "success", {"lost": {21}}, "pending"),
    ],
)
def test_an_old_green_job_never_wins_while_a_list_lacks_a_newer_one(
    notes: Any, second: str | None, lists: Any, found: str
) -> None:
    """Both reviews of #3595: GitHub answers its lists one after the other, so each can lack what the other names. The
    job 21 of the first run judged the rows green."""
    jobs = (attempt(21), GREEN), (attempt(31, LATER, suite=2), notes)
    assert rows(two_runs(*jobs, second=second, **lists)) == found


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    ("second", "copied", "found"),
    [(RED, [], "pending"), (RED, GREEN, "pending"), (GREEN, [], "success"), (GREEN, GREEN, "success")],
)
def test_two_jobs_of_one_second_are_no_order(second: Any, copied: Any, found: str) -> None:
    """Review 1 of #3595: the copy of the first job wins the tie by its ID, not because it judged the rows later."""
    jobs = (attempt(21), GREEN), (attempt(31, suite=2), second)
    assert rows(two_runs(*jobs, (attempt(41), copied))) == found
    if second is GREEN:
        assert rows(two_runs(*jobs)) == "success"
    assert rows(two_runs((attempt(21), RED), (attempt(31, suite=2), GREEN))) == "pending"


@pytest.mark.usefixtures("owing")
def test_only_a_new_run_ends_an_uncertain_order() -> None:
    """The way out ADR-3478 and step 1c of the fix job name: another full re-run of the first run leaves it as it is."""
    uncertain = (attempt(21), GREEN), (attempt(31, LATER, suite=2), RED), (attempt(41, LAST), GREEN)
    assert rows(two_runs(*uncertain)) == "pending"
    assert rows(two_runs(*uncertain, (attempt(51, "2026-12-15T13:00:00Z"), GREEN))) == "pending"
    read = two_runs(*uncertain, (attempt(61, "2026-12-15T14:00:00Z", suite=3), GREEN))
    run = read.answers[RUNS]["workflow_runs"][0]
    read.answers[RUNS]["workflow_runs"].append({**run, "id": 3, "check_suite_id": 3})
    assert rows(read) == "success"


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    ("attempts", "lists", "found"),
    [
        ((3, [23]), {"late": {23}}, "failure"),  # the second list names the newer red job, and it is the latest
        ((2, [22]), {"late": {23}}, "pending"),  # the run list is of the attempt before: the red job is not its last
        ((1, []), {"late": {23}}, "pending"),  # and here of the first attempt
        ((3, [23]), {"late": {23}, "lost": {23}}, "pending"),  # no list has the job of the latest attempt
        ((3, []), {"late": {23}}, "pending"),  # nor does the list of its jobs
        ((3, ["no job"]), {"late": {23}}, "pending"),
        ((3, [23, 24]), {"late": {23}}, "pending"),
        ((3, GitHubAppError("unavailable", 502)), {"late": {23}}, "pending"),
    ],
)
def test_a_copy_never_hides_a_newer_job_of_its_own_run(attempts: Any, lists: Any, found: str) -> None:
    """Review 2 of #3793, the first probe: 21 judged the rows green, 22 is its copy without annotations and 23 ran anew
    and judged them red. The green original decided."""
    read = rerun(attempt(21), attempt(23, LATER), notes=GREEN)
    read.answers[f"/repos/{REPO}/check-runs/23/annotations"] = RED
    read.answers.update(lists, attempts={1: attempts})
    assert rows(read) == found


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("listed", [{}, {"late": {21}}])
def test_a_job_of_the_first_attempt_never_speaks_for_the_second(listed: Any) -> None:
    """Review 2 of #3793, the second probe and the regression: the run ended its second attempt, and the lists hold only
    the green job of the first, in the first list or, where that one had none, in the second alone."""
    read = rerun(notes=GREEN, newest=attempt(21))
    read.answers.update(listed, attempts={1: (2, [22])})
    assert rows(read) == "pending"
    read.answers["attempts"] = {1: (2, [])}
    assert rows(read) == "pending"
    read.answers["attempts"] = {1: (None, [])}  # GitHub does not name the attempt
    assert rows(read) == "pending"
    read.answers["attempts"] = {1: (1, [])}
    assert rows(read) == "success"


@pytest.mark.usefixtures("owing")
def test_an_attempt_that_ended_without_the_job_proves_nothing_and_disputes_what_it_judged() -> None:
    """The second attempt of the run was cancelled before it had a job: what the first judged is no verdict of the head,
    and only a green one of another run that started later is."""
    read = two_runs((attempt(21), GREEN), (attempt(31, LATER, suite=2), GREEN), second="cancelled")
    read.answers["attempts"] = {2: (2, [])}
    assert rows(read) == "pending"
    for notes, found in ((GREEN, "success"), (RED, "failure")):
        read = two_runs((attempt(31, LATER, suite=2), RED), (attempt(41, LAST), notes), second="cancelled")
        read.answers["attempts"] = {2: (2, [])}
        assert rows(read) == found


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("late", [set(), {31}])
@pytest.mark.parametrize(
    ("run", "found"),
    [
        ({"path": CHECK}, "pending"),  # the list of the runs is behind: this one judged the rows as well
        ({"path": CHECK, "pull_requests": [{"number": NUMBER}]}, "pending"),
        ({"path": CHECK, "pull_requests": [{"number": 99}]}, "success"),  # the same head of another pull request
        ({"path": ".github/workflows/other.yml"}, "success"),
        (None, "pending"),  # GitHub names no run of the suite yet: that proves no other app
    ],
)
def test_a_job_whose_run_the_list_lacks_is_told_by_its_suite(run: Any, late: set[int], found: str) -> None:
    """Review 2 of #3793, the third probe: a job of the name in a suite the list of the runs did not name was left out,
    whatever workflow it was of. In the second list (`late`) it shows only where the hub reads that one."""
    read = rerun(attempt(21), attempt(31, LATER, suite=77), notes=GREEN)
    read.answers["late"] = late
    read.answers[f"/repos/{REPO}/check-runs/31/annotations"] = RED
    read.pulls = [{**read.pulls[0], "number": NUMBER}]
    read.answers["unlisted"] = [] if run is None else [{"pull_requests": [], **run, "check_suite_id": 77}]
    assert rows(read) == found


@pytest.mark.usefixtures("owing")
def test_a_suite_nobody_can_tell_holds_the_verdict() -> None:
    def beside(*suites: int | None) -> Answers:
        read = judged(GREEN)
        more = [run_(JOB, suite=suite, ident=100 + place) for place, suite in enumerate(suites)]
        read.answers[LIGHT] = {"check_runs": [run_("check"), attempt(22), *more]}
        return read

    assert rows(beside(77)) == "pending"  # an empty answer: the list of the runs may be behind
    assert rows(beside(None)) == "pending"
    odd = beside(0)  # an ID out of form: an answer for it, here a run of another workflow, proves nothing
    odd.answers["unlisted"] = [{"path": ".github/workflows/other.yml", "pull_requests": [], "check_suite_id": 0}]
    assert rows(odd) == "pending"
    assert rows(beside(*range(70, 71 + coordinator_checks.READS))) == "pending"  # more than one build reads
    unread = beside(77)
    items = unread.items

    async def listed(path: str, *, params: Any = None, **more: Any) -> Any:
        if path == RUNS and params and "check_suite_id" in params:
            raise GitHubAppError(code, 403)
        return await items(path, params=params, **more)

    cast(Any, unread).items = listed
    code = "unavailable"
    assert rows(unread) == "pending"
    code = "rate_limited"
    with pytest.raises(GitHubAppError):
        rows(unread)


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("late", [set(), {31}])
@pytest.mark.parametrize(
    ("app", "found"),
    [
        ({"id": 1, "slug": "someone"}, "success"),  # its app says that no workflow run posted it
        ({"id": 15368, "slug": "github-actions"}, "pending"),
        ({"id": 1, "slug": None}, "pending"),
        ({"id": 1, "slug": ""}, "pending"),
        ("someone", "pending"),
        (None, "pending"),
    ],
)
def test_only_the_app_a_job_names_proves_it_another_one_s(app: Any, late: set[int], found: str) -> None:
    """Review 2 of #4351: the red job 31 of a run no list named yet was taken for another app's, so the green job 21
    decided until GitHub showed the run."""
    read = rerun(attempt(21), {**attempt(31, LATER, suite=77), "app": app}, notes=GREEN)
    read.answers["late"] = late
    read.answers[f"/repos/{REPO}/check-runs/31/annotations"] = RED
    assert rows(read) == found


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize(
    ("newest", "found"),
    [
        (RED, "pending"),  # the later job judged the rows red after the green one of the same second
        ([note("warning")], "pending"),
        (GREEN, "success"),
        ([], "success"),  # a copy without annotations: its original speaks
        (GitHubAppError("unavailable", 502), "pending"),
    ],
)
def test_the_latest_job_of_another_run_speaks_before_its_original(newest: Any, found: str) -> None:
    """Review 2 of #4351: the job 32 of the second run started in the second of the green 31, so it was taken for a copy
    of it although its annotation was red, and the green 41 of the first run decided."""
    second = (attempt(31, suite=2), GREEN), (attempt(32, suite=2), newest)
    assert rows(two_runs((attempt(21), GREEN), *second, (attempt(41), GREEN))) == found
    older: list[tuple[dict[str, Any], Any]] = [
        (attempt(30, suite=2), GREEN),
        (attempt(31, suite=2), newest),
        (attempt(32, suite=2), []),
    ]
    assert rows(two_runs((attempt(21), GREEN), *older, (attempt(41), GREEN))) == found


@pytest.mark.usefixtures("owing")
def test_the_jobs_of_other_runs_are_read_up_to_one_bound() -> None:
    copies: list[tuple[dict[str, Any], Any]] = [
        (attempt(100 + count, suite=2), []) for count in range(coordinator_checks.READS)
    ]
    first, last = (attempt(21), GREEN), (attempt(900), GREEN)
    assert rows(two_runs(first, (attempt(31, suite=2), GREEN), *copies[1:], last)) == "success"
    assert rows(two_runs(first, (attempt(31, suite=2), GREEN), *copies, last)) == "pending"


@pytest.mark.usefixtures("owing")
def test_an_attempt_without_the_job_lacks_none_whatever_its_conclusion() -> None:
    """Review 1 of #4351: the second attempt of a run failed before it had the job, which held the head for good, also
    after a new green run, though ADR-3478 names that run as the way out."""
    for notes, found in ((GREEN, "success"), (RED, "failure")):
        read = two_runs((attempt(31, LATER, suite=2), RED), (attempt(41, LAST), notes), second="failure")
        read.answers["attempts"] = {2: (2, [OTHER])}
        assert rows(read) == found
    alone = two_runs((attempt(21), GREEN), (attempt(31, LATER, suite=2), GREEN), second="failure")
    alone.answers["attempts"] = {2: (2, [OTHER])}
    assert rows(alone) == "pending"  # the last run judged nothing in its latest attempt
    first = two_runs((attempt(21), GREEN), second="failure", attempts={2: (1, [{**OTHER, "run_attempt": 1}])})
    assert rows(first) == "success"  # it never had the job, as GitHub's list of its first attempt says
    first.answers["attempts"] = {2: (1, GitHubAppError("unavailable", 502))}
    assert rows(first) == "pending"


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("number", [1, 2])
@pytest.mark.parametrize("ended", ["failure", "success", "timed_out", "cancelled"])
def test_an_empty_list_of_the_jobs_of_an_attempt_proves_nothing(ended: str, number: int) -> None:
    """Review 1 of #4539: an attempt that ended normally has jobs, so an empty list of them contradicts itself; it was
    taken for the proof that the job is missing, and an older green run decided."""
    read = two_runs((attempt(21), GREEN), second=ended, attempts={2: (number, [])})
    assert rows(read) == ("success" if ended == "cancelled" else "pending")
    read.answers["attempts"] = {2: (number, [{**OTHER, "run_attempt": number}])}
    assert rows(read) == "success"  # it names other jobs and not this one


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("entry", ["no object", None, {**attempt(31), "check_suite": "x"}, {**attempt(31), "id": "x"}])
def test_an_entry_out_of_form_is_an_unread_list(entry: Any) -> None:
    """It ends the build of the facts no more, and proves nothing."""
    read = two_runs((attempt(21), GREEN), (attempt(32, LATER, suite=2), GREEN))
    assert rows(read) == "success"
    items = read.items

    async def listed(path: str, *, params: Any = None, **more: Any) -> Any:
        found = await items(path, params=params, **more)
        return [*found, entry] if params and params.get("filter") == "all" else found

    cast(Any, read).items = listed
    assert rows(read) == "pending"


@pytest.mark.usefixtures("owing")
def test_the_runs_of_the_merge_commit_owe_no_verdict(rules: Rules) -> None:
    """The light workflow may run on GitHub's merge commit too: its rows belong to no head, so neither its job nor its
    missing one counts."""
    read = judged(GREEN)
    [run] = [one for one in read.answers[RUNS]["workflow_runs"] if one["path"] == CHECK]
    shown = read.items

    async def listed(path: str, *, params: Any = None, **more: Any) -> Any:
        if path == RUNS and params["head_sha"] != HEAD:
            return [{**run, "id": 9, "check_suite_id": 9, "status": "in_progress", "conclusion": None}]
        return await shown(path, params=params, **more)

    cast(Any, read).items = listed
    assert built(read)[checks.ROWS] == "success"


@pytest.mark.usefixtures("owing")
def test_a_partial_re_run_keeps_a_green_head_ready(rules: Rules) -> None:
    """Review 1 of #3595: the copy without annotations held Ready, Review 2 and the merge until a full re-run."""
    read = rerun(attempt(21), notes=[note("notice")])
    found = built(read)
    assert (found["checks"], found["red_checks"], checks.LIGHT_ALONE in found) == ("success", False, False)
    assert ready(found) == (True, False, False)


@pytest.mark.usefixtures("owing")
def test_a_failure_that_holds_the_reader_is_raised() -> None:
    held = judged(GitHubAppError("rate_limited", 403))
    with pytest.raises(GitHubAppError):
        rows(held)
    older = judged([])
    older.files[CHECK] = GitHubAppError("rate_limited", 403)
    with pytest.raises(GitHubAppError):
        rows(older)


def test_who_owes_the_verdict() -> None:
    """The setting names the repository, whichever it is; no release branch of its own owes it."""
    for repo in ("DFXswiss/agent", "DFXswiss/app"):
        own = {"repo": {"full_name": repo.lower()}, "ref": "task/x"}
        assert heavyrows.owes(repo, {"head": own}, asked=True)
        assert not heavyrows.owes(repo, {"head": own}, asked=False)
        for fork in ({"full_name": "someone/agent"}, None):
            assert heavyrows.owes(repo, {"head": {**own, "repo": fork}}, asked=True)
            assert not heavyrows.owes(repo, {"head": {**own, "repo": fork}}, asked=False)
        assert not heavyrows.owes(repo, {}, asked=True)
        for branch in ("develop", "Staging", "main", None):
            assert not heavyrows.owes(repo, {"head": {**own, "ref": branch}}, asked=True), branch


@pytest.mark.usefixtures("owing")
def test_a_fork_s_head_owes_the_verdict_once_the_light_workflow_ran_there(rules: Rules) -> None:
    """No commit status says that its runs are open, so a head without one is not green for want of a red one. Without
    a run of the light workflow it owes nothing, as before."""
    read = judged([note("warning")])
    read.pulls = [{**pull, "head": {**pull["head"], "repo": {"full_name": "someone/x"}}} for pull in read.pulls]
    assert rows(read) == "open"
    read.answers[RUNS] = {"workflow_runs": []}
    assert rows(read) is None


# --- the facts --------------------------------------------------------------------------------------------------------


def ready(found: dict[str, Any]) -> tuple[bool, bool, bool]:
    """Whether the kept facts of a draft let auto-merge set Ready, and their rows as the assessment of the flow says
    them: open, unjudged."""
    kept = hubfacts.Kept(UUID(int=1), NUMBER, HEAD, {**found, "draft": True}, True, ())
    conditions = Conditions(merge_order=True)
    facts = hubfacts.facts_of(kept, conditions)
    judge = prflow_facts.assessment_of(facts, NOW, kept.facts)
    return ready_wanted(facts, conditions, NOW, "draft"), judge.heavy_rows_open, judge.heavy_rows_unjudged


@pytest.mark.usefixtures("owing")
def test_a_posted_status_never_decides_the_rows(rules: Rules) -> None:
    """Whoever may post statuses can neither turn the check green nor red: the run's own verdict decides."""
    read = judged([note("failure")])
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    read.answers[STATUSES] = {"statuses": [{"context": checks.HEAVY_ROWS, "state": "success"}]}
    found = built(read)
    assert (found["checks"], found["red_checks"]) == ("failure", True)
    assert store.checks_of(found) == machine.ROWS_OPEN
    assert ready(found) == (False, True, False)
    read = judged([note("notice")])
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    read.answers[STATUSES] = {"statuses": [{"context": checks.HEAVY_ROWS, "state": "failure"}]}
    found = built(read)
    assert (found["checks"], found["red_checks"], checks.LIGHT_ALONE in found) == ("success", False, False)
    assert ready(found) == (True, False, False)


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("posted", [[], [{"context": checks.HEAVY_ROWS, "state": "success"}]])
@pytest.mark.parametrize("triage", [False, True])
def test_open_runs_are_neither_red_nor_green_and_order_their_job(rules: Rules, posted: Any, triage: bool) -> None:
    """The owner's order of 2026-12-28 (ADR-3478): no status is there while a run has no row. From GitHub's answers to
    the machine: the head is not red, no Ready and no merge follows, not even with an old green status of that name
    and GitHub's word `clean`, and the job for the runs comes without waiting for a red check."""
    read = judged([note("warning")])
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    read.answers[STATUSES] = {"statuses": posted}
    found = built(read, triage=triage)
    assert (found[checks.ROWS], found["checks"], found["red_checks"]) == ("open", "pending", False)
    assert found["mergeable"] is True
    assert found[checks.LIGHT_ALONE] == {"red": False, "checks": "success"}
    assert ready(found) == (False, True, False)
    kept = hubfacts.Kept(UUID(int=1), NUMBER, HEAD, {**found, "draft": False}, True, ())
    decided = Conditions(merge_order=True)
    facts = replace(hubfacts.facts_of(kept, decided), review1="clean", review2="clean")
    assert first_missing(facts, decided, NOW, enabled=True, account=True) == "checks"
    judge = prflow_facts.assessment_of(facts, NOW, kept.facts)
    assert (judge.light, judge.merge_allowed, readying.refusal_of(judge)) == ("passed", False, "checks_not_green")
    ci = store.checks_of(found, triage)
    assert ci == machine.ROWS_OPEN
    head = machines.facts(ci=ci, rows_open=True, records=True, review1=machines.clean(1))
    order = machines.step(head, machine.State()).order
    assert order is not None
    assert (order.kind, order.reason) == ("fix_checks", machine.ROWS_OPEN)


@pytest.mark.usefixtures("owing")
def test_rows_nobody_judged_hold_the_head_and_ask_for_no_run(rules: Rules) -> None:
    read = judged(GitHubAppError("unavailable", 502))
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    for triage in (False, True):
        found = built(read, triage=triage)
        assert (found["checks"], found["red_checks"]) == ("pending", False)
        assert (found[checks.LIGHT_ALONE], found[checks.ROWS]) == ({"red": False, "checks": "success"}, "pending")
        assert store.checks_of(found, triage) == "pending"
        assert store.wait_of(cast(Any, None), UUID(int=1), found, triage) == (machine.CHECKS_PENDING, None, ())
        assert ready(found) == (False, False, True)
    read.answers[LIGHT] = GitHubAppError("unavailable", 502)  # not even the lists read
    assert ready(built(read)) == (False, False, True)


@pytest.mark.usefixtures("owing")
@pytest.mark.parametrize("level", [None, "error", 1])
def test_a_verdict_of_an_unknown_level_gives_no_job(rules: Rules, level: Any) -> None:
    """Review 2 of #3793: an annotation without a documented level was `open`, so a job for runs followed that nobody
    knew to be due."""
    read = judged([note(level)])
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    found = built(read)
    assert (found[checks.ROWS], store.checks_of(found)) == ("pending", "pending")
    head = machines.facts(ci=store.checks_of(found), records=True, review1=machines.clean(1))
    assert machines.step(head, machine.State()).order is None
    assert ready(found) == (False, False, True)


@pytest.mark.usefixtures("owing")
def test_the_runs_are_read_for_the_verdict_where_the_lifecycle_asks_for_none(rules: Rules) -> None:
    rules.config = {**CONFIG, "lifecycle": {"required_workflows": []}}
    read = judged([note("notice")])
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    assert built(read)["checks"] == "success"
    read.answers[RUNS] = GitHubAppError("unavailable", 502)
    assert built(read)["checks"] == "pending"


def running(status: str) -> Answers:
    """The head whose light workflow GitHub reports as `status`, before any job of it ended."""
    read = world()
    read.answers[RUNS] = {
        "workflow_runs": [
            {"id": 1, "path": CHECK, "status": status, "conclusion": None, "created_at": "2026-12-15T10:00:00Z",
             "check_suite_id": 1, "pull_requests": [{"number": NUMBER}]},
        ]
    }  # fmt: skip
    read.answers[LIGHT] = {"check_runs": [run_("check", cast(Any, None), status=status)]}
    read.files[".github/pr-guard.json"] = json.dumps(
        {"schema": "pr-guard/v1", "lifecycle": {"enabled": True, "auto_ready": True, "required_workflows": [CHECK]}}
    )
    return read


@pytest.fixture
def light_rule(rules: Rules, monkeypatch: pytest.MonkeyPatch) -> Rules:
    """The build with the real light-check rule of the gate beside the stand-ins of the other rules."""
    modules = rules.modules()
    modules["gate"].light_passes = gate.light_passes
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    return rules


@pytest.mark.parametrize("triage", [False, True])
@pytest.mark.parametrize("owes", [False, True])
@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_review_2_waits_while_the_light_checks_run(
    light_rule: Rules, monkeypatch: pytest.MonkeyPatch, status: str, owes: bool, triage: bool
) -> None:
    """From the workflow runs through the real gate rule, the facts and the wait to the machine: the gate holds a head
    whose light checks are queued or run, and that is no head nothing would turn green. No Review 2 of it is ordered."""
    monkeypatch.setattr(heavyrows, "WORKFLOW", CHECK)
    found = built(running(status), triage=triage, asked=owes)
    assert found["checks"] == "failure"  # the gate's hold, for the merge
    assert found[checks.RUNNING] is True
    ci, wait = store.checks_of(found, triage), store.wait_of(cast(Any, None), UUID(int=1), found, triage)
    assert (ci, wait) == ("pending", (machine.CHECKS_PENDING, None, ()))
    head = machines.facts(ci=ci, wait=wait, records=True, review1=machines.clean(1))
    waits = machines.step(head, machine.State())
    assert (waits.step, waits.order, waits.wait_reason) == ("checks", None, machine.CHECKS_PENDING)


def test_a_head_the_gate_holds_after_its_light_checks_is_held(light_rule: Rules) -> None:
    """Without a running check the hold is one nothing turns green, so Review 2 does not wait for it."""
    light_rule.gate = False
    read = running("completed")
    read.answers[RUNS]["workflow_runs"][0]["conclusion"] = "success"
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_("agent/approval", cast(Any, None), status="queued")]}
    found = built(read, asked=False)
    assert checks.RUNNING not in found
    assert store.wait_of(cast(Any, None), UUID(int=1), found) == (machine.CHECKS_HELD, None, ())


@pytest.mark.usefixtures("owing")
def test_the_setting_decides_who_judges_the_rows(rules: Rules) -> None:
    """Without the setting the commit status counts as it stands, and no list is asked for the verdict."""
    read = judged([note("failure")])
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    assert (built(read)[checks.ROWS], built(read, asked=False)[checks.ROWS]) == ("failure", "success")
    read.answers[STATUSES] = {"statuses": [{"context": checks.HEAVY_ROWS, "state": "failure"}]}
    found = built(read, asked=False)
    assert (found[checks.ROWS], found["checks"], found[checks.LIGHT_ALONE]["checks"]) == (
        "failure",
        "failure",
        "success",
    )


def test_the_documents_send_whoever_acts_by_hand_to_the_latest_job() -> None:
    """Review 2 of #4351: they read the commit status first, and the annotation only without one. A green status of an
    earlier run stays at the commit when a later run finds a run open, and nothing takes it back."""
    guide = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    [record] = (ROOT / "docs" / "platform" / "adr").glob("3478-*.md")
    for text in (guide, record.read_text(encoding="utf-8")):
        assert "reads the annotation of the latest `platform tests` job at the head, also with a green status" in text
    assert "or without it the annotation" not in guide
    runbook = (ROOT / "docs" / "platform" / "runbooks" / "auto-merge.md").read_text(encoding="utf-8")
    for text in (runbook, record.read_text(encoding="utf-8")):
        assert "the full SHA of the head in the input `head`" in text
    inputs = yaml.safe_load((ROOT / PATH).read_text(encoding="utf-8"))[True]["workflow_dispatch"]["inputs"]
    assert inputs["head"]["required"] is True


def test_what_runs() -> None:
    def found(
        *, workflows: Any = (), runs: Any = (), statuses: Any = (), ignored: frozenset[int] | None = None
    ) -> bool:
        listed = checks.running(
            ("w",), list(workflows), list(runs), list(statuses), verdicts=frozenset({"v"}), ignored=ignored
        )
        return listed == {checks.RUNNING: True}

    done = {"path": "w", "status": "completed", "conclusion": "success", "order": ("", 1)}
    job = {"name": "job", "status": "queued", "conclusion": None, "suite": 5}
    assert not found(workflows=[done])
    assert found(workflows=[])  # a required workflow without a run has still to come
    assert found(workflows=[done], runs=[job])
    assert not found(workflows=[done], runs=[job], ignored=frozenset({5}))
    assert not found(workflows=[done], runs=[{**job, "name": "v"}])
    assert found(workflows=[done], statuses=[{"context": "s", "state": "pending"}])
    quiet = [{"context": "v", "state": "pending"}, {"context": checks.HEAVY_ROWS, "state": "pending"}]
    assert not found(workflows=[done], statuses=quiet)
    assert checks.running(("w",), None, [], [], verdicts=frozenset(), ignored=None) == {}


def test_what_ended_red_without_a_failed_check() -> None:
    def found(runs: Any, *, paths: tuple[str, ...] = ("w",), going: bool = True, unread: bool = False) -> Any:
        ignored = None if unread else frozenset[int]()
        named = checks.required_red(paths, runs, {checks.RUNNING: True} if going else {}, ignored=ignored)
        return named.get(checks.REQUIRED_RED)

    def ended(conclusion: str | None, number: int = 1) -> dict[str, Any]:
        status = "in_progress" if conclusion is None else "completed"
        return {"path": "w", "status": status, "conclusion": conclusion, "order": ("2026-12-15T10:00:00Z", number)}

    for conclusion in ("failure", "cancelled", "timed_out", "startup_failure", "action_required"):
        assert (found([ended(conclusion)]), found([ended(conclusion)], going=False)) == (True, True), conclusion
        assert found([ended(conclusion), ended("success", 2)]) is False  # a newer run replaced it
        assert found([ended(conclusion), ended(None, 2)]) is False
        assert found([ended(conclusion), ended("skipped", 2)]) is True
    for runs in ([], [ended(None)], [ended("success")], [ended("skipped")]):
        assert (found(runs), found(runs, going=False)) == (False, None), runs  # named only beside a running check
    assert (found(None), found(None, going=False)) == (True, True)  # the runs did not read
    assert (found(None, paths=()), found(None, paths=(), unread=True)) == (False, True)


def beside_a_running_check(conclusion: str | None) -> dict[str, Any]:
    """The facts the real build gives of the checks of a head whose required workflow ended with `conclusion` (None: it
    runs) and left no failed check run, while another check runs."""
    read = running("in_progress" if conclusion is None else "completed")
    read.answers[RUNS]["workflow_runs"][0]["conclusion"] = conclusion
    read.answers[LIGHT] = {"check_runs": [run_("other", cast(Any, None), status="in_progress", ident=12)]}
    found = built(read, asked=False)
    assert (found["checks"], found["red_checks"], found[checks.RUNNING]) == ("failure", False, True)
    named = ("checks", "red_checks", "light_missing", checks.RUNNING, checks.REQUIRED_RED)
    return {name: found[name] for name in named if name in found}


@pytest.mark.usefixtures("light_rule")
@pytest.mark.parametrize("conclusion", ["cancelled", "timed_out", "startup_failure"])
def test_a_required_workflow_that_ended_red_is_told_once_while_another_check_runs(
    checkpoints: Checkpoints, conclusion: str
) -> None:
    """Red on the old state (#5203): no check run failed, so the task was told nothing while the other check ran."""
    decisions.ready(checkpoints)
    found = decisions.facts(**beside_a_running_check(conclusion))
    first, again = (decisions.full(checkpoints, decisions.merge_item(found))[0] for _ in range(2))
    assert (first["state"], first["reason"]) == ("waiting", "checks")
    assert first["tell"] == {"event": "waiting", "reason": "checks", "code": None, "head_key": decisions.HEAD}
    assert again["tell"] is None


@pytest.mark.usefixtures("light_rule")
def test_checks_that_only_run_are_not_told(checkpoints: Checkpoints) -> None:
    """The same head while its required workflow runs as well: the gate holds it, and nothing is red."""
    decisions.ready(checkpoints)
    found = decisions.facts(**beside_a_running_check(None))
    for _ in range(2):
        [answer] = decisions.full(checkpoints, decisions.merge_item(found))
        assert (answer["state"], answer["reason"], answer["tell"]) == ("waiting", "checks", None)


@pytest.mark.usefixtures("rules")
def test_what_ended_red_is_no_part_of_the_facts_key() -> None:
    """Attempts are ordered by the key, so the same facts stay the same attempt whether or not the build names it."""
    facts = built(world(), asked=False)
    assert checks.REQUIRED_RED not in facts
    found = [
        hubfacts.facts_of(hubfacts.Kept(UUID(int=1), NUMBER, HEAD, {**facts, **more}, True, ()), Conditions())
        for more in ({}, {checks.REQUIRED_RED: False}, {checks.REQUIRED_RED: True})
    ]
    assert [one.required_red for one in found] == [None, False, True]
    assert len({one.facts_key for one in found}) == 1
