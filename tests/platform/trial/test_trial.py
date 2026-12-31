"""The trial's own logic, without a database and without the hub: the history and the conflicts of its stand-in of
GitHub, the order of its driver, its figures and its limits (`scripts/coordinator_trial.py` runs the trial itself)."""

from __future__ import annotations

import json
import threading
from collections import Counter
from typing import Any

import httpx
import pytest

from agent_hub.audit import chain
from agent_hub.jobs import Job, runner
from tests.platform.hub.dfx_app.support import INSTALLATION
from tests.platform.trial import disturbances, figures, invariants
from tests.platform.trial.actors import Plan, Work
from tests.platform.trial.clock import START, VirtualClock
from tests.platform.trial.driver import Driver
from tests.platform.trial.github import BOT, DEFAULT, REPO, GitHub, Repo, UnknownRoute
from tests.platform.trial.load import AuditLock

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


def test_a_review_of_one_head_that_began_twice_and_a_job_given_twice_are_named() -> None:
    work, repo = _merged([(1, "clean"), (2, "clean")])
    work.doubled.append("Review 1 of abc began while one of the same head ran")
    work.given[("review_1", "a" * 40)] = 2
    empty = {"doubled_writes": [], "unknown_routes": {}, "failures": {}}
    load = {"statements_over_100_ms": 0, "routes_ms": {}}
    work.ended = 1.0
    [line] = invariants.broken({**empty, "load": load}, [work], repo)
    assert line.startswith("doubled step: t1p1")
    assert figures.repeated([work]) == [f"t1p1 #{work.number}: review_1 for aaaaaaaa 2 times"]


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


def _merged(reviews: list[tuple[int, str]]) -> tuple[Work, Repo]:
    _clock, github, repo = _world()
    head = _branch(repo, "trial/t1p1", {"a.py": "1\n"})
    pull = github.open_pull(repo, "trial/t1p1", "One", "", "dev-one")
    for file in ("platform-pr-check.yml", "platform-static.yml"):
        github.end_run(repo, github.start_run(repo, file, "trial/t1p1", "workflow_dispatch"), "success")
    work = Work("t1p1", "task", Plan(), pull.number, 0.0)
    work.reviewed = [(float(index), run, head, result) for index, (run, result) in enumerate(reviews)]
    github.merge(repo, pull, BOT)
    return work, repo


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


def test_every_profile_plans_every_pull_request() -> None:
    for profile in disturbances.PROFILES:
        found = disturbances.plans(profile, 2, 5)
        assert [len(own) for own in found] == [5, 5]
    assert json.dumps([dict(plan.rounds) for plan in disturbances.plans("findings", 1, 5)[0]]) == (
        '[{}, {"1": 1}, {}, {"1": 2}, {"2": 1}]'
    )
