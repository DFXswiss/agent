"""The verdict on the rows of the heavy runs, from the run that judged them (`agent_hub.automerge.heavyrows`, ADR-3478):
what counts, what is unjudged and what owes none, and the facts of the build that follow it up to the coordinator's
next step, with the real gate rule of the light checks."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
import yaml

from agent_hub.automerge import heavyrows, heldchecks, hubfacts
from agent_hub.automerge.conditions import Conditions, ready_wanted
from agent_hub.automerge.rules import checks, gate
from agent_hub.coordinator import checks as coordinator_checks
from agent_hub.coordinator import machine, store
from agent_hub.prflow import facts as prflow_facts
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform import dispatch_status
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
from tests.platform.hub.coordinator import test_machine as machines

__all__ = ["rules"]

ROOT = Path(__file__).resolve().parents[4]
PATH, JOB = heavyrows.WORKFLOWS["dfxswiss/agent"]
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
    """The repository of the tests has the check, in the workflow its lifecycle requires."""
    monkeypatch.setitem(cast(Any, heavyrows.WORKFLOWS), REPO.lower(), (CHECK, JOB))
    items = Answers.items

    async def listed(self: Answers, path: str, *, params: Any = None, **more: Any) -> Any:
        """GitHub's list of check runs: the newest attempt of each job and workflow run, or with `filter=all` all."""
        found = await items(self, path, params=params, **more)
        if path != LIGHT:
            return found
        if params and params.get("filter") == "all":
            return [run for run in found if run["name"] == params["check_name"] and run["status"] == params["status"]]
        newest = {(run["name"], run["check_suite"]["id"]): run for run in sorted(found, key=lambda run: int(run["id"]))}
        return list(newest.values())

    monkeypatch.setattr(Answers, "items", listed)


def judged(notes: Any, *, conclusion: str = "success", status: str = "completed") -> Answers:
    """The head with its light workflow, whose job `JOB` (ID 22) has the annotations `notes`."""
    read = world()
    old, last = attempt(21, conclusion="failure"), attempt(22, LATER, conclusion=conclusion, status=status)
    read.answers[LIGHT] = {"check_runs": [run_("check"), last, old]}
    read.answers[NOTES] = notes
    read.answers[f"/repos/{REPO}/check-runs/21/annotations"] = [note("warning")]
    return read


def built(read: Answers, *, triage: bool = False) -> dict[str, Any]:
    return asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW, triage=triage)).facts


def rows(read: Answers) -> str | None:
    """`heavyrows.state` over the lists of `read`."""

    async def asked() -> str | None:
        listed = await hubfacts.check_lists(read, REPO, HEAD)
        runs = await hubfacts.workflow_runs(read, REPO, HEAD, NUMBER)
        found = read.pulls[0]
        return await heavyrows.state(read, REPO, found, HEAD, head_runs=listed and listed[0], runs=runs)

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
        ([note("warning")], "failure"),
        ([note("failure")], "failure"),  # `::error`: the script could not judge
        ([note("notice"), note("warning")], "failure"),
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
    unread = heavyrows.state(world(), REPO, pull(), HEAD, head_runs=None, runs=[])
    assert asyncio.run(unread) == "pending"
    assert asyncio.run(heavyrows.state(world(), REPO, pull(), HEAD, head_runs=[], runs=None)) == "pending"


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
        ([note("warning")], "failure"),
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


GREEN, RED = [note("notice")], [note("warning")]


def two_runs(*listed: tuple[dict[str, Any], Any]) -> Answers:
    """The head with two runs of its light workflow, of the check suites 1 and 2: every attempt of the job with its
    annotations. The list of the latest runs names the highest ID of each suite, as GitHub's does."""
    read = judged([])
    read.files[CHECK] = f"title: {checks.HEAVY_ROWS}"
    [run] = [one for one in read.answers[RUNS]["workflow_runs"] if one["path"] == CHECK]
    read.answers[RUNS] = {"workflow_runs": [run, {**run, "id": 2, "check_suite_id": 2}]}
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
    many = [(attempt(ident, LATER, suite=2), GREEN) for ident in range(100, 101 + coordinator_checks.READS)]
    assert rows(two_runs((attempt(21), GREEN), *many, copy)) == "pending"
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
    own = {"repo": {"full_name": "DFXswiss/agent"}, "ref": "task/x"}
    assert heavyrows.owes("DFXswiss/agent", {"head": own})
    assert not heavyrows.owes("DFXswiss/app", {"head": {**own, "repo": {"full_name": "DFXswiss/app"}}})
    assert not heavyrows.owes("DFXswiss/agent", {"head": {**own, "repo": {"full_name": "someone/agent"}}})
    assert not heavyrows.owes("DFXswiss/agent", {"head": {**own, "repo": None}})
    assert not heavyrows.owes("DFXswiss/agent", {})
    for branch in ("develop", "Staging", "main", None):
        assert not heavyrows.owes("DFXswiss/agent", {"head": {**own, "ref": branch}}), branch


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
    read = judged([note("warning")])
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
def test_rows_nobody_judged_hold_the_head_and_ask_for_no_run(rules: Rules) -> None:
    read = judged(GitHubAppError("unavailable", 502))
    read.answers[LIGHT] = {"check_runs": [run_("check"), run_(JOB, ident=22)]}
    for triage in (False, True):
        found = built(read, triage=triage)
        assert (found["checks"], found["red_checks"]) == ("pending", False)
        assert found[checks.LIGHT_ALONE] == {"red": False, "checks": "success", "rows": "pending"}
        assert store.checks_of(found, triage) == "pending"
        assert store.wait_of(cast(Any, None), UUID(int=1), found, triage) == (machine.CHECKS_PENDING, None, ())
        assert ready(found) == (False, False, True)
    read.answers[LIGHT] = GitHubAppError("unavailable", 502)  # not even the lists read
    assert ready(built(read)) == (False, False, True)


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
    if owes:
        monkeypatch.setitem(cast(Any, heavyrows.WORKFLOWS), REPO.lower(), (CHECK, JOB))
    found = built(running(status), triage=triage)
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
    found = built(read)
    assert checks.RUNNING not in found
    assert store.wait_of(cast(Any, None), UUID(int=1), found) == (machine.CHECKS_HELD, None, ())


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
