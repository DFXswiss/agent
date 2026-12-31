"""The trial's own logic, without a database and without the hub: the history and the conflicts of its stand-in of
GitHub, the order of its driver, its figures and its limits (`scripts/coordinator_trial.py` runs the trial itself)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest

from agent_hub.audit import chain
from agent_hub.automerge import hubfacts
from agent_hub.coordinator import checks, failing, machine, noted
from agent_hub.coordinator import jobs as coordinator_jobs
from agent_hub.jobs import Job, runner
from agent_hub.merging import jobs as merging_jobs
from agent_hub.pulls import github_app
from tests.platform.hub.dfx_app.support import INSTALLATION
from tests.platform.trial import disturbances, figures, invariants
from tests.platform.trial.actors import (
    WORKED,
    Crew,
    Explained,
    Given,
    Piece,
    Plan,
    Session,
    Task,
    Times,
    Work,
    reason_of,
    states_of,
)
from tests.platform.trial.clock import START, VirtualClock
from tests.platform.trial.driver import Driver
from tests.platform.trial.github import (
    ACTIONS,
    BOT,
    DEFAULT,
    LOST_RUNNER,
    OUTSIDE,
    REPO,
    Check,
    GitHub,
    Pull,
    Repo,
    UnknownRoute,
)
from tests.platform.trial.load import AuditLock
from tests.platform.trial.memory import EXCEPT, Memory, modules, unheld
from tests.platform.trial.process import HubProcess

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


def test_many_wakes_of_one_job_are_no_passes_at_once() -> None:
    """Red before: every pass handed to a thread counted, also those a later wake had made obsolete."""
    driver = Driver(VirtualClock(), workers=4)
    ran: list[float] = []

    def wakes() -> None:
        for _ in range(10):
            runner.wake("trial.job")

    job = Job("trial.job", 100.0, lambda _context: None, wakeable=True)
    driver.start_jobs([job], lambda _job: ran.append(driver.clock.elapsed()), {"trial.job": 90.0})
    driver.after(50, "wakes", wakes)
    driver.run(60, lambda: False)
    driver.close()
    assert (ran, driver.most_at_once) == ([50.0], 1)


def test_a_delayed_wake_ends_with_the_hub_that_asked_for_it() -> None:
    """Red before: it woke the job of the hub after the restart, which hid a recovery that failed."""
    driver = Driver(VirtualClock())
    ran: list[float] = []
    job = Job("trial.job", 1000.0, lambda _context: None, initial_delay_seconds=1000.0, wakeable=True)

    def start() -> None:
        driver.start_jobs([job], lambda _job: ran.append(driver.clock.elapsed()), {})

    start()
    runner.wake("trial.job", 100)
    driver.after(60, "restart", start)
    driver.run(300, lambda: False)
    assert (ran, driver.passes["trial.job"].woken) == ([], 0)
    runner.wake("trial.job", 100)
    driver.run(500, lambda: False)
    driver.stop_jobs()
    assert ran == [200.0]  # the clock stands at the last event, the old wake at 100


def test_a_write_after_the_last_end_is_still_seen_and_a_cut_says_what_was_not() -> None:
    """Red before: the trial ended with its last pull request, so a write of the next pass was never judged."""
    driver = Driver(VirtualClock())
    seen: list[float] = []
    driver.every(60, "sweep", lambda: seen.append(driver.clock.elapsed()), 60)
    driver.run(600, lambda: len(seen) == 1)
    assert driver.observe(300, lambda: False) == 0
    assert seen[-1] == 360
    assert driver.observe(300, lambda: seen[-1] >= 480) == 180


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
    load: dict[str, Any] = {"statements_over_100_ms": 0, "routes_ms": {}, "job_pass_ms": {}}
    nothing: dict[str, Any] = {
        "doubled_writes": [],
        "writes_outside": [],
        "mixed_up": [],
        "network": [],
        "unknown_routes": {},
        "failures": {},
        "step_failed": [],
        "first_breaches": [],
        "unobserved_minutes": 0.0,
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


def _asked(order: str, minute: float, *, worked: bool = False) -> Given:
    return Given(order, machine.ASK, machine.NOT_MERGED, "a" * 40, at=minute * 60, worked=worked)


def test_a_question_may_come_again_after_the_growing_pause_of_the_hub() -> None:
    """Red before: every repeated question counted as a doubled step, though the hub asks again by design."""
    work, repo = _merged(CLEAN)
    for order, minute in (("one", 0), ("two", 15), ("three", 45), ("four", 105)):
        work.give(_asked(order, minute))
    assert _verdict(work, repo) == []
    [told] = figures.repeated([work])
    assert told.endswith("ask (not_merged) for aaaaaaaa 4 times: nobody worked on it")
    work.give(_asked("five", 105 + 119))
    [line] = _verdict(work, repo)
    assert line.endswith("the job ask (not_merged) for aaaaaaaa was given again though no session lost it")


@pytest.mark.parametrize(
    ("first", "again"),
    [
        (_asked("one", 0), _asked("two", 14)),
        (_asked("one", 0, worked=True), _asked("two", 60)),
        (_given("one"), Given("two", "review_1", None, "a" * 40, at=3600)),
    ],
)
def test_a_question_too_soon_one_somebody_worked_on_and_another_job_stay_doubled(first: Given, again: Given) -> None:
    work, repo = _merged(CLEAN)
    work.give(replace(first))
    work.give(replace(again))
    assert len(_verdict(work, repo)) == 1


class _Hub:
    """The hub as a crew sees it: the states it keeps of each task, the changes of sessions it is told, and its answer
    to a record."""

    def __init__(self) -> None:
        self.desk = self.ops = self.fleet = self
        self.kept: dict[str, list[machine.State]] = {}
        self.told: list[tuple[str, str]] = []
        self.record: dict[str, Any] = {}
        self.failed: dict[str, Any] = {}

    def rows(self, _query: str, *params: object) -> list[tuple[Any, ...]]:
        found = []
        for task, (first, *others) in self.kept.items():
            value = {**first.json(START), "others": {str(one.number): one.json(START) for one in others}}
            found.append((task, {**value, failing.FAILED: self.failed} if self.failed else value))
        return [(value,) for task, value in found if task == params[0]] if params else found

    def transition(self, session: str, state: str, _reason: str | None = None, **_device: object) -> None:
        self.told.append((session, state))

    def request(self, *_params: object, **_device: object) -> dict[str, Any]:
        return {}

    def client(self, _device: object) -> _Hub:
        return self

    def post(self, _path: str, *, json: object) -> httpx.Response:
        return httpx.Response(200, json={"review_record": self.record})


class _Alone(Crew):
    """A crew without an app and without a database: `_Hub` stands for the hub."""

    def __init__(self, *works: Work, repo: Repo | None = None) -> None:
        self.driver = Driver(VirtualClock())
        self.times, self.seed, self.drawn = Times(), 1, Counter()
        self.hub = _Hub()
        self.process, self.repo = cast(Any, self.hub), cast(Any, repo)
        self.works, self.planned = {work.number: work for work in works}, list(works)
        self.tasks = {"task": Task("task", 0, "s", list(works))}
        self.sessions = {"s": Session("s", "task", cast(Any, SimpleNamespace(id="d")), state="idle")}
        self.lost, self.mixed = set(), set()
        self.refusals, self.explained, self.samples, self.reviews = [], [], [], []
        self.effects, self.other_notices = Counter(), Counter()
        self.failing, self.hub_refused, self.github_away = {}, [], []

    def helper(self, parent: Session, profile: str) -> Session:
        return Session("h", parent.task, parent.device, parent=parent.id)

    def wait(self, minutes: int) -> None:
        """So many minutes pass, each with its sample."""
        for _ in range(minutes):
            self.driver.clock.advance(self.times.sample)
            self.sample()


def _led(reason: str | None) -> tuple[_Alone, Work, Repo]:
    """An open pull request in the crew's one task, of which the hub says that it waits for `reason`."""
    work, repo = _merged(CLEAN)
    work.ended = None
    crew = _Alone(work, repo=repo)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, wait_reason=reason)]
    return crew, work, repo


def _judged(work: Work, repo: Repo) -> list[str]:
    """What the samples of `work` broke, once it ended."""
    work.ended = 100.0
    return [line.partition(f"{work.name} #{work.number}: ")[2] for line in _verdict(work, repo)]


@pytest.mark.parametrize("reason", [None, machine.SILENT])
def test_the_samples_of_a_wait_without_a_reason_break_the_limit(reason: str | None) -> None:
    crew, work, repo = _led(reason)
    crew.wait(10)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


@pytest.mark.parametrize("reason", sorted(WORKED))
def test_named_work_nobody_does_fails_after_its_bound(reason: str) -> None:
    """Red before: such a wait was shown and never judged."""
    crew, work, repo = _led(reason)
    crew.wait(20)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["21 minutes"]
    assert _verdict(work, repo)[0].startswith("nobody does the work the hub names: ")


def test_a_named_wait_that_is_no_work_and_work_that_is_done_break_nothing() -> None:
    crew, work, repo = _led(machine.CHECKS_PENDING)
    crew.wait(60)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, wait_reason=machine.REVIEW_RUNNING)]
    piece = Piece(work, "review", review=(1, "a" * 40)).begin()
    crew.wait(60)
    piece.over()
    assert _judged(work, repo) == []
    assert (work.waits["wait: checks_pending"], work.waits["work: review"]) == (3600, 3600)


def test_a_crash_explains_idle_work_for_the_time_the_hub_has_to_replace_the_session() -> None:
    crew, work, repo = _led(machine.FIX_RUNNING)
    crew.crash(crew.tasks["task"], "at rest")
    assert crew.hub.told == [("s", "failed")]
    crew.wait(60 + 20)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["21 minutes"]


def test_a_hang_and_a_lost_device_explain_idle_work_only_while_they_last() -> None:
    crew, work, repo = _led(machine.FIX_RUNNING)
    crew.hang(crew.sessions["s"])
    crew.wait(180)
    crew.sessions["s"].hangs = False
    crew.lost.add("d")
    crew.wait(180)
    assert _judged(work, repo) == []
    work.ended = None
    crew.lost.clear()
    crew.wait(21)
    assert _judged(work, repo) == ["21 minutes"]


def _refused(why: str, *, moved: bool, current: bool = True) -> tuple[_Alone, Given]:
    """A review whose record the hub refuses with `why`, while the pull request got a new head or not."""
    work, repo = _merged(CLEAN)
    crew = _Alone(work, repo=repo)
    crew.hub.record = {"refused": why}
    head = "a" * 40 if moved else repo.pulls[work.number].head_sha
    given = Given("one", machine.REVIEW_1, None, head, current=current)
    helper = crew.helper(crew.sessions["s"], "review")
    crew.verdict(helper, helper.begin(Piece(work, "review", given, (1, head))), 1, head, 5)
    assert work.reviewing == []
    return crew, given


@pytest.mark.parametrize("why", ["stale_head", "head_not_seen"])
def test_the_refusal_of_a_review_whose_head_was_replaced_meanwhile_is_normal(why: str) -> None:
    """Red before: only the disturbance `person` explained it, so a trial with conflicts failed for a right refusal."""
    crew, given = _refused(why, moved=True)
    assert (crew.refusals, given.lost) == ([], "its head was replaced")


@pytest.mark.parametrize(
    ("why", "moved", "current"),
    [
        ("stale_head", False, True),
        ("head_not_seen", False, True),
        ("stale_head", True, False),
        ("other_task", True, True),
    ],
)
def test_every_other_refusal_of_a_record_stays_unexplained(why: str, moved: bool, current: bool) -> None:
    crew, given = _refused(why, moved=moved, current=current)
    [line] = invariants.unexplained("refused", crew.refusals, crew.explained)
    assert line.startswith("refused: record ")
    assert given.lost == "the hub refused its record"


def test_a_question_about_the_merge_is_work_only_when_the_session_made_it_ready() -> None:
    work, repo = _merged(CLEAN)
    crew = _Alone(work, repo=repo)
    crew.github = cast(Any, SimpleNamespace(set_draft=lambda *_params: None))
    crew.author = "dev-one"
    order = machine.Order(UUID(int=1), machine.ASK, "a" * 40, START, reason=machine.NOT_MERGED)
    for draft in (True, False):
        repo.pulls[work.number].draft = draft
        given = _asked("one", 0)
        crew.decide(crew.sessions["s"], work, order, given)
        assert given.worked is draft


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
        ({"step_failed": ["x: ValueError"]}, "decision fails: x: ValueError"),
        ({"unobserved_minutes": 5.0}, "not observed: 5.0 minutes after the last pull request ended"),
    ],
)
def test_each_criterion_of_the_whole_trial_fails(changed: dict[str, Any], line: str) -> None:
    assert _verdict(*_merged(CLEAN), **changed) == [line]


def test_the_states_of_a_task_leave_out_the_failures_and_what_the_hub_cannot_read() -> None:
    """Red before: the count of failures was taken for a part of the newest pull request's state, or for a state."""
    entry = {"count": 1, "error": "ValueError", "since": "2026-12-01T00:00:00.000Z"}
    own = machine.State(repo=REPO, number=5001).json(START)
    assert states_of({failing.FAILED: {"newest": entry}}) == []
    kept = {**own, failing.FAILED: {f"{REPO}#5002": entry}, "others": {f"{REPO}#5002": {"step": 1}}}
    assert [state.number for state in states_of(kept)] == [5001]


@pytest.mark.parametrize(("count", "fails"), [(failing.LIMIT - 1, False), (failing.LIMIT, True)])
def test_a_decision_that_keeps_failing_fails_the_trial(count: int, fails: bool) -> None:
    crew, _work, _repo = _led(machine.CHECKS_PENDING)
    crew.hub.failed = {f"{REPO}#5001": {"count": count, "error": "ValueError", "since": None}}
    crew.wait(1)
    assert [error for _at, error in crew.failing.values()] == ["ValueError"] * fails


def _replaced(shown: str | None = "a" * 40) -> tuple[_Alone, Work, Repo]:
    """A fix was pushed in the second minute of 25 in which GitHub refuses the hub, whose state has the head `shown`
    (None: the new one)."""
    crew, work, repo = _led(machine.FIX_RUNNING)
    head = repo.head_of(repo.pulls[work.number])
    [state] = crew.hub.kept["task"]
    crew.hub.kept["task"] = [replace(state, head=shown or head)]
    work.pushed = [(60.0, machine.FIX_REVIEW, head)]
    crew.hub_refused = [(0.0, 25 * 60.0)]
    return crew, work, repo


def test_a_new_head_the_hub_cannot_read_explains_idle_work_until_it_can_read_again() -> None:
    crew, work, repo = _replaced()
    crew.wait(29 + 20)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["21 minutes"]


def test_an_outage_explains_no_idle_work_at_a_head_the_hub_has_read() -> None:
    crew, work, repo = _replaced(None)
    crew.wait(21)
    assert _judged(work, repo) == ["21 minutes"]


def test_a_job_for_a_head_the_hub_could_not_know_replaced_is_no_doubled_step_and_no_work() -> None:
    crew, work, repo = _replaced()
    order = _order(machine.FIX_REVIEW)
    assert crew.unread(work, order.head)
    work.give(Given("one", order.kind, None, order.head))
    work.give(Given(str(order.id), order.kind, None, order.head, unread=True))
    session = crew.sessions["s"]
    session.state, session.open = "working", 1
    crew.act(session, work, order)
    assert (session.state, work.busy["fix"], work.doubled) == ("idle", 0, [])
    work.give(Given(str(order.id), order.kind, None, order.head, unread=True))
    assert len(_judged(work, repo)) == 1


def test_a_session_pushes_only_once_github_is_back() -> None:
    """Red before: a session pushed while GitHub answered nobody, so the hub named work that was long done."""
    crew, github, repo = _disturbed("github_down_long")
    crew.author = "dev-one"
    _branch(repo, "trial/one", {"one.py": "1\n"})
    work = Work("one", "task", Plan(), github.open_pull(repo, "trial/one", "One", "", "dev-one").number, 0.0)
    crew.works = {work.number: work}
    crew.driver.clock.advance(30 * 60)
    crew.fix(crew.sessions["s"], work, machine.FIX_REVIEW)
    crew.driver.run(140 * 60, lambda: False)
    assert (work.pushed, work.busy["fix"]) == ([], 1)
    crew.driver.run(150 * 60, lambda: False)
    [(at, _why, _sha)] = work.pushed
    assert 145 * 60 <= at <= 146 * 60
    assert (work.busy["fix"], dict(crew.driver.failures)) == (0, {})


def test_the_annotations_tell_a_lost_runner_from_a_run_a_newer_one_replaced() -> None:
    """Red before: the stand-in had no annotations, so the hub took every lost runner for a failed check."""
    _clock, github, repo = _world()
    _branch(repo, BRANCH, {"a.py": "1\n"})
    github.open_pull(repo, BRANCH, "One", "", "dev-one")
    old, new = (github.start_run(repo, "platform-static.yml", BRANCH, "workflow_dispatch") for _ in range(2))
    github.end_run(repo, new, "cancelled", LOST_RUNNER)

    def outside(ident: int) -> bool:
        notes = _ask(github, "GET", f"/repos/{REPO}/check-runs/{ident}/annotations").json()
        return checks.outside("cancelled", [note["message"] for note in notes])

    assert (outside(old.checks[-1]), outside(new.checks[-1])) == (False, True)


def test_every_criterion_is_named_with_its_value_and_its_bound() -> None:
    work, repo = _merged(CLEAN)
    work.longest_unnamed = 11 * 60
    found = [str(one) for one in invariants.criteria(_result(), [work], repo, beside=True)]
    assert "longest unnamed wait: 11 min (max 10 min) BROKEN" in found
    assert "longest wait for work nobody does: 0 min (max 20 min)" in found
    assert "slowest call: 0 ms, no call (max 100 ms) NOT JUDGED" in found
    assert (len(found), len({line.partition(":")[0] for line in found})) == (19, 19)


def test_the_first_cause_is_the_earliest_breach_with_a_time() -> None:
    work, _repo = _merged(CLEAN)
    assert invariants.first_cause(_result(), [work], []) is None
    assert invariants.first_cause(_result(), [work], ["never ends: x"]) == "never ends: x"
    work.longest_idle, work.began["idle"] = 21 * 60, 600.0
    name = f"t1p1 #{work.number}"
    line = f"10.0m {name} begins to wait for named work nobody does"
    assert invariants.first_cause(_result(first_breaches=[(700.0, "refused: x")]), [work], ["x"]) == line
    assert invariants.first_cause(_result(first_breaches=[(300.0, "refused: x")]), [work], ["x"]) == "5.0m refused: x"


def _script() -> Any:
    source = Path(__file__).resolve().parents[3] / "scripts/coordinator_trial.py"
    spec = importlib.util.spec_from_file_location("coordinator_trial_script", source)
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_the_times_of_shards_that_run_at_once_are_not_judged() -> None:
    """Red before: eight hubs shared the machine, and each was judged as if it had it for itself."""
    script = _script()
    several = script.split(argparse.Namespace(tasks=10, shards=8, seed=1, beside=False))
    assert [(one.tasks, one.seed) for one in several[:3]] == [(2, 1), (2, 1001), (1, 2001)]
    assert (len(several), {one.beside for one in several}) == (8, {True})
    [alone] = script.split(argparse.Namespace(tasks=1, shards=8, seed=1, beside=False))
    assert not alone.beside


def test_the_short_report_has_every_criterion_and_the_first_cause_within_its_size() -> None:
    script = _script()
    work, repo = _merged(CLEAN)
    named = [str(one) for one in invariants.criteria(_result(), [work], repo)]
    broken = [f"never ends: t1p1 #{work.number} {'x' * 400}" for _ in range(50)]
    effects = disturbances.DISTURBANCES["person"].effects
    found = _result(
        verdict="fail",
        first_cause=broken[0],
        broken=broken,
        criteria=named,
        expected=dict.fromkeys(effects, "person"),
        effects={effects[0]: 3},
        pulls={"planned": 15, "published": 15},
        virtual_hours=24.0,
        real_seconds=720.0,
        cut_by_real_time=True,
        histories={"t1p1": [f"{minute}.0m something happened" for minute in range(900)]},
    )
    text = script.report(found)
    assert len(text.encode()) <= script.REPORT_BYTES
    assert text.startswith("verdict: fail; 15 of 15 pull requests published")
    assert f"first cause: never ends: t1p1 #{work.number}" in text
    assert all(line in text for line in named)
    assert f"{effects[0]} 3x" in text
    assert f"{effects[1]} 0x" in text
    assert text.endswith("899.0m something happened")


def test_an_effect_that_happened_breaks_nothing() -> None:
    assert invariants.unproven({"it broke": "crash"}, {"it broke": 1}) == []


def test_an_error_is_explained_only_while_its_disturbance_runs() -> None:
    down = Explained("github_down", disturbances.OF_GITHUB, 60, 120)
    said = [(90.0, "agent_hub.pulls failed"), (130.0, "agent_hub.pulls failed"), (90.0, "agent_hub.coordinator x")]
    assert invariants.unexplained("logged error", said, [down]) == [
        "logged error: agent_hub.pulls failed (1 times, first at 2m)",
        "logged error: agent_hub.coordinator x (1 times, first at 2m)",
    ]


def _disturbed(name: str) -> tuple[_Alone, GitHub, Repo]:
    """A crew beside a stand-in of GitHub, with the disturbance `name` begun."""
    _clock, github, repo = _world()
    crew = _Alone(repo=repo)
    crew.github = github
    crew.deliveries = lambda _number: [1.0]
    disturbances.DISTURBANCES[name].begin(crew, True)
    return crew, github, repo


def _covered(crew: _Alone, text: str, after: float = 0.0) -> bool:
    """Whether a disturbance explains `text` so many minutes from now."""
    at = crew.driver.clock.elapsed() + after * 60
    return not invariants.unexplained("logged error", [(at, text)], crew.explained)


DISPATCH = "agent_hub.prflow.live prflow.dispatch key=x failed GitHubAppError('unavailable (502)')"
LATE = "agent_hub.coordinator.store coordinator task=x pull=y light_late cause=light_missing"
MERGING = "agent_hub.merging.executor merging.execute request failed GitHubAppError('unavailable (502)')"


def test_a_refused_start_explains_only_what_follows_it() -> None:
    """Red before: each of these explanations held for the whole trial, and `401` and `502` also inside a SHA."""
    crew, github, _repo = _disturbed("light_start_fails")
    assert not _covered(crew, DISPATCH)
    crew.driver.clock.advance(600)
    path = f"/repos/{REPO}/actions/workflows/platform-static.yml/dispatches"
    assert _ask(github, "POST", path, json={}).status_code == 502
    assert (_covered(crew, DISPATCH), _covered(crew, LATE, 16)) == (True, True)
    assert not _covered(crew, DISPATCH, -1)
    assert not _covered(crew, DISPATCH, 21)
    assert not _covered(crew, "agent_hub.coordinator.jobs task=x head=ab502cd failed")


@pytest.mark.parametrize("late", ["review_late", "light_late"])
def test_an_outage_explains_a_late_step_but_no_failed_decision(late: str) -> None:
    """Red before: the pattern had `late` as a word of its own, which neither of the hub's two texts has."""
    crew, _github, _repo = _disturbed("github_down")
    text = f"agent_hub.coordinator coordinator task=x pull=y {late} cause=z"
    assert not _covered(crew, text)
    crew.driver.clock.advance(21 * 60)
    assert (_covered(crew, text), _covered(crew, text, 20)) == (True, False)
    assert not _covered(crew, "agent_hub.coordinator coordinator task=x pull=y failed ValueError('z')")


def test_a_failed_merge_call_explains_the_merge_of_that_minute_only() -> None:
    crew, github, _repo = _disturbed("merge_fails")
    path = f"/repos/{REPO}/pulls/5001/merge"
    assert _ask(github, "PUT", path, json={}).status_code == 502
    crew.driver.clock.advance(240)
    assert _ask(github, "PUT", path, json={}).status_code == 502
    assert (_covered(crew, MERGING), _covered(crew, MERGING, 2), len(crew.explained)) == (True, False, 2)
    assert not _covered(crew, "agent_hub.merging.executor the row of a merge is gone")


def test_a_refused_token_explains_the_errors_of_that_minute_only() -> None:
    crew, github, _repo = _disturbed("expired_tokens")
    request = httpx.Request("GET", f"https://api.github.com/repos/{REPO}", headers={"Authorization": "token old"})
    assert not _covered(crew, "agent_hub.pulls.reader x failed DfxAppError('unauthorized (401)')")
    assert [github.handle(request).status_code for _ in range(2)] == [401, 401]
    assert len(crew.explained) == 1
    assert _covered(crew, "agent_hub.pulls.reader x failed DfxAppError('unauthorized (401)')")
    assert not _covered(crew, "agent_hub.pulls.reader x failed DfxAppError('unauthorized (401)')", 2)
    assert not _covered(crew, "agent_hub.pulls.reader head=ab401cd failed")


def test_only_a_lost_or_late_delivery_explains_a_late_read() -> None:
    crew, _github, _repo = _disturbed("webhooks")
    late = "agent_hub.automerge.hubfacts pulls.facts late: x#1 built 900 s after its change"
    while not crew.effects["a webhook was lost"] + crew.effects["a webhook came late"]:
        assert not _covered(crew, late)
        crew.deliveries(5001)
    assert (_covered(crew, late), _covered(crew, late, 36)) == (True, False)


def test_two_pull_requests_wait_for_each_other_only_when_the_hub_says_so_of_both() -> None:
    """Red before: two open pull requests at minute 120 counted, whatever the hub made of their merge order."""
    crew, github, repo = _disturbed("mutual_order")
    works = []
    for name in ("one", "two"):
        _branch(repo, name, {f"{name}.py": "1\n"})
        works.append(Work(name, "task", Plan(), github.open_pull(repo, name, name, "", "dev-one").number, 0.0))
    crew.tasks["task"].works = works
    first, second = (machine.State(repo=REPO, number=work.number, wait_reason=machine.EARLIER_OPEN) for work in works)
    effect = "two pull requests waited for each other"
    crew.hub.kept["task"] = [first, replace(second, wait_reason=machine.CHECKS_PENDING)]
    crew.driver.run(130 * 60, lambda: False)
    assert crew.effects[effect] == 0
    assert f"after #{works[1].number}" in repo.pulls[works[0].number].body
    crew.hub.kept["task"] = [first, second]
    crew.driver.run(132 * 60, lambda: False)
    assert (crew.effects[effect], dict(crew.driver.failures)) == (1, {})
    assert "after #" not in repo.pulls[works[0].number].body


def test_every_gap_of_the_investigation_is_reached_or_named_with_its_reason() -> None:
    named = [line.partition(": ") for line in disturbances.NOT_REACHED]
    assert all(why for _gap, _colon, why in named)
    gaps = [*disturbances.REACHED, *(gap for gap, _colon, _why in named)]
    assert sorted(gaps, key=lambda gap: int(gap[1:])) == [f"G{number}" for number in range(1, 29)]
    known = {disturbances.ITSELF, *disturbances.DISTURBANCES}
    assert {where for found in disturbances.REACHED.values() for where in found} <= known


@pytest.mark.parametrize(
    ("lines", "bad"),
    [
        (["one: exit 0 verdict: pass", "two: exit 0 verdict: pass"], []),
        (["one: exit 0 verdict: pass"], ["not passed: two has 0 verdicts"]),
        (["one: exit 0 verdict: pass", "two: exit 0 "], ["not passed: two: exit 0 "]),
        (["one: exit 137 verdict: pass", "two: exit 0 verdict: pass"], ["not passed: one: exit 137 verdict: pass"]),
        (["one: exit 0 verdict: fail", "two: exit 0 verdict: pass"], ["not passed: one: exit 0 verdict: fail"]),
        (
            ["one: exit 0 verdict: pass", "one: exit 0 verdict: pass", "two: exit 0 verdict: pass"],
            ["not passed: one has 2 verdicts"],
        ),
        (
            ["one: exit 0 verdict: pass", "two: exit 0 verdict: pass", "three: exit 0 verdict: pass"],
            ["not expected: three: exit 0 verdict: pass"],
        ),
    ],
)
def test_a_set_passes_only_with_one_verdict_of_each_name(tmp_path: Path, lines: list[str], bad: list[str]) -> None:
    """Red before: only an exit code that was written down could fail the set, so a trial without a line passed."""
    verdicts = tmp_path / "verdicts"
    verdicts.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    script = Path(__file__).resolve().parents[3] / "scripts/coordinator_trial_all.sh"
    found = subprocess.run(
        ["bash", str(script), "judge", str(verdicts), "one", "two"], capture_output=True, text=True, check=False
    )
    assert (found.stdout.splitlines(), found.returncode) == (bad, int(bool(bad)))


def test_a_slow_call_statement_or_pass_fails_unless_the_trial_ran_beside_others() -> None:
    load = {
        "statements_over_100_ms": 1,
        "routes_ms": {"GET /x": {"max": 101.0, "over": 1}, "GET /y": {"max": 99.0, "over": 0}},
        "job_pass_ms": {"slow": {"max": 61_000.0, "interval": 60_000.0}, "fast": {"max": 1.0, "interval": 60_000.0}},
    }
    work, repo = _merged(CLEAN)
    assert _verdict(work, repo, load=load) == [
        "1 statements over 100 ms",
        "route over 100 ms: GET /x: 101.0 ms (1 calls)",
        "a pass longer than its interval: slow: 61000.0 of 60000.0 ms",
    ]
    assert invariants.broken(_result(load=load), [work], repo, beside=True) == []


def test_a_pull_request_in_the_wrong_task_or_led_outside_is_a_mix_up() -> None:
    crew = _Alone(Work("t1p1", "task", Plan(), 5001))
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


def test_a_restart_covers_every_module_of_the_hub_but_the_named_ones() -> None:
    """Red before: only the packages of a list by hand were looked at."""
    names = {module.__name__ for module in modules()}
    loaded = {name for name in sys.modules if name.partition(".")[0] == "agent_hub" and not name.endswith("__main__")}
    assert loaded - names == {name for name in EXCEPT if name in sys.modules}
    assert {"agent_hub.operations.jobs", "agent_hub.tasks.reader", "agent_hub.github_calls"} <= names
    assert all(EXCEPT.values())


HOLDER = """
import functools
import itertools
import queue
import weakref
from concurrent.futures import ThreadPoolExecutor


class Key:
    pass


KEY = Key()
NESTED = ({"inner": [1]}, frozenset({2}))
PLAIN = (1, "a", frozenset({2}))
WEAK = weakref.WeakKeyDictionary()
COUNT = 0
LINES = queue.SimpleQueue()
TURNS = ({"next": itertools.count(1)},)
WORKER = ThreadPoolExecutor(max_workers=2)
DONE = []


class Kept:
    @staticmethod
    @functools.lru_cache
    def asked(value):
        return [value]


def count():
    global COUNT
    COUNT += 1
"""


def _holder(tmp_path: Path) -> Any:
    """A module of the hub that keeps something in every way a walk must see."""
    source = tmp_path / "holder.py"
    source.write_text(HOLDER, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("agent_hub.holder_of_the_trial", source)
    assert spec is not None
    assert spec.loader is not None
    found = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(found)
    return found


def test_a_restart_forgets_what_lies_in_a_tuple_a_weak_mapping_and_a_global_name(tmp_path: Path) -> None:
    held = _holder(tmp_path)
    memory = Memory([held])
    name = "agent_hub.holder_of_the_trial"
    assert memory.names == {f"{name}.{one}" for one in ("KEY", "NESTED", "WEAK", "COUNT", "TURNS", "DONE")}
    assert memory.lost == {f"{name}.LINES", f"{name}.TURNS"}
    held.NESTED[0]["inner"].append(2)
    held.NESTED[0]["more"] = 1
    held.WEAK[held.KEY] = 1
    held.KEY.seen = True
    held.count()
    first = held.Kept.asked(1)

    def work() -> None:
        time.sleep(0.05)
        held.DONE.append(1)

    for _ in range(3):
        held.WORKER.submit(work)
    memory.restore()
    assert (held.NESTED[0], len(held.WEAK), vars(held.KEY), held.COUNT) == ({"inner": [1]}, 0, {}, 0)
    assert held.Kept.asked(1) is not first
    assert held.DONE == []  # the work of its threads ended before, so nothing comes after it
    held.WORKER.shutdown()
    assert held.DONE == []


class _Process(HubProcess):
    """The hub process without a database: its app is only counted."""

    def __init__(self, driver: Driver) -> None:
        super().__init__(driver.clock, GitHub(driver.clock, TREE), driver)
        self._memory = Memory([coordinator_jobs, noted])
        self.began = 0

    def _start(self) -> None:
        self.began += 1

    def _rebind(self) -> None:
        assert (coordinator_jobs._stepped, noted.NOTED._called) == ({}, False)

    def start_jobs(self) -> None:
        self.driver.start_jobs([Job("trial.job", 60.0, lambda _context: None)], self.run_job, {})

    def run_job(self, job: Job) -> object:
        coordinator_jobs._stepped[UUID(int=1)] = 1.0
        noted.NOTED._called = True
        if self.restarts < 2:
            self.driver.die()
        return None


def test_the_hub_that_dies_starts_again_with_nothing_in_memory_and_the_trial_goes_on() -> None:
    noted.NOTED._called = False
    coordinator_jobs._stepped.clear()
    crew, work, repo = _led(machine.CHECKS_PENDING)
    process = _Process(crew.driver)
    crew.driver.every(60, "sample", crew.sample, 60)
    process.start_jobs()
    crew.driver.run(30 * 60, lambda: False)
    assert (process.restarts, process.began, crew.driver.deaths) == (2, 2, 2)
    assert _judged(work, repo) == []
    assert crew.driver.failures == {}
    coordinator_jobs._stepped.clear()
    noted.NOTED._called = False


def test_a_restart_that_fails_fails_the_trial() -> None:
    crew, work, repo = _led(machine.CHECKS_PENDING)
    process = _Process(crew.driver)
    process._memory = cast(Any, SimpleNamespace(restore=lambda: 1 / 0))
    process.start_jobs()
    crew.driver.run(5 * 60, lambda: False)
    work.ended = 100.0
    assert _verdict(work, repo, failures=dict(crew.driver.failures)) == ["failed: death (1 times)"]
    coordinator_jobs._stepped.clear()
    noted.NOTED._called = False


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
