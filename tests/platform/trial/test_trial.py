"""The trial's own logic, without a database and without the hub: the history and the conflicts of its stand-in of
GitHub, the order of its driver, its figures and its limits (`scripts/coordinator_trial.py` runs the trial itself)."""

from __future__ import annotations

import json
import threading
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import httpx
import pytest

from agent_hub.audit import chain
from agent_hub.automerge import hubfacts
from agent_hub.coordinator import jobs as coordinator_jobs
from agent_hub.coordinator import machine, noted
from agent_hub.jobs import Job, runner
from agent_hub.merging import jobs as merging_jobs
from agent_hub.pulls import github_app
from tests.platform.hub.dfx_app.support import INSTALLATION
from tests.platform.trial import disturbances, figures, invariants
from tests.platform.trial.actors import Crew, Explained, Given, Piece, Plan, Session, Times, Work, reason_of
from tests.platform.trial.clock import START, VirtualClock
from tests.platform.trial.driver import Driver
from tests.platform.trial.github import (
    ACTIONS,
    BOT,
    DEFAULT,
    OUTSIDE,
    REPO,
    Check,
    GitHub,
    Pull,
    Repo,
    UnknownRoute,
)
from tests.platform.trial.load import AuditLock
from tests.platform.trial.memory import Memory, unheld

TREE = {"README.md": "start\n", "src/trial/shared.py": "SHARED = 0\n"}


def _world() -> tuple[VirtualClock, GitHub, Repo]:
    clock = VirtualClock()
    github = GitHub(clock, TREE)
    return clock, github, github.repos[REPO.lower()]


def _branch(repo: Repo, name: str, files: dict[str, str | None]) -> str:
    repo.branches[name] = repo.branches[DEFAULT]
    return repo.push(name, files, f"Change {name}.", "dev-one")


def _token(github: GitHub) -> str:
    url = f"https://api.github.com/app/installations/{INSTALLATION}/access_tokens"
    request = httpx.Request("POST", url, json={})
    return str(github.handle(request).json()["token"])


def _ask(github: GitHub, method: str, path: str, **options: Any) -> httpx.Response:
    headers = {"Authorization": f"token {_token(github)}", **options.pop("headers", {})}
    return github.handle(httpx.Request(method, f"https://api.github.com{path}", headers=headers, **options))


def test_a_conflict_follows_from_the_history_and_ends_with_a_merge_of_the_base() -> None:
    _clock, github, repo = _world()
    _branch(repo, "one", {"src/trial/shared.py": "SHARED = 1\n"})
    _branch(repo, "two", {"src/trial/shared.py": "SHARED = 2\n", "src/two.py": "TWO = 2\n"})
    one = github.open_pull(repo, "one", "One", "", "dev-one")
    two = github.open_pull(repo, "two", "Two", "", "dev-one")
    assert not repo.conflicts(two)
    github.merge(repo, one, BOT)
    assert repo.conflicts(two)
    assert repo.merge_state(two) == "dirty"
    head = repo.take_base(two, "dev-one")
    assert not repo.conflicts(two)
    assert repo.contains(head, repo.branches[DEFAULT])
    assert [file["filename"] for file in repo.files_of(two)] == ["src/trial/shared.py", "src/two.py"]


def test_the_checks_of_the_test_merge_of_an_open_pull_request_can_be_read() -> None:
    """Red before: the stand-in named a merge commit it answered 404 for, so the hub never started a light check."""
    _clock, github, repo = _world()
    _branch(repo, "one", {"a.py": "1\n"})
    github.open_pull(repo, "one", "One", "", "dev-one")
    path = f"/repos/{REPO}/pulls/5001"
    merge = _ask(github, "GET", path).json()["merge_commit_sha"]
    assert _ask(github, "GET", path).json()["merge_commit_sha"] == merge
    answer = _ask(github, "GET", f"/repos/{REPO}/commits/{merge}/check-runs")
    assert (answer.status_code, answer.json()["check_runs"]) == (200, [])


def test_the_walk_finds_the_merge_base_and_what_each_side_has() -> None:
    _clock, _github, repo = _world()
    start = repo.branches[DEFAULT]
    first = _branch(repo, "one", {"a.py": "1\n"})
    second = repo.push("one", {"a.py": "2\n"}, "Again.", "dev-one")
    base = repo.push(DEFAULT, {"b.py": "1\n"}, "Base.", "dev-two")
    assert repo.walk(base, second) == (start, [second, first], [base])
    assert repo.walk(start, second) == (start, [second, first], [])
    assert repo.walk(second, start) == (start, [], [second, first])


def test_a_doubled_write_is_kept_as_one_without_effect() -> None:
    _clock, github, repo = _world()
    sha = _branch(repo, "one", {"a.py": "1\n"})
    github.open_pull(repo, "one", "One", "", "dev-one")
    path = f"/repos/{REPO}/actions/workflows/platform-static.yml/dispatches"
    body = {"ref": "one", "inputs": {"head": sha, "pr": "5001"}}
    assert _ask(github, "POST", path, json=body).status_code == 204
    assert _ask(github, "POST", path, json=body).status_code == 204
    assert [write.effect for write in github.writes] == [True, False]
    assert len(figures.doubled(github)) == 1


def test_an_expired_token_an_unchanged_answer_and_an_unknown_route() -> None:
    clock, github, _repo = _world()
    path = f"/repos/{REPO}"
    first = _ask(github, "GET", path)
    same = _ask(github, "GET", path, headers={"If-None-Match": first.headers["etag"]})
    assert (first.status_code, same.status_code) == (200, 304)
    token = _token(github)
    clock.advance(3601)
    request = httpx.Request("GET", f"https://api.github.com{path}", headers={"Authorization": f"token {token}"})
    assert github.handle(request).status_code == 401
    with pytest.raises(UnknownRoute):
        _ask(github, "GET", f"{path}/no/such/route")
    assert github.unknown == [f"GET {path}/no/such/route"]


def test_a_job_runs_at_its_interval_and_at_once_when_woken() -> None:
    clock = VirtualClock()
    driver = Driver(clock)
    ran: list[float] = []

    def pass_(_job: Job) -> None:
        ran.append(round(clock.elapsed(), 2))
        if len(ran) == 2:
            runner.wake("trial.job")  # during the pass: the next one follows at once

    job = Job("trial.job", 100.0, lambda _context: None, initial_delay_seconds=10.0, wakeable=True)
    driver.start_jobs([job], pass_, {"trial.job": 0.0})
    driver.after(50, "wake", lambda: runner.wake("trial.job"))
    driver.run(300, lambda: False)
    driver.stop_jobs()
    assert ran == [10.0, 50.0, 50.05, 150.05, 250.05]
    assert not runner.wake("trial.job")


def test_passes_due_together_run_at_once_and_never_two_of_one_job() -> None:
    driver = Driver(VirtualClock(), workers=2)
    both = threading.Barrier(2, timeout=10)
    running: Counter[str] = Counter()
    seen: list[int] = []

    def pass_(job: Job) -> None:
        running[job.name] += 1
        seen.append(running[job.name])
        both.wait()  # passes only while the other job's pass runs as well
        runner.wake(job.name)
        running[job.name] -= 1

    jobs = [Job(f"trial.{name}", 100.0, lambda _context: None, wakeable=True) for name in ("one", "two")]
    driver.start_jobs(jobs, pass_, {"trial.one": 1.0, "trial.two": 1.5})
    driver.run(1.6, lambda: False)
    driver.close()
    assert (driver.most_at_once, set(seen), dict(driver.failures)) == (2, {1}, {})


def test_the_hub_dies_only_inside_a_pass_and_starts_again() -> None:
    driver = Driver(VirtualClock())
    seen: list[str] = []

    def pass_(_job: Job) -> None:
        try:
            driver.die()
        except Exception:  # the hub's own handlers do not see the end of their process
            seen.append("handled")
        seen.append("went on")

    def restart() -> None:
        seen.append("restart")
        driver.stop_jobs()

    driver.on_death = restart
    driver.die()
    driver.start_jobs([Job("trial.job", 100.0, lambda _context: None)], pass_, {"trial.job": 0.0})
    driver.run(300, lambda: False)
    assert (seen, driver.deaths, dict(driver.failures)) == (["restart"], 1, {})


def test_the_hold_of_the_audit_lock_ends_with_its_transaction() -> None:
    told: list[object] = []
    lock = AuditLock(lambda query, _seconds, *, command, fixed: told.append(query))
    lock.done("SELECT 1", 0.0)
    lock.done("COMMIT", 0.0, command=True)
    assert lock.seconds == {}
    lock.done(chain.WAIT_AUDIT_LOCK, 0.0)
    lock.done("RELEASE trial", 0.0, command=True)
    assert lock.seconds == {}
    lock.done("COMMIT", 0.0, command=True)
    assert [len(held) for held in lock.seconds.values()] == [1]
    assert len(told) == 5


def test_the_clock_tells_each_new_time_once() -> None:
    """Red before: the database kept the real time, so the hub took each fact of the trial as weeks old."""
    clock = VirtualClock()
    told: list[float] = []
    clock.moved = lambda now: told.append((now - START).total_seconds())
    clock.move_to(5)
    clock.move_to(5)
    clock.move_to(3)
    clock.advance(2)
    assert told == [5.0, 7.0]


def test_a_failure_is_kept_and_the_trial_goes_on() -> None:
    driver = Driver(VirtualClock())
    ran: list[int] = []

    def fail() -> None:
        raise ValueError("invented")

    driver.after(1, "first", fail)
    driver.after(2, "second", lambda: ran.append(1))
    assert not driver.run(10, lambda: False)
    assert (dict(driver.failures), ran) == ({"first": 1}, [1])


def test_the_spread_is_the_nearest_rank() -> None:
    assert figures.spread([]) is None
    assert figures.spread(range(1, 11)) == {"count": 10, "median": 5, "p90": 9, "max": 10}


BRANCH = "trial/t1p1"
CLEAN = [(1, "clean"), (2, "clean")]


def _checked(github: GitHub, repo: Repo, conclusion: str = "success") -> None:
    for file in ("platform-pr-check.yml", "platform-static.yml"):
        github.end_run(repo, github.start_run(repo, file, BRANCH, "workflow_dispatch"), conclusion)


def _merged(
    reviews: list[tuple[int, str]],
    then: Callable[[GitHub, Repo, Pull], object] = lambda _github, _repo, _pull: None,
    *,
    checks: str = "success",
    changes: str = "a.py",
) -> tuple[Work, Repo]:
    """A pull request the hub merged at second 100: reviewed from second 1 on, then `then`, then its checks."""
    clock, github, repo = _world()
    head = _branch(repo, BRANCH, {changes: "1\n"})
    pull = github.open_pull(repo, BRANCH, "One", "", "dev-one")
    work = Work("t1p1", "task", Plan(), pull.number, 0.0)
    work.reviewed = [(float(index + 1), run, head, result) for index, (run, result) in enumerate(reviews)]
    clock.move_to(50)
    then(github, repo, pull)
    _checked(github, repo, checks)
    clock.move_to(100)
    github.merge(repo, pull, BOT)
    work.ended, work.outcome = 100.0, f"merged by {BOT}"
    clock.move_to(200)
    return work, repo


def _result(**changed: Any) -> dict[str, Any]:
    """What a trial without any trouble measured, with `changed`."""
    load: dict[str, Any] = {"statements_over_maximum": 0, "routes_ms": {}, "job_pass_ms": {}}
    nothing: dict[str, Any] = {
        "doubled_writes": [],
        "writes_outside": [],
        "mixed_up": [],
        "network": [],
        "unknown_routes": {},
        "failures": {},
        "expected": {},
        "effects": {},
        "unexplained": [],
        "load": load,
    }
    return {**nothing, **changed}


def _verdict(work: Work, repo: Repo, **changed: Any) -> list[str]:
    return invariants.broken(_result(**changed), [work], repo)


def test_a_trial_without_trouble_breaks_no_limit() -> None:
    assert _verdict(*_merged(CLEAN)) == []


def test_a_review_or_a_check_after_the_merge_counts_for_nothing() -> None:
    work, repo = _merged([(1, "clean")])
    work.reviewed.append((150.0, 2, repo.pulls[work.number].head_sha, "clean"))
    assert _verdict(work, repo) == [f"merged without what it needs: t1p1 #{work.number}: no Review 2"]
    work, repo = _merged(CLEAN, checks="failure")
    late = Check(1, repo.pulls[work.number].head_sha, "check", ACTIONS, 1, repo.clock(), "completed", "success")
    late.completed = repo.clock()
    repo.checks[late.sha].append(late)
    [line] = _verdict(work, repo)
    assert line.endswith("the check check of platform-pr-check.yml is not green")


def _other_side(name: str) -> Callable[[GitHub, Repo, Pull], object]:
    """The base changed the file `name` in another way, and the base was merged into the head."""

    def then(_github: GitHub, repo: Repo, pull: Pull) -> None:
        repo.push(DEFAULT, {name: "2\n"}, "Base.", "dev-two")
        repo.take_base(pull, "dev-one")

    return then


@pytest.mark.parametrize(
    ("changes", "base", "why"),
    [
        ("a.py", "b.py", None),
        ("a.md", "a.md", None),
        ("a.csv", "a.csv", None),
        ("a.py", "a.py", "Review 1 is of another head"),
    ],
)
def test_reviews_hold_over_an_automatic_merge_and_a_conflict_of_texts_only(
    changes: str, base: str, why: str | None
) -> None:
    assert invariants.unreviewed(*_merged(CLEAN, _other_side(base), changes=changes)) == why


def test_reviews_end_with_a_change_and_hold_over_one_of_csv_files() -> None:
    def change(name: str) -> Callable[[GitHub, Repo, Pull], object]:
        return lambda _github, repo, _pull: repo.push(BRANCH, {name: "3\n"}, "Again.", "dev-one")

    assert invariants.unreviewed(*_merged(CLEAN, change("rows.csv"))) is None
    assert invariants.unreviewed(*_merged(CLEAN, change("README.md"))) == "Review 1 is of another head"


def test_a_pull_request_that_was_never_published_or_never_ends_fails() -> None:
    work, repo = _merged(CLEAN)
    work.ended = None
    assert _verdict(work, repo) == [f"never ends: t1p1 #{work.number}"]
    work.published = None
    assert _verdict(work, repo) == ["never published: t1p1"]


def test_a_wait_without_a_named_reason_fails() -> None:
    work, repo = _merged(CLEAN)
    work.longest_unnamed = 11 * 60
    assert _verdict(work, repo) == [f"waits without a named reason: t1p1 #{work.number}: 11 minutes"]


def _order(kind: str, at: datetime = START, delivered: datetime | None = None) -> machine.Order:
    return machine.Order(UUID(int=1), kind, "a" * 40, at, delivered_at=delivered)


def test_only_real_work_a_reason_of_the_hub_and_a_fresh_job_are_reasons() -> None:
    """Red before: `silent`, a job left undelivered for hours and a delivered one nobody worked on were reasons."""
    work, late = Work("t1p1", "task", Plan()), START + timedelta(minutes=16)
    waits = machine.State(wait_reason=machine.CHECKS_PENDING)
    assert reason_of(waits, work, late) == "wait: checks_pending"
    assert reason_of(machine.State(wait_reason=machine.SILENT), work, late) is None
    assert reason_of(None, work, late) is None
    fresh = machine.State(order=_order(machine.REVIEW_1))
    assert reason_of(fresh, work, START) == "job: review_1 (undelivered)"
    assert reason_of(fresh, work, late) is None
    assert reason_of(machine.State(order=_order(machine.REVIEW_1, delivered=START)), work, START) is None
    piece = Piece(work, "review", review=(1, "a" * 40)).begin()
    assert reason_of(None, work, late) == "work: review"
    piece.over()
    assert reason_of(None, work, late) is None


def _given(order: str, lost: str | None = None) -> Given:
    return Given(order, "review_1", None, "a" * 40, lost)


def test_a_job_given_again_fails_unless_its_session_crashed() -> None:
    work, repo = _merged(CLEAN)
    work.give(_given("one"))
    session = Session("s", "task", cast(Any, None))
    session.begin(Piece(work, "review", work.given[0], (1, "a" * 40)))
    session.drop("its session crashed")
    assert (work.busy["review"], work.reviewing) == (0, [])
    work.give(_given("two"))
    assert _verdict(work, repo) == []
    assert figures.repeated([work]) == [f"t1p1 #{work.number}: review_1 for aaaaaaaa 2 times: its session crashed"]
    work.give(_given("three"))
    [line] = _verdict(work, repo)
    assert line.endswith("the job review_1 for aaaaaaaa was given again though no session lost it")
    work.give(_given("three"))
    assert _verdict(work, repo)[1].endswith("was delivered twice")


class _Alone(Crew):
    """A crew without a hub: only what a review and a fix mean for their pull request."""

    def __init__(self) -> None:
        self.driver = Driver(VirtualClock())
        self.times, self.seed, self.drawn = Times(), 1, Counter()

    def helper(self, parent: Session, profile: str) -> Session:
        return Session("h", parent.task, parent.device, parent=parent.id)


def test_a_second_review_of_a_head_and_two_changes_at_once_fail() -> None:
    crew, main = _Alone(), Session("s", "task", cast(Any, None))
    work, repo = _merged(CLEAN)
    crew.review(main, work, 1, "a" * 40)
    crew.review(main, work, 1, "a" * 40)
    work.reviewed.append((60.0, 1, "b" * 40, "findings"))
    crew.review(main, work, 1, "b" * 40)
    crew.fix(main, work, machine.FIX_REVIEW)
    crew.fix(main, work, machine.FIX_CHECKS)
    crew.resolve(main, work)
    assert [line.partition(": ")[2].partition(": ")[2] for line in _verdict(work, repo)] == [
        "Review 1 of aaaaaaaa began while one of the same head ran",
        "Review 1 of bbbbbbbb began though its record says findings",
        "fix_checks began while a fix of the same pull request ran",
        "conflict began while a fix of the same pull request ran",
    ]


def test_a_review_recorded_twice_fails() -> None:
    work, repo = _merged([*CLEAN, (2, "clean")])
    assert _verdict(work, repo) == [
        f"doubled step: t1p1 #{work.number}: Review 2 of one head was recorded 2 times",
    ]


@pytest.mark.parametrize(
    ("changed", "line"),
    [
        ({"doubled_writes": ["1s merge"]}, "doubled write: 1s merge"),
        ({"writes_outside": ["status x"]}, "write outside the core repositories: status x"),
        ({"mixed_up": ["x#1"]}, "mixed up: x#1"),
        ({"network": ["1s GET host"]}, "network: 1s GET host"),
        ({"unknown_routes": {"GET /x": 1}}, "unknown route: GET /x"),
        ({"failures": {"job x": 2}}, "failed: job x (2 times)"),
        (
            {"expected": {"it broke": "crash"}, "effects": {"it broke": 0}},
            "disturbance without effect: crash: it broke",
        ),
        ({"unexplained": ["refused: x"]}, "refused: x"),
    ],
)
def test_each_criterion_of_the_whole_trial_fails(changed: dict[str, Any], line: str) -> None:
    assert _verdict(*_merged(CLEAN), **changed) == [line]


def test_an_effect_that_happened_breaks_nothing() -> None:
    assert invariants.unproven({"it broke": "crash"}, {"it broke": 1}) == []


def test_an_error_is_explained_only_while_its_disturbance_runs() -> None:
    down = Explained("github_down", disturbances.OF_GITHUB, 60, 120)
    said = [(90.0, "agent_hub.pulls failed"), (130.0, "agent_hub.pulls failed"), (90.0, "agent_hub.coordinator x")]
    assert invariants.unexplained("logged error", said, [down]) == [
        "logged error: agent_hub.pulls failed (1 times, first at 2m)",
        "logged error: agent_hub.coordinator x (1 times, first at 2m)",
    ]


def test_a_slow_call_statement_or_pass_fails_unless_the_trial_ran_beside_others() -> None:
    load = {
        "statements_over_maximum": 1,
        "routes_ms": {"GET /x": {"max": 501.0, "over": 1}, "GET /y": {"max": 499.0, "over": 0}},
        "job_pass_ms": {"slow": {"max": 61_000.0, "interval": 60_000.0}, "fast": {"max": 1.0, "interval": 60_000.0}},
    }
    work, repo = _merged(CLEAN)
    assert _verdict(work, repo, load=load) == [
        "1 statements over their maximum",
        "route over 500 ms: GET /x: 501.0 ms (1 calls)",
        "a pass longer than its interval: slow: 61000.0 of 60000.0 ms",
    ]
    assert invariants.broken(_result(load=load), [work], repo, beside=True) == []


def test_a_pull_request_in_the_wrong_task_or_led_outside_is_a_mix_up() -> None:
    crew = _Alone()
    crew.mixed, crew.works = set(), {5001: Work("t1p1", "task", Plan(), 5001)}
    crew._told_apart("task", machine.State(repo=REPO, number=5001))
    crew._told_apart("task", machine.State(repo=OUTSIDE, number=5001, order=_order(machine.HAND_BACK)))
    assert crew.mixed == set()
    crew._told_apart("other", machine.State(repo=REPO, number=5001))
    crew._told_apart("task", machine.State(repo=OUTSIDE, number=5001, order=_order(machine.REVIEW_1)))
    assert crew.mixed == {
        f"{REPO}#5001 of t1p1 is led in another task",
        f"{OUTSIDE}#5001 outside the core repositories got the job review_1",
    }


def test_the_time_to_the_merge_counts_from_the_last_fix() -> None:
    work, _repo = _merged(CLEAN)
    assert figures.times([work])["last_fix_to_merge"] is None
    work.pushed = [(40.0, "fix_review", "a"), (70.0, "conflict", "b"), (90.0, "a person", "c")]
    assert figures.times([work])["last_fix_to_merge"] == {"count": 1, "median": 1.0, "p90": 1.0, "max": 1.0}


def test_the_scale_says_what_one_hub_never_had() -> None:
    assert figures.scale("fast", ("crash",), 100, 1).startswith("100 tasks on one hub and one database with: crash")
    assert "at most 13 on one, never all on one hub" in figures.scale("all", ("crash",), 100, 8)


def test_a_restart_forgets_what_every_module_keeps() -> None:
    """Red before: a list by hand missed `TOLD`, `LEFT`, `_tried_from`, `_noted`, `_last` and the notes of the step."""
    noted.NOTED._tasks, noted.NOTED._called = {}, False
    coordinator_jobs._stepped.clear()
    coordinator_jobs._unread[0] = 0
    merging_jobs._Wired.done = False
    memory = Memory()
    assert {
        "agent_hub.automerge.unlinked.TOLD",
        "agent_hub.automerge.unlinked.LEFT",
        "agent_hub.pulls.told.TOLD",
        "agent_hub.pulls.linked.LEFT",
        "agent_hub.merging.executor._tried_from",
        "agent_hub.earlystop.jobs._noted",
        "agent_hub.coordinator.carry._last",
        "agent_hub.coordinator.scope._last",
        "agent_hub.coordinator.jobs._stepped",
        "agent_hub.coordinator.jobs._waiting",
        "agent_hub.coordinator.jobs._unread",
        "agent_hub.coordinator.noted.NOTED",
    } <= memory.names
    noted.NOTED._tasks[UUID(int=1)] = None
    noted.NOTED._called = True
    coordinator_jobs._stepped[UUID(int=1)] = 1.0
    coordinator_jobs._unread[0] = 3
    merging_jobs._Wired.done = True
    memory.restore()
    assert (noted.NOTED._tasks, noted.NOTED._called) == ({}, False)
    assert (coordinator_jobs._stepped, coordinator_jobs._unread, merging_jobs._Wired.done) == ({}, [0], False)


def test_a_restart_lists_no_answers_of_a_client_from_before_it() -> None:
    """The registry holds its caches weakly, so one that something still refers to would stay in it."""
    memory = Memory()
    old = github_app.KeptAnswers()
    assert github_app._KEPT[id(old)] is old
    memory.restore()
    assert id(old) not in github_app._KEPT
    assert github_app._KEPT[id(hubfacts.SETTLED)] is hubfacts.SETTLED


def test_no_module_keeps_what_a_restart_cannot_take_back() -> None:
    assert unheld() == []


@pytest.mark.parametrize(
    ("reviews", "why"),
    [
        ([(1, "clean"), (2, "clean")], None),
        ([(1, "clean")], "no Review 2"),
        ([(1, "clean"), (2, "findings")], "the newest Review 2 has findings"),
        ([(1, "findings"), (1, "clean"), (2, "clean")], None),
    ],
)
def test_a_merge_of_the_hub_needs_both_clean_reviews(reviews: list[tuple[int, str]], why: str | None) -> None:
    assert invariants.unreviewed(*_merged(reviews)) == why


def test_every_profile_plans_every_pull_request_and_every_disturbance_names_its_effect() -> None:
    for profile in disturbances.PROFILES:
        found = disturbances.plans(profile, 2, 5)
        assert [len(own) for own in found] == [5, 5]
    assert all(one.effects for one in disturbances.DISTURBANCES.values())
    assert set(disturbances.PROFILES["all"]) == set(disturbances.DISTURBANCES)
    assert json.dumps([dict(plan.rounds) for plan in disturbances.plans("findings", 1, 5)[0]]) == (
        '[{}, {"1": 1}, {}, {"1": 2}, {"2": 1}]'
    )
