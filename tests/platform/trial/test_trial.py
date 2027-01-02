"""The trial's own logic, without a database and without the hub: the history and the conflicts of its stand-in of
GitHub, the order of its driver, its figures and its limits (`scripts/coordinator_trial.py` runs the trial itself)."""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import psycopg
import pytest
from psycopg import pq

from agent_hub.audit import chain
from agent_hub.automerge import hubfacts
from agent_hub.coordinator import checks, failing, light, machine, noted, texts
from agent_hub.coordinator import jobs as coordinator_jobs
from agent_hub.db.whole import WholeCursor
from agent_hub.health import restarts
from agent_hub.http import maximum, timing
from agent_hub.jobs import Job, runner
from agent_hub.merging import jobs as merging_jobs
from agent_hub.pulls import github_app, own_change, review_carry
from agent_hub.subscriptions import jobs as subscription_jobs
from tests.platform.hub.conftest import TEST_POSTGRES
from tests.platform.hub.dfx_app.support import INSTALLATION
from tests.platform.trial import actors, disturbances, figures, invariants, jobtext, where
from tests.platform.trial import process as trial_process
from tests.platform.trial.actors import (
    AGAIN,
    ENDED_CHECKS,
    FOLLOWED,
    KEPT_OF,
    MARKS,
    MOVED,
    TRIES,
    WORKED,
    WRONG,
    Crew,
    Explained,
    Given,
    Piece,
    Plan,
    Session,
    Task,
    Times,
    Work,
    body_of,
    reason_of,
    states_of,
)
from tests.platform.trial.clock import START, VirtualClock
from tests.platform.trial.driver import Driver, Passes
from tests.platform.trial.github import (
    ACTIONS,
    BOT,
    CANCELLED_RUN,
    DEFAULT,
    FAILED_STEP,
    LOGIN,
    LOST_RUNNER,
    OUR_APP,
    OUTSIDE,
    PER_HOUR,
    REPLACED_RUN,
    REPO,
    TIME_LIMIT,
    Check,
    GitHub,
    Pull,
    Repo,
    Run,
    UnknownRoute,
    _both,
    blob_sha,
)
from tests.platform.trial.load import AuditLock
from tests.platform.trial.memory import EXCEPT, Memory, modules, unheld
from tests.platform.trial.process import HubProcess, Notes, NotLocal, local_server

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


class _Reader:
    """The client of the hub's reader, over the stand-in alone."""

    def __init__(self, github: GitHub) -> None:
        self.github = github

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> github_app.RestAnswer:
        answer = _ask(self.github, "GET", path, params=params or {})
        assert answer.status_code == 200, (path, keep)
        return github_app.RestAnswer(answer.json(), answer.headers.get("link", ""))

    async def graphql(self, query: str, variables: Any = None) -> github_app.GraphQLAnswer:
        answer = _ask(self.github, "POST", "/graphql", json={"query": query, "variables": variables}).json()
        return github_app.GraphQLAnswer(answer["data"], github_app._issues(answer.get("errors")))


def test_the_hub_compares_a_head_that_took_the_base_in() -> None:
    """Red before: GitHub did not know the query for the files of both heads, nor the one for a change of the base
    branch. Either ended the whole pass of the hub's reader, each time again, so no facts were built any more."""
    _clock, github, repo = _world()
    reviewed = _branch(repo, "one", {"src/trial/shared.py": "SHARED = 1\n", "src/one.py": "ONE = 1\n"})
    pull = github.open_pull(repo, "one", "One", "", "dev-one")
    repo.push(DEFAULT, {"src/other.py": "OTHER = 1\n"}, "Change another file.", "dev-two")
    head = repo.take_base(pull, "dev-one")
    ident = UUID(int=1)
    due = review_carry.Due(ident, ident, REPO, pull.number, DEFAULT, head, 1, ident, reviewed)
    judged = asyncio.run(review_carry.judge(cast(Any, _Reader(github)), due))
    assert (judged.proof, judged.reason, judged.new_base) == (review_carry.PATCH, None, repo.branches[DEFAULT])
    assert github.unknown == []


def test_a_query_for_files_at_commits_is_answered_as_github_answers_it() -> None:
    _clock, github, repo = _world()
    before = repo.branches[DEFAULT]
    after = _branch(repo, "one", {"src/one.py": "ONE = 1\n"})
    files = [own_change.File(name, own_change.OPEN) for name in ("src/one.py", "src/trial", "README.md")]
    answer = asyncio.run(_Reader(github).graphql(*review_carry._query(REPO, files, (before, after, "f" * 40))))
    first, second, none = (answer.data["repository"][f"c{at}"] for at in range(3))
    assert (first["oid"], second["oid"], none) == (before, after, None)
    assert first["f0"] is None
    assert second["f0"] == {"mode": 0o100644, "oid": blob_sha("ONE = 1\n")}
    assert (first["f1"]["mode"], first["f1"]) == (0o040000, second["f1"])
    assert first["f2"] == second["f2"] == {"mode": 0o100644, "oid": blob_sha(TREE["README.md"])}
    assert [(issue.type, issue.path) for issue in answer.issues] == [("NOT_FOUND", ("repository", "c0", "f0"))]
    with pytest.raises(UnknownRoute):
        asyncio.run(_Reader(github).graphql("query($owner: String!) { x }", {"owner": LOGIN, "name": "agent"}))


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


def test_a_refused_merge_is_doubled_only_when_it_is_asked_again_or_was_done() -> None:
    """Red before: every refused merge counted as a doubled write, also the first one of a draft."""
    _clock, github, repo = _world()
    _branch(repo, "one", {"a.py": "1\n"})
    pull = github.open_pull(repo, "one", "One", "", "dev-one")
    path = f"/repos/{REPO}/pulls/{pull.number}/merge"
    assert _ask(github, "PUT", path, json={}).status_code == 405
    assert figures.doubled(github) == []
    assert figures.refused(github) == [f"0s merge {REPO}#{pull.number}: a draft"]
    assert _ask(github, "PUT", path, json={}).status_code == 405
    assert (len(figures.doubled(github)), len(figures.refused(github))) == (1, 1)
    pull.draft = False
    assert _ask(github, "PUT", path, json={"sha": "f" * 40}).status_code == 409
    assert _ask(github, "PUT", path, json={}).status_code == 200
    assert len(figures.doubled(github)) == 1
    assert _ask(github, "PUT", path, json={}).status_code == 405
    assert len(figures.doubled(github)) == 2


def test_the_base_is_merged_into_exactly_the_expected_head_and_never_over_a_conflict() -> None:
    """`PUT /pulls/{n}/update-branch` (ADR-1660 section 4), as the hub's executor calls it."""
    _clock, github, repo = _world()
    head = _branch(repo, "one", {"a.py": "1\n"})
    pull = github.open_pull(repo, "one", "One", "", "dev-one")
    told: list[tuple[int, str]] = []
    github.on_change = lambda _repo, number, reason: told.append((number, reason))
    path = f"/repos/{REPO}/pulls/{pull.number}/update-branch"
    answer = _ask(github, "PUT", path, json={"expected_head_sha": head})
    assert (answer.status_code, answer.json()["message"]) == (422, "There are no new commits on the base branch.")
    tip = repo.push(DEFAULT, {"b.py": "1\n"}, "Base.", "dev-two")
    answer = _ask(github, "PUT", path, json={"expected_head_sha": "f" * 40})
    assert (answer.status_code, answer.json()["message"]) == (422, "expected head sha didn't match current head ref.")
    assert (repo.head_of(pull), told) == (head, [])
    assert _ask(github, "PUT", path, json={"expected_head_sha": head}).status_code == 202
    merged = repo.head_of(pull)
    assert repo.commits[merged].parents == (head, tip)
    assert [file["filename"] for file in repo.files_of(pull)] == ["a.py"]
    assert told == [(pull.number, "pull_request")]
    repo.push(DEFAULT, {"a.py": "2\n"}, "The same file.", "dev-two")
    assert _ask(github, "PUT", path, json={"expected_head_sha": merged}).status_code == 422
    assert repo.head_of(pull) == merged
    github.close(repo, pull)
    assert _ask(github, "PUT", path, json={"expected_head_sha": merged}).status_code == 422
    assert [write.kind for write in github.writes if write.effect] == ["base"]
    assert figures.doubled(github) == []
    assert _ask(github, "PUT", f"/repos/{REPO}/pulls/9/update-branch", json={}).status_code == 404


def test_a_moved_base_leaves_the_base_sha_of_an_open_pull_request() -> None:
    """As at GitHub: a hub that takes `base.sha` for the tip of the base must fail in a trial."""
    _clock, github, repo = _world()
    _branch(repo, "one", {"a.py": "1\n"})
    pull = github.open_pull(repo, "one", "One", "", "dev-one")
    before = repo.branches[DEFAULT]
    tip = repo.push(DEFAULT, {"b.py": "1\n"}, "Base.", "dev-two")
    path = f"/repos/{REPO}/pulls/{pull.number}"
    assert _ask(github, "GET", path).json()["base"]["sha"] == before
    repo.push("one", {"a.py": "2\n"}, "Again.", "dev-one")
    assert _ask(github, "GET", path).json()["base"]["sha"] == tip


def test_a_conflict_adds_what_is_new_and_not_the_whole_file_again() -> None:
    """Red before: the resolved file held both sides whole, so it doubled with every conflict."""
    assert _both("a\nb\n", "a\nc\n") == "a\nb\nc\n"
    text = "START = 0\n"
    for step in range(20):
        text = _both(f"{text}BASE_{step} = 1\n", f"{text}HEAD_{step} = 1\n")
    assert len(text.splitlines()) == 41
    _clock, github, repo = _world()
    _branch(repo, "one", {"src/trial/shared.py": "SHARED = 0\nONE = 1\n"})
    pull = github.open_pull(repo, "one", "One", "", "dev-one")
    repo.push(DEFAULT, {"src/trial/shared.py": "SHARED = 0\nTWO = 2\n"}, "Base.", "dev-two")
    head = repo.take_base(pull, "dev-one")
    assert repo.commits[head].files["src/trial/shared.py"] == "SHARED = 0\nTWO = 2\nONE = 1\n"


def test_rest_and_graphql_have_a_budget_each_and_refuse_at_zero() -> None:
    """Red before: both used one budget, and a request over it was answered."""
    clock, github, repo = _world()
    sha, path = _branch(repo, "one", {"a.py": "1\n"}), f"/repos/{REPO}"
    query = {"query": "query pull($owner: String!) { x }", "variables": {"owner": "no", "name": "one"}}
    first = _ask(github, "GET", path)
    used = github.used["core"]
    assert _ask(github, "GET", path, headers={"If-None-Match": first.headers["etag"]}).status_code == 304
    assert github.used["core"] == used  # an unchanged answer costs nothing
    github.used["core"] = PER_HOUR
    dispatch = {"ref": "one", "inputs": {"head": sha}}
    spent = _ask(github, "POST", f"{path}/actions/workflows/platform-static.yml/dispatches", json=dispatch)
    assert (spent.status_code, spent.headers["x-ratelimit-remaining"], repo.runs) == (403, "0", {})
    assert _ask(github, "POST", "/graphql", json=query).json()["errors"][0]["type"] == "NOT_FOUND"
    github.used.update({"core": -PER_HOUR, "graphql": PER_HOUR})
    assert _ask(github, "GET", path).status_code == 200
    told = _ask(github, "POST", "/graphql", json=query)
    assert (told.status_code, told.json()["errors"][0]["type"]) == (200, "RATE_LIMITED")
    assert github.over_budget == 2
    clock.advance(3600)
    assert _ask(github, "POST", "/graphql", json=query).json()["errors"][0]["type"] == "NOT_FOUND"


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


@pytest.mark.parametrize("hours", [0, 14, 40])
def test_no_time_is_due_before_the_clock_of_the_hub_has_reached_it(hours: int) -> None:
    clock = VirtualClock()
    clock.move_to(hours * 3600)
    for step in range(3000):
        clock.advance(0.012347)
        seconds = (0.2, 0.3, 0.6, step / 7000)[step % 4]
        target = clock.monotonic() + seconds
        clock.move_to(clock.due(seconds))
        assert 0 <= clock.monotonic() - target < 0.000003
    before = clock.elapsed()
    assert clock.due(0.0) == before


def test_a_job_that_waits_for_its_time_never_wakes_before_it_after_fourteen_hours() -> None:
    """Red before: the clock rounds to microseconds, so a wake came a step early; the job then found nothing due, as
    `agent_hub.coordinator.jobs` judges it, and waited for its next pass of a minute."""
    driver = Driver(VirtualClock())
    driver.clock.move_to(14 * 3600 + 0.123457)
    waits = [driver.clock.monotonic()]
    early: list[float] = []

    def pass_(_job: Job) -> None:
        began = driver.clock.monotonic()
        if waits[-1] > began:
            early.append(driver.clock.elapsed())
            return
        waits.append(began + (0.2, 0.3, 0.6)[len(waits) % 3])
        runner.wake("trial.job", waits[-1] - driver.clock.monotonic())

    job = Job("trial.job", 60.0, lambda _context: None, wakeable=True)
    driver.start_jobs([job], pass_, {"trial.job": 0.0})
    driver.run(14 * 3600 + 600, lambda: False)
    driver.stop_jobs()
    assert early == []
    assert len(waits) > 1500  # 0.37 seconds each on average: none waited for the pass of a minute
    assert driver.failures == {}


def test_a_write_after_the_last_end_is_still_seen_and_a_cut_says_what_was_not() -> None:
    """Red before: the trial ended with its last pull request, so a write of the next pass was never judged."""
    driver = Driver(VirtualClock())
    seen: list[float] = []
    driver.every(60, "sweep", lambda: seen.append(driver.clock.elapsed()), 60)
    driver.run(600, lambda: len(seen) == 1)
    assert driver.observe(300, lambda: False) == (0, 0)
    assert seen[-1] == 360
    assert driver.observe(300, lambda: seen[-1] >= 480) == (180, 1)
    assert driver.observe(10, lambda: True) == (0, 0)  # nothing was due in them, so nothing was missed


def test_a_cut_in_the_last_moment_says_what_was_still_due_in_it() -> None:
    """Red before: the clock stood at the end already, so the event behind the cut counted as observed."""
    driver = Driver(VirtualClock())
    ran: list[str] = []
    for name in ("first", "second"):
        driver.after(300, name, partial(ran.append, name))
    assert driver.observe(300, lambda: bool(ran)) == (0, 1)
    assert ran == ["first"]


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


@pytest.mark.parametrize(
    ("query", "row", "holds"),
    [
        (chain.TRY_AUDIT_LOCK, (False,), 0),
        (chain.TRY_AUDIT_LOCK, None, 0),
        (chain.TRY_AUDIT_LOCK, (True,), 1),
        (chain._LOCK_TRYING, ("read committed", False), 0),
        (chain._LOCK_TRYING, ("read committed", True), 1),
    ],
)
def test_a_try_holds_the_audit_lock_only_when_its_answer_says_so(query: str, row: Any, holds: int) -> None:
    """Red before: a failed try counted as a hold until the end of its transaction."""
    lock = AuditLock(lambda *_query, **_options: None)
    read = lock.reading(lambda cursor: cursor)
    lock.done(query, 0.0)
    assert read(row) == row
    assert read((True,)) == (True,)  # the answer of another statement
    lock.done("COMMIT", 0.0, command=True)
    assert sum(len(held) for held in lock.seconds.values()) == holds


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
    load: dict[str, Any] = {"statements_ms": {}, "routes_ms": {}, "job_pass_ms": {}}
    nothing: dict[str, Any] = {
        "doubled_writes": [],
        "forbidden_reruns": [],
        "writes_outside": [],
        "mixed_up": [],
        "wrong_jobs": [],
        "network": [],
        "unknown_routes": {},
        "failures": {},
        "step_failed": [],
        "first_breaches": [],
        "unobserved_seconds": 0.0,
        "unobserved_events": 0,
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


def _tests_run(repo: Repo) -> Run:
    return next(run for run in repo.runs.values() if run.file == "platform-pr-check.yml")


def test_a_review_or_a_check_after_the_merge_counts_for_nothing() -> None:
    work, repo = _merged([(1, "clean")])
    work.reviewed.append((150.0, 2, repo.pulls[work.number].head_sha, "clean"))
    assert _verdict(work, repo) == [f"merged without what it needs: t1p1 #{work.number}: no Review 2"]
    work, repo = _merged(CLEAN, checks="failure")
    run = _tests_run(repo)
    late = Check(1, run.sha, "check", ACTIONS, run.suite, repo.clock(), "completed", "success", repo.clock())
    late.run, late.attempt = run.id, 2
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


@pytest.mark.parametrize("fake", ["our App", "another workflow", "an older attempt", "a run of another head"])
def test_only_the_newest_attempt_of_the_workflow_itself_is_its_check(fake: str) -> None:
    """Red before: a check counted by its name alone, so each of these green ones hid the red one."""
    work, repo = _merged(CLEAN, checks="failure")
    run, at = _tests_run(repo), START + timedelta(seconds=50)
    red = next(one for one in repo.checks[run.sha] if one.run == run.id and one.name == "check")
    next(one for one in repo.checks[run.sha] if one.name == "static").conclusion = "success"
    green = replace(red, id=1, conclusion="success", completed=at)
    if fake == "our App":
        green.app = OUR_APP
    elif fake == "another workflow":
        green.run = next(one.id for one in repo.runs.values() if one.file == "platform-static.yml")
    elif fake == "an older attempt":
        red.attempt = 2
    else:
        repo.runs[77] = replace(run, id=77, sha="f" * 40)
        green.run = 77
    repo.checks[run.sha].append(green)
    assert invariants.unreviewed(work, repo) == "the check check of platform-pr-check.yml is not green"
    green.app, green.run, green.attempt = red.app, red.run, red.attempt + 1
    assert invariants.unreviewed(work, repo) is None


@pytest.mark.parametrize(("ended", "open_then"), [(None, True), (101, True), (100, False), (99, False)])
def test_a_merge_before_an_earlier_pull_request_of_its_order_fails(ended: int | None, open_then: bool) -> None:
    """Red before: only reviews and checks were judged, so a hub that left the merge order aside passed."""

    def names(github: GitHub, repo: Repo, pull: Pull) -> None:
        _branch(repo, "two", {"two.py": "1\n"})
        earlier = github.open_pull(repo, "two", "Two", body_of("two"), "dev-one")
        pull.body = body_of("one").replace(actors.NO_ORDER, f"- Merge order: after #{earlier.number}")

    work, repo = _merged(CLEAN, names)
    repo.pulls[5002].closed_at = None if ended is None else START + timedelta(seconds=ended)
    why = f"merged without what it needs: t1p1 #{work.number}: the earlier #5002 of its merge order was open"
    assert _verdict(work, repo) == [why] * open_then


@pytest.mark.parametrize(("by", "fails"), [(BOT, True), ("dev-one", True), (disturbances.STRANGER, False)])
def test_a_merge_of_a_draft_a_person_holds_fails(by: str, fails: bool) -> None:
    """Red before: a hub that took the hold of a person away and merged passed."""

    def holds(github: GitHub, repo: Repo, pull: Pull) -> None:
        github.set_draft(repo, pull, True, disturbances.STRANGER)
        github.set_draft(repo, pull, False, by)

    assert invariants.unreviewed(*_merged(CLEAN, holds)) == ("a person held the draft" if fails else None)


def test_light_checks_before_a_clean_review_1_fail() -> None:
    """Red before: only the merge was judged, so a hub that started the checks first passed."""
    work, repo = _merged(CLEAN)
    sha = repo.pulls[work.number].head_sha
    work.reviewed = [(60.0, *one[1:]) for one in work.reviewed]
    line = f"platform-pr-check.yml of {sha[:8]} began at 0.8m: no Review 1"
    assert _verdict(work, repo) == [f"light checks too early: t1p1 #{work.number}: {line}"]
    for run in repo.runs.values():  # what was started for a head the branch had left checks nothing
        run.moved = True
    assert _verdict(work, repo) == []


def test_light_checks_after_a_review_1_with_findings_fail_and_after_a_carried_one_do_not() -> None:
    [line] = invariants.light_too_early(*_merged([(1, "findings")]))
    assert line.endswith("the newest Review 1 has findings")
    assert invariants.light_too_early(*_merged(CLEAN, _other_side("b.py"))) == []
    [line] = invariants.light_too_early(*_merged(CLEAN, _other_side("a.py")))
    assert line.endswith("Review 1 is of another head")


def test_a_job_for_review_2_before_green_light_checks_fails() -> None:
    """Red before: the time a job was ordered at was not kept."""
    work, repo = _merged(CLEAN)
    sha = repo.pulls[work.number].head_sha
    work.given = [Given("one", machine.REVIEW_2, None, sha, ordered=60.0)]
    assert _verdict(work, repo) == []
    work.given = [Given("one", machine.REVIEW_2, None, sha, ordered=40.0)]
    line = f"ordered for {sha[:8]} at 0.7m: the check check of platform-pr-check.yml is not green"
    assert _verdict(work, repo) == [f"Review 2 too early: t1p1 #{work.number}: {line}"]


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


@pytest.mark.parametrize("name", [machine.PARKED, machine.SESSION_BUSY])
def test_what_the_hub_says_on_an_undelivered_job_is_its_reason(name: str) -> None:
    """Red before: only the reason of the step was read, so a job the hub names as waiting had none."""
    work, late = Work("t1p1", "task", Plan()), START + timedelta(minutes=16)
    named = {"parked": True} if name == machine.PARKED else {"held": name}
    job = replace(_order(machine.CONFLICT), **cast(Any, named))
    assert reason_of(machine.State(order=job), work, START) == "job: conflict (undelivered)"
    assert reason_of(machine.State(order=job), work, late) == f"wait: {name}"
    assert reason_of(machine.State(order=replace(job, delivered_at=START)), work, late) is None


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
        self.ended: list[str] = []
        """The sessions of a device the hub ended."""
        self.answers: list[httpx.Response] = []
        """What it answers the next posts, before `record`."""
        self.sent: list[Any] = []
        """The body of each post."""
        self.asked = 0
        """How many requests were made anew."""
        self.followed: tuple[str, bool] = ("idle", False)
        """Its state of the main session, and whether the task has a newer one (`actors.FOLLOWED`)."""
        self.moved: list[tuple[Any, ...]] = []
        """What it says of the main session of a lost device (`actors.MOVED`)."""
        self.stored: list[tuple[str, tuple[object, ...]]] = []
        """Each statement the trial ran, and each device it reported as there or gone."""
        self.scene = SimpleNamespace(
            device=SimpleNamespace(id="d"),
            other_device=SimpleNamespace(id="e"),
            wg_event=lambda _device, kind, ref: {"header": {"id": f"{kind} of {ref}"}},
        )
        self.outbox = SimpleNamespace(
            position=lambda _device: 4, now=lambda: "now", event=lambda seq, _event: {"origin_seq": seq, "body": {}}
        )
        self.looked = 0
        self.fresh = False
        """Whether it wrote a state since it was asked last."""

    def wrote(self) -> bool:
        found, self.fresh = self.fresh, False
        return found

    def execute(self, query: str, *params: object) -> None:
        self.stored.append((query, params))

    def online(self, device: Any, _capacity: object) -> None:
        self.stored.append(("online", (device.id,)))

    def offline(self, device: Any) -> None:
        self.stored.append(("offline", (device.id,)))

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        if query == FOLLOWED:
            return [self.followed]
        if query == MOVED:
            return self.moved
        if query == MARKS:
            self.looked += 1  # each look finds every state written anew
            return [(task, self.looked) for task in self.kept]
        if "('stopped', 'failed')" in query:
            return [(one,) for one in self.ended]
        found = []
        for task, (first, *others) in self.kept.items():
            value = {**first.json(START), "others": {str(one.number): one.json(START) for one in others}}
            found.append((task, {**value, failing.FAILED: self.failed} if self.failed else value))
        if query == KEPT_OF:
            return [(task, value) for task, value in found if task in cast(list[str], params[0])]
        return [(value,) for task, value in found if task == params[0]] if params else found

    def transition(self, session: str, state: str, _reason: str | None = None, **_device: object) -> None:
        self.told.append((session, state))

    def request(self, *_params: object, **_device: object) -> dict[str, Any]:
        self.asked += 1
        return {"operation_id": self.asked}

    def client(self, _device: object) -> _Hub:
        return self

    def post(self, _path: str, *, json: object) -> httpx.Response:
        self.sent.append(json)
        return self.answers.pop(0) if self.answers else httpx.Response(200, json={"review_record": self.record})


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
        self.lost, self.mixed, self.reporting = set(), set(), set()
        self.back = {}
        self.refusals, self.explained, self.samples, self.reviews = [], [], [], []
        self.effects, self.other_notices = Counter(), Counter()
        self.failing, self.hub_refused, self.github_away = {}, [], []
        self.wrong_jobs, self.known_jobs, self.kept_before = [], set(), {}
        self.checks_end = lambda _repo, _run: "success"
        self.arrives = lambda _number: True
        self._moments, self._marks, self._states, self._found = set(), {}, {}, ({}, {})
        self._parked, self._begun = {}, {}

    def helper(self, parent: Session, profile: str) -> Session:
        return Session("h", parent.task, parent.device, parent=parent.id)

    def wait(self, minutes: int) -> None:
        """So many minutes pass, each with its sample; what was changed before is seen at once."""
        self.sample()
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


@pytest.mark.parametrize("works", [False, True], ids=["at rest", "in a turn"])
def test_a_job_that_waits_for_a_turn_nobody_has_fails_after_its_bound(works: bool) -> None:
    """The name on the job excuses nothing: it says that a turn runs, so without one nobody does that work."""
    crew, work, repo = _led(None)
    job = replace(_order(machine.REVIEW_1), held=machine.SESSION_BUSY)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=job)]
    crew.sessions["s"].state = "working" if works else "idle"
    crew.wait(16 + 20)  # the sample of minute 16 is the first one after the job's own 15 minutes
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ([] if works else ["21 minutes"])


def _held(name: str) -> tuple[_Alone, Work, Repo]:
    """An open pull request whose job no session got, with the hub's reason `name` on the job."""
    crew, work, repo = _led(None)
    job = replace(_order(machine.REVIEW_1), held=name)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=job)]
    return crew, work, repo


@pytest.mark.parametrize(
    ("name", "lost", "true"),
    [
        (machine.SESSION_OFFLINE, "", False),
        (machine.SESSION_OFFLINE, "d", True),
        (machine.SESSION_OFFLINE, "e", False),
        (machine.SESSION_PAUSED, "", False),
        (machine.SESSION_PAUSED, "d", False),
        (machine.SESSION_UPDATING, "", False),
        (machine.SESSION_UPDATING, "d", False),
        (machine.NO_DEVICE, "", False),
        (machine.NO_DEVICE, "d", False),
        (machine.NO_DEVICE, "de", True),
    ],
)
def test_a_reason_about_a_device_counts_only_where_the_trials_own_devices_confirm_it(
    name: str, lost: str, true: bool
) -> None:
    """Red before: the hub's word was taken, so a wrong reason hid a job nobody got for hours. The session's device is
    `d`, the other one `e`."""
    crew, work, repo = _held(name)
    crew.lost.update(lost)
    crew.wait(16 + 10)  # the sample of minute 16 is the first one after the job's own 15 minutes
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ([] if true else ["11 minutes"])
    assert set(work.waits) == {"job: review_1 (undelivered)", f"wait: {name}{'' if true else WRONG}"}


def test_a_device_that_came_back_just_now_still_counts_as_offline_for_the_hubs_own_bound() -> None:
    """Red before: a hub that never noticed the return could name the session offline without an end."""
    crew, work, repo = _held(machine.SESSION_OFFLINE)
    crew.lost.add("d")
    crew.wait(20)
    crew.returned(crew.sessions["s"].device)
    crew.wait(15 + 10)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


def test_a_job_that_waited_for_a_turn_has_its_time_of_delivery_from_the_end_of_that_turn() -> None:
    """Red before: the time counted from the order, so a job parked for 30 minutes had no reason once it was offered."""
    crew, work, repo = _led(None)
    parked = replace(_order(machine.CONFLICT), parked=True, waited=True)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=parked)]
    crew.sessions["s"].state = "working"
    crew.wait(30)
    crew.sessions["s"].state = "idle"
    free = replace(parked, parked=False, offered=START + timedelta(minutes=30))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=free)]
    crew.wait(16 + 10)
    assert _judged(work, repo) == []
    assert work.waits["job: conflict (undelivered)"] == (16 + 16) * 60
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


@pytest.mark.parametrize(
    ("kind", "parked", "offer", "begin"),
    [
        (machine.REVIEW_1, 0, 10, 0),
        (machine.REVIEW_1, 5, 5, 0),
        (machine.CONFLICT, 0, 10, 0),
        (machine.CONFLICT, 5, 30, 5),
    ],
    ids=["a review", "a review named parked", "a job never parked", "an offer after the real end"],
)
def test_an_offer_no_end_of_a_parking_confirms_moves_no_time_of_delivery(
    kind: str, parked: int, offer: int, begin: int
) -> None:
    """Red before: the hub's word was taken, so a wrong offer hid how long nobody got the job."""
    crew, work, repo = _led(None)
    job = _order(kind)
    if parked:
        held = replace(job, parked=True)
        crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=held)]
        crew.sessions["s"].state = "working"
        crew.wait(parked)
        crew.sessions["s"].state = "idle"
    free = replace(job, offered=START + timedelta(minutes=offer))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=free)]
    crew.wait(begin - parked + 16 + 10)  # the sample of minute 16 is the first one after the job's own 15 minutes
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


@pytest.mark.parametrize("state", ["idle", "suspended", "failed"])
def test_a_parking_without_a_turn_of_the_main_session_moves_no_time_of_delivery(state: str) -> None:
    """Red before: the hub's word for the parking was enough, so a job marked parked beside a session at rest got 15
    new minutes once it was offered, which hid how long nobody got it."""
    crew, work, repo = _led(None)
    parked = replace(_order(machine.CONFLICT), parked=True, waited=True)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=parked)]
    crew.sessions["s"].state = state
    crew.wait(10)
    free = replace(parked, parked=False, offered=START + timedelta(minutes=10))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=free)]
    crew.wait(6 + 10)  # the sample of minute 16 is the first one after the 15 minutes since the order
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


def test_a_parking_ends_with_the_turn_and_not_with_the_hubs_word() -> None:
    """Red before: a hub that left the job parked for 15 minutes after the turn moved its time by as much."""
    crew, work, repo = _led(None)
    parked = replace(_order(machine.CONFLICT), parked=True, waited=True)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=parked)]
    crew.sessions["s"].state = "working"
    crew.wait(5)
    crew.sessions["s"].state = "idle"
    crew.wait(15)
    free = replace(parked, parked=False, offered=START + timedelta(minutes=20))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=free)]
    crew.wait(1 + 10)  # the sample of minute 21 is the first one after the 15 minutes since the turn
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


@pytest.mark.parametrize("between", [None, machine.CHECKS_HELD], ids=["at once", "after another wait"])
def test_a_job_ordered_again_under_another_id_goes_on_with_its_wait(between: str | None) -> None:
    """Red before: each new ID brought 15 new minutes, so a hub that kept ordering one job anew and never brought it to
    a session had no wait without a reason."""
    crew, work, repo = _led(None)
    job = _order(machine.REVIEW_1)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=job)]
    crew.wait(10)
    if between is not None:
        crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, wait_reason=between)]
        crew.sample()
    again = replace(job, id=UUID(int=2), at=START + timedelta(minutes=10))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=again)]
    crew.wait((6 if between is None else 16) + 10)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


def test_a_job_ordered_after_a_person_led_begins_its_own_wait() -> None:
    """Red before: the same job ordered once the mode was on again counted from the one before the person led, so a
    right hub showed a wait without a reason. The hub keeps its last job while the mode is off."""
    crew, work, repo = _led(None)
    job = _order(machine.REVIEW_1)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=job)]
    crew.wait(10)
    crew.tasks["task"].person_leads = True
    crew.wait(40)
    crew.tasks["task"].person_leads = False
    again = replace(job, id=UUID(int=2), at=START + timedelta(minutes=50))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=again)]
    crew.wait(16 + 10)  # the sample of minute 16 is the first one after the job's own 15 minutes
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


@pytest.mark.parametrize("refused", [False, True], ids=["it ended", "it ended while GitHub refused the hub"])
def test_a_wait_for_an_earlier_pull_request_counts_only_while_one_is_open(refused: bool) -> None:
    """Red before: the hub's word was taken, so a pull request could wait for hours for one that had long ended."""
    crew, work, repo = _led(machine.EARLIER_OPEN)
    earlier = replace(repo.pulls[work.number], number=5002, state="open", body=body_of("two"))
    repo.pulls[5002] = earlier
    repo.pulls[work.number].body = body_of("one").replace(actors.NO_ORDER, "- Merge order: after #5002")
    crew.wait(60)
    earlier.state = "closed"
    if refused:
        crew.hub_refused = [(0.0, 90 * 60.0)]
    crew.wait(10 + 35 * refused)  # until minute 95 the hub may not have read it
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == ["11 minutes"]


def test_a_named_wait_that_is_no_work_and_work_that_is_done_break_nothing() -> None:
    crew, work, repo = _led(machine.CHECKS_PENDING)
    _tests_run(repo).status = "in_progress"
    crew.wait(60)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, wait_reason=machine.REVIEW_RUNNING)]
    piece = Piece(work, "review", review=(1, "a" * 40)).begin()
    crew.wait(60)
    piece.over()
    assert _judged(work, repo) == []
    assert (work.waits["wait: checks_pending"], work.waits["work: review"]) == (3600, 3600)


RUN_WAITS = [
    (machine.CHECKS_PENDING, 10, "waits for ended checks: "),
    (machine.RERUN_PENDING, 20, "nobody does the work the hub names: "),
]
"""Each reason that names a run of the head, with the minutes it may last without one and the begin of its breach."""


@pytest.mark.parametrize(("reason", "bound", "begins"), RUN_WAITS, ids=["checks", "rerun"])
def test_a_wait_for_a_run_nobody_has_open_fails_after_its_bound(reason: str, bound: int, begins: str) -> None:
    """Red before: a hub that missed the end of a run could wait six hours for it, and the trial took its word; then
    20 minutes held for both, so one that found a lost end after 11 to 19 minutes passed."""
    crew, work, repo = _led(reason)
    run = _tests_run(repo)
    run.status = "in_progress"
    crew.wait(180)
    repo.runs[77] = replace(run, id=77, sha="f" * 40, moved=True)  # an open run of another head explains nothing
    run.status = "completed"
    crew.wait(bound)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    assert _judged(work, repo) == [f"{bound + 1} minutes"]
    [line] = _verdict(work, repo)
    assert line.startswith(begins)
    cause = f"180.0m t1p1 #{work.number} begins to wait for "
    assert (invariants.first_cause(_result(), [work], [line]) or "").startswith(cause)


@pytest.mark.parametrize(("reason", "bound", "begins"), RUN_WAITS, ids=["checks", "rerun"])
def test_a_refusal_of_github_explains_a_wait_for_an_ended_run_until_the_hub_can_read_again(
    reason: str, bound: int, begins: str
) -> None:
    crew, work, repo = _led(reason)
    crew.hub_refused = [(0.0, 60 * 60.0)]
    crew.wait(60 + 5 + bound)
    assert _judged(work, repo) == []
    work.ended = None
    crew.wait(1)
    [line] = _verdict(work, repo)[1:]  # after the line that it has not ended
    assert line == f"{begins}t1p1 #{work.number}: {bound + 1} minutes"


@pytest.mark.parametrize(
    ("reason", "lines"),
    [(machine.RERUN_PENDING, []), (machine.CHECKS_PENDING, ["60 minutes"])],
    ids=["rerun", "checks"],
)
def test_a_lost_device_explains_a_missing_rerun_but_no_missed_end_of_a_run(reason: str, lines: list[str]) -> None:
    crew, work, repo = _led(reason)
    crew.lost.add("d")
    crew.wait(60)
    assert _judged(work, repo) == lines


def test_a_wait_for_ended_checks_breaks_one_limit_and_other_idle_work_beside_it_its_own() -> None:
    """Red before: one wait of 25 minutes for ended checks was named twice, as if it had two causes."""
    work, repo = _merged(CLEAN)
    work.sampled(0, ENDED_CHECKS, idle=True)
    work.sampled(25 * 60, f"wait: {machine.RERUN_PENDING}", idle=True)
    waits = f"waits for ended checks: t1p1 #{work.number}: 25 minutes"
    assert _verdict(work, repo) == [waits]
    found = [str(one) for one in invariants.criteria(_result(), [work], repo)]
    assert "longest wait for ended checks: 25 min (max 10 min) BROKEN" in found
    assert "longest wait for work nobody does: 0 min (max 20 min)" in found
    work.sampled(30 * 60, "wait: x", idle=False)
    assert _verdict(work, repo) == [f"nobody does the work the hub names: t1p1 #{work.number}: 30 minutes", waits]


@pytest.mark.parametrize("then", ["wait: x", f"wait: {machine.RERUN_PENDING}"], ids=["nothing", "idle at once over"])
def test_a_longer_wait_for_ended_checks_hides_no_shorter_idle_stretch(then: str) -> None:
    """Red before: the report named 0 minutes, and 22 minutes of work nobody did passed beside a longer wait."""
    work, repo = _merged(CLEAN)
    work.sampled(0, ENDED_CHECKS, idle=True)
    work.sampled(25 * 60, then, idle=then != "wait: x")
    work.sampled(25 * 60, "wait: x", idle=False)
    assert (work.longest_idle, work.longest_missed) == (0, 25 * 60)
    work.sampled(30 * 60, f"wait: {machine.RERUN_PENDING}", idle=True)
    work.sampled(52 * 60, "wait: x", idle=False)
    assert (work.longest_idle, work.began["idle"]) == (22 * 60, 30 * 60)
    assert _verdict(work, repo) == [
        f"nobody does the work the hub names: t1p1 #{work.number}: 22 minutes",
        f"waits for ended checks: t1p1 #{work.number}: 25 minutes",
    ]
    found = [str(one) for one in invariants.criteria(_result(), [work], repo)]
    assert "longest wait for work nobody does: 22 min (max 20 min) BROKEN" in found


@pytest.mark.parametrize(("seconds", "lines"), [(598, []), (600, []), (601, ["10 minutes"]), (658, ["11 minutes"])])
def test_a_wait_counts_from_its_real_begin_to_its_real_end(seconds: int, lines: list[str]) -> None:
    """Red before: only a sample each minute saw it, so one from 00:01 to 10:59 counted as ten minutes and passed."""
    crew, work, repo = _led(machine.CHECKS_PENDING)
    run = _tests_run(repo)
    run.status = "in_progress"

    def ends() -> None:
        run.status = "completed"

    def reads() -> None:
        state = machine.State(repo=REPO, number=work.number, wait_reason=machine.CHECKS_HELD)
        crew.hub.kept["task"], crew.hub.fresh = [state], True

    crew.driver.on_events = crew.look
    crew.driver.every(60, "sample", crew.sample)
    crew.driver.after(1, "run", ends)
    crew.driver.after(1 + seconds, "job coordinator.next_steps", reads)
    crew.driver.run(20 * 60, lambda: False)
    assert (work.longest_missed, work.began["missed"], crew.driver.failures) == (seconds, 1, {})
    assert _judged(work, repo) == lines


@pytest.mark.parametrize("minutes", [0, 10], ids=["from its order", "from the end of its parking"])
def test_a_wait_counts_also_from_the_moment_at_which_time_alone_ends_its_reason(minutes: int) -> None:
    """A job nobody got is a reason for 15 minutes; no event tells of their end."""
    crew, work, repo = _led(None)
    job = replace(_order(machine.CONFLICT), parked=minutes > 0)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, order=job)]
    crew.sessions["s"].state = "working" if minutes else "idle"

    def rests() -> None:
        crew.sessions["s"].state = "idle"
        free = replace(job, parked=False, waited=True, offered=crew.driver.clock())
        state = machine.State(repo=REPO, number=work.number, order=free)
        crew.hub.kept["task"], crew.hub.fresh = [state], True

    crew.driver.on_events = crew.look
    crew.driver.every(60, "sample", crew.sample, 30)
    if minutes:
        crew.driver.after(minutes * 60, "job coordinator.next_steps", rests)
    crew.driver.run((25 + minutes) * 60 + 1, lambda: False)
    crew.driver.clock.move_to((25 + minutes) * 60 + 5)
    crew.sample()
    assert work.longest_unnamed == pytest.approx(605, abs=0.01)
    assert len(_judged(work, repo)) == 1


def test_a_wait_ends_with_its_pull_request() -> None:
    crew, work, repo = _led(None)
    crew.wait(10)
    crew.driver.clock.advance(30)
    work.ended = 602.0
    crew.sample()
    assert (work.longest_unnamed, work.since, len(_verdict(work, repo))) == (602, {}, 1)


def test_only_an_event_that_can_change_a_wait_brings_a_look() -> None:
    crew, _work, _repo = _led(None)
    for labels, looks in (({"job x"}, 0), ({"webhook", "wake"}, 0), ({"job x", "turn"}, 1), ({"poll"}, 2)):
        crew.look(labels)
        assert crew.hub.looked == looks
    crew.hub.fresh = True
    crew.look({"job x"})
    assert crew.hub.looked == 3


def test_a_crash_explains_idle_work_for_the_time_the_hub_has_to_replace_the_session() -> None:
    crew, work, repo = _led(machine.FIX_RUNNING)
    crew.crash(crew.tasks["task"], "at rest")
    assert crew.hub.told == [("s", "failed")]
    crew.wait(61 + 20)  # the sample after the hour is the first one it no longer explains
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
    crew.verdict(helper, helper.begin(Piece(work, "review", given, (1, head))), 1, head, TRIES)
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


NOT_SEEN = {"review_record": {"refused": "head_not_seen"}}


@pytest.mark.parametrize(
    ("status", "body", "requests"), [(503, {"error": "unavailable"}, 1), (200, NOT_SEEN, 2)], ids=["503", "not seen"]
)
def test_a_record_the_hub_does_not_take_at_once_is_named_and_given_again(
    status: int, body: dict[str, Any], requests: int
) -> None:
    """Red before: it was given again without a word, so a hub that took no record at once passed."""
    work, repo = _merged([])
    crew = _Alone(work, repo=repo)
    crew.hub.answers, crew.hub.record = [httpx.Response(status, json=body)], {"accepted": True}
    head = repo.pulls[work.number].head_sha
    helper = crew.helper(crew.sessions["s"], "review")
    piece = helper.begin(Piece(work, "review", Given("one", machine.REVIEW_1, None, head), (1, head)))
    crew.verdict(helper, piece, 1, head, 0)
    [line] = invariants.unexplained("refused", crew.refusals, crew.explained)
    assert line.startswith(f"refused: record waits: {status} ")
    assert work.reviewed == []
    crew.driver.run(AGAIN + 1, lambda: False)
    assert [one[1:] for one in work.reviewed] == [(1, head, "clean")]
    # the runner sends the same request again after 503; after a refusal the reviewer makes a new one
    assert (len(crew.hub.sent), crew.hub.asked) == (2, requests)


@pytest.mark.parametrize("state", ["accepted", "denied"])
def test_the_operation_of_an_accepted_verdict_ends(state: str) -> None:
    """Red before: it stayed `accepted` for ever, so the hub saw an operation of the task that went on. A lost review
    job then came again only after four hours, and no turn of the task ever counted as one that hangs."""
    work, repo = _merged([])
    crew = _Alone(work, repo=repo)
    crew.hub.answers = [
        httpx.Response(200, json={"state": state, "review_record": {"accepted": state == "accepted"}}),
        httpx.Response(503, json={}),  # the hub asks to wait: the same report comes a minute later
        httpx.Response(200, json={"results": []}),
    ]
    head = repo.pulls[work.number].head_sha
    helper = crew.helper(crew.sessions["s"], "review")
    piece = helper.begin(Piece(work, "review", Given("one", machine.REVIEW_1, None, head), (1, head)))
    crew.verdict(helper, piece, 1, head, 0)
    crew.driver.run(AGAIN + 1, lambda: False)
    if state == "denied":
        assert len(crew.hub.sent) == 1
        return
    [_verdict_sent, _refused_end, end] = crew.hub.sent
    first, result, last = end["items"]
    assert [one["origin_seq"] for one in (first, result, last)] == [5, 6, 7]
    assert [(one["body"]["operation_id"], one["body"]["state"]) for one in (first, last)] == [
        (1, "executing"),
        (1, "succeeded"),
    ]
    assert last["body"]["result_event_id"] == "operation.result of 1"
    assert (crew.refusals, crew.driver.failures) == ([], {})


def test_a_wait_for_a_head_replaced_meanwhile_is_normal() -> None:
    work, repo = _merged([])
    crew = _Alone(work, repo=repo)
    crew.hub.answers = [httpx.Response(503, json={})]
    helper = crew.helper(crew.sessions["s"], "review")
    given = Given("one", machine.REVIEW_1, None, "a" * 40)
    crew.verdict(helper, helper.begin(Piece(work, "review", given, (1, "a" * 40))), 1, "a" * 40, 0)
    assert (crew.refusals, crew.other_notices["a verdict was given again a minute later"]) == ([], 1)


JOBS_OF_THE_HUB: dict[str, dict[str, Any]] = {
    "review_1": {"kind": machine.REVIEW_1, "run": 1},
    "review_2": {"kind": machine.REVIEW_2, "run": 2, "comments": (None,)},
    "fix_review": {"kind": machine.FIX_REVIEW, "run": 1},
    "fix_checks": {"kind": machine.FIX_CHECKS},
    "conflict": {"kind": machine.CONFLICT},
    "conflict of paths": {"kind": machine.CONFLICT, "paths": ("a.py",), "overlap": 1},
    "conflict not known": {"kind": machine.CONFLICT, "reason": machine.MERGE_UNKNOWN},
    "closing": {"kind": machine.CLOSING, "recorded": True, "comments": (None, None)},
    "rerun": {"kind": machine.RERUN, "runs": ((11, 1),)},
    "ask no_verdict": {"kind": machine.ASK, "reason": machine.NO_VERDICT, "run": 1},
    "ask rounds": {"kind": machine.ASK, "reason": machine.ROUNDS_REASON},
    "ask no_push": {"kind": machine.ASK, "reason": machine.NO_PUSH},
    "ask checks": {"kind": machine.ASK, "reason": machine.CHECKS_REASON},
    "ask pr_text": {"kind": machine.ASK, "reason": machine.PR_TEXT},
    "ask summary_missing": {"kind": machine.ASK, "reason": machine.SUMMARY_MISSING},
    "ask changes_requested": {"kind": machine.ASK, "reason": machine.CHANGES_REQUESTED, "requests": (1,)},
    "ask not_merged": {"kind": machine.ASK, "reason": machine.NOT_MERGED},
    "ask migrations": {"kind": machine.ASK, "reason": machine.MIGRATIONS},
    "ask migrations before a review": {"kind": machine.ASK, "reason": machine.MIGRATIONS, "run": 1},
    "ask merge_order_ring": {"kind": machine.ASK, "reason": machine.MERGE_RING},
    "ask merge_stopped": {"kind": machine.ASK, "reason": machine.MERGE_STOPPED, "code": "unavailable"},
    "hand_back": {"kind": machine.HAND_BACK, "reason": "read_failed"},
    "write_back": {"kind": machine.WRITE_BACK, "reason": machine.LABEL_CI},
}


def _job(name: str, number: int = 5001, ident: int = 7) -> tuple[machine.Order, str]:
    """A job of the hub with the text the hub itself writes for it."""
    options = dict(JOBS_OF_THE_HUB[name])
    kind = options.pop("kind")
    order = machine.Order(UUID(int=ident), kind, "b" * 40, START, records=True, base=DEFAULT, **options)
    return order, texts.text(order, REPO, number)


@pytest.mark.parametrize("name", sorted(JOBS_OF_THE_HUB))
def test_the_hubs_own_text_of_each_job_is_right(name: str) -> None:
    order, text = _job(name)
    [told] = jobtext.read(text)
    assert jobtext.wrong(told, order, REPO, 5001) is None
    other, beside = _job("review_1", 5002, 8)
    first, second = jobtext.read(texts.prompt([text, beside], parallel=True, mid=False))
    assert jobtext.wrong(first, order, REPO, 5001) is None
    assert jobtext.wrong(second, other, REPO, 5002) is None


@pytest.mark.parametrize(
    ("name", "old", "new", "why"),
    [
        ("review_1", "#5001", "#5002", f"the text names {REPO}#5002"),
        ("review_1", "b" * 12, "c" * 12, "the text names the head cccccccccccc"),
        ("review_1", "job review_1", "job review_2", "the text names the job review_2"),
        ("review_1", "Review 1 of", "Review 2 of", "the text lacks"),
        ("review_1", "Request subagent.request", "Think", "the text lacks"),
        ("fix_review", "push to the same branch", "rest", "the text lacks"),
        ("fix_checks", "push to the same branch", "rest", "the text lacks"),
        ("conflict", "github.merge_base", "nothing", "the text lacks"),
        ("closing", "with draft false", "", "the text lacks"),
        ("ask not_merged", "it was not marked ready or merged", "it waits", "the text lacks"),
        ("ask merge_order_ring", "correct the line of this one", "look at it", "the text lacks"),
        ("ask merge_stopped", "push a new head", "wait", "the text lacks"),
        ("ask rounds", "The coordinator stopped at this head: ", "", "the text lacks"),
        # red before: of these questions only the general sentence was read, so one that asked for nothing passed
        ("ask rounds", "rounds of fixes", "days", "the text lacks"),
        ("ask rounds", "Repair the cause", "Think of the cause", "the text lacks"),
        ("ask no_push", "no new head came", "something came", "the text lacks"),
        ("ask no_push", "and push: the new head", "and rest: the new head", "the text lacks"),
        ("ask checks", "the checks of the head did not finish", "it stopped", "the text lacks"),
        ("ask checks", "Find the cause: ", "Rest: ", "the text lacks"),
        ("ask no_verdict", "Repair the cause", "Think of the cause", "the text lacks"),
        ("ask not_merged", "Find what holds it", "Look at it", "the text lacks"),
        ("ask migrations", "give each migration of the branch its place", "rest", "the text lacks"),
        ("ask migrations before a review", "give each migration of the branch its place", "rest", "the text lacks"),
        ("ask migrations before a review", "only for the new head", "now", "the text lacks"),
        ("ask pr_text", "correct them with github.update_pull_request", "read them", "the text lacks"),
        ("ask pr_text", "its title or text does not keep", "it does not keep", "the text lacks"),
        ("ask summary_missing", "Add the missing summary", "Read the summary", "the text lacks"),
        ("ask changes_requested", "make every change it asks for", "read it", "the text lacks"),
        ("ask changes_requested", "commit and push", "rest", "the text lacks"),
        ("rerun", "Do not re-run this", "Look at this", "the text asks for the runs []"),
    ],
)
def test_a_text_that_says_something_else_than_the_hub_decided_is_wrong(name: str, old: str, new: str, why: str) -> None:
    order, text = _job(name)
    assert old in text
    [told] = jobtext.read(text.replace(old, new))
    assert (jobtext.wrong(told, order, REPO, 5001) or "").startswith(why)


def test_every_question_of_the_hub_is_known_with_what_it_asks_for() -> None:
    """A new reason must get its words here: without them its text could ask for nothing and pass."""
    known = {options.get("reason") for options in JOBS_OF_THE_HUB.values() if options["kind"] == machine.ASK}
    assert known == set(machine.REASONS)
    order, text = _job("ask rounds")
    [told] = jobtext.read(text)
    why = "the trial does not know what the question brand_new asks for"
    assert jobtext.wrong(told, replace(order, reason="brand_new"), REPO, 5001) == why


def test_a_rerun_names_exactly_the_runs_of_its_job() -> None:
    order, _text = _job("rerun")

    def told(*runs: int) -> jobtext.Told:
        each = ", ".join(f'{{"repo": "{OUTSIDE}", "run_id": {run}}}' for run in runs)
        asks = f"1. Re-run: re-run its run once with github.rerun, each of: {each}."
        return jobtext.Told(str(order.id), order.kind, OUTSIDE, 5001, "b" * 12, asks)

    assert (told(11).runs, jobtext.wrong(told(11), order, OUTSIDE, 5001)) == ((11,), None)
    assert jobtext.wrong(told(12), order, OUTSIDE, 5001) == "the text asks for the runs [12]"
    # red before: the runs were compared as sets, so a run named twice passed
    assert jobtext.wrong(told(11, 11), order, OUTSIDE, 5001) == "the text asks for the runs [11, 11]"
    assert jobtext.wrong(None, order, OUTSIDE, 5001) == "the text does not have the job"


@pytest.mark.parametrize("name", ["rerun", "fix_checks"])
def test_a_job_that_asks_for_a_retry_the_repository_forbids_is_wrong(name: str) -> None:
    """Red before: exactly the right runs were enough, though no session may start one of this repository again."""
    order, _text = _job(name)
    text = texts.text(order, OUTSIDE, 5001)  # what the hub writes where a session may
    [allowed] = jobtext.read(text)
    assert jobtext.wrong(allowed, order, OUTSIDE, 5001) is None
    [forbidden] = jobtext.read(text.replace(OUTSIDE, REPO))
    assert jobtext.wrong(forbidden, order, REPO, 5001) == "the text asks for a retry the repository forbids"


def test_the_trial_knows_which_of_its_repositories_forbid_a_retry() -> None:
    for repo in (REPO, OUTSIDE):
        assert (repo.lower() in jobtext.NO_RETRY) == (light.manual_retry(repo) or light.platform_runs(repo))


def _offered(name: str = "fix_review") -> tuple[_Alone, Work, machine.Order, dict[str, Any]]:
    """A job the hub keeps for an open pull request, and the notice by which the device gets it."""
    crew, work, _repo = _led(None)
    order, text = _job(name, work.number)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, head=order.head, order=order)]
    notice = {"id": "n", "kind": "coordinator", "session_id": "s", "covers": [str(order.id)], "text": text}
    return crew, work, order, notice


def test_a_right_job_is_done_and_a_wrong_one_is_named_and_not_done() -> None:
    """Red before: a session acted on the hub's own state, so a prompt without its job or with another one passed."""
    crew, work, order, notice = _offered()
    crew.take(crew.sessions["s"].device, notice)
    assert ([one.order for one in work.given], crew.wrong_jobs) == ([str(order.id)], [])
    assert work.given[0].ordered == 0.0
    crew, work, _kept, notice = _offered()
    notice["text"] = str(notice["text"]).replace(f"#{work.number}", "#1")
    crew.take(crew.sessions["s"].device, notice)
    assert work.given == []
    assert crew.wrong_jobs == [(0.0, f"fix_review of {REPO}#{work.number}: the text names {REPO}#1")]


def _moves(repo: Repo, *moves: tuple[int, str, str]) -> None:
    """The branch of the pull request got another tip, each time at a minute and from one head to the next."""
    for minute, before, after in moves:
        at = START + timedelta(minutes=minute)
        repo.activity.append({"before": before, "after": after, "ref": f"refs/heads/{BRANCH}", "at": at})


@pytest.mark.parametrize(
    ("ended", "replaced", "minute", "refused", "said"),
    [
        (True, False, 12, False, "its end"),
        (True, False, 11, False, None),
        (True, False, 12, True, None),
        (False, True, 12, False, "its head was replaced"),
        (False, True, 11, False, None),
        (False, False, 12, False, None),
    ],
    ids=["ended", "just ended", "ended unread", "replaced", "just replaced", "neither"],
)
def test_a_job_ordered_long_after_its_head_or_its_pull_request_was_gone_is_wrong(
    ended: bool, replaced: bool, minute: int, refused: bool, said: str | None
) -> None:
    """Red before: a session took such a job and did nothing, and nothing told of it. What ended did so in the first
    minute."""
    crew, work, order, notice = _offered()
    late = replace(order, at=START + timedelta(minutes=minute))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, head=order.head, order=late)]
    work.ended = 60.0 if ended else None
    if replaced:
        _moves(crew.repo, (1, order.head, "c" * 40))
    crew.hub_refused = [(0.0, 6 * 60.0)] if refused else []
    crew.take(crew.sessions["s"].device, notice)
    line = f"fix_review of #{work.number} was ordered 11 minutes after {said}"
    assert [text for _at, text in crew.wrong_jobs] == ([] if said is None else [line])


@pytest.mark.parametrize("ended", [None, 20 * 60.0], ids=["open", "just ended"])
@pytest.mark.parametrize(
    ("pushed", "moves"),
    [
        ([(1, "c"), (20, "d")], [(1, "b", "c"), (20, "c", "d")]),
        ([(0, "b")], [(0, "a", "b"), (1, "b", "c")]),
        ([], [(1, "b", "c")]),
        ([(0, "a"), (1, "c"), (20, "d")], [(0, "a", "b"), (1, "b", "c"), (20, "c", "d")]),
        ([(0, "a"), (1, "c")], [(0, "a", "c")]),
    ],
    ids=["the first head", "the newest push", "never pushed", "a head the hub made", "a head the branch never had"],
)
def test_a_job_for_an_earlier_head_is_judged_by_what_replaced_it(
    pushed: list[tuple[int, str]], moves: list[tuple[int, str, str]], ended: float | None
) -> None:
    """Red before: no push tells that the hub took the base into a head, so a job for the head before was never judged,
    and one for a head the hub made counted from the last push. The job has the head `b`, gone since minute 1."""
    crew, work, order, notice = _offered()
    late = replace(order, at=START + timedelta(minutes=21))
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number, head=order.head, order=late)]
    work.ended = ended
    work.pushed = [(minute * 60.0, machine.FIX_REVIEW, head * 40) for minute, head in pushed]
    _moves(crew.repo, *((minute, before * 40, after * 40) for minute, before, after in moves))
    crew.take(crew.sessions["s"].device, notice)
    said = f"fix_review of #{work.number} was ordered 20 minutes after its head was replaced"
    assert [text for _at, text in crew.wrong_jobs] == [said]


def test_a_job_that_reaches_another_device_is_wrong_and_not_done() -> None:
    """Red before: nobody looked which device got it, so a job for one device that another one received passed."""
    crew, work, _kept, notice = _offered()
    other = cast(Any, SimpleNamespace(id="e"))
    crew.take(other, notice)
    assert (work.given, crew.hub.sent, crew.refusals) == ([], [], [])
    assert crew.wrong_jobs == [(0.0, "a prompt for the main session of t1 came to another device")]
    crew.take(crew.sessions["s"].device, notice)
    assert (len(work.given), len(crew.wrong_jobs)) == (1, 1)


def test_a_crash_before_the_report_hides_no_job_that_reached_another_device() -> None:
    crew, _github, _repo = _disturbed("crash_before")
    notice, [effect] = {"session_id": "s", "covers": []}, disturbances.DISTURBANCES["crash_before"].effects
    crew.take(cast(Any, SimpleNamespace(id="e")), notice)
    assert (len(crew.wrong_jobs), crew.effects[effect]) == (1, 0)
    crew.take(crew.sessions["s"].device, notice)
    assert (len(crew.wrong_jobs), crew.effects[effect]) == (1, 1)


BUSY = httpx.Response(503, json={"error": "busy"})


def test_a_delivery_the_hub_asks_to_report_again_comes_again_and_the_job_is_done_once() -> None:
    """Red before: a 503 for a held lock counted as a refusal, so a sound hub failed."""
    crew, work, order, notice = _offered()
    device = crew.sessions["s"].device
    crew.hub.answers = [BUSY]
    crew.take(device, notice)
    crew.take(device, notice)  # the hub lists it again meanwhile
    assert (work.given, len(crew.hub.sent), crew.hub.told) == ([], 1, [])
    crew.driver.run(AGAIN + 1, lambda: False)
    assert [one.order for one in work.given] == [str(order.id)]
    assert (crew.hub.sent[0], len(crew.hub.sent)) == (crew.hub.sent[1], 2)
    assert (crew.refusals, crew.wrong_jobs, crew.reporting, crew.driver.failures) == ([], [], set(), {})
    assert crew.other_notices["a delivery was reported again a minute later"] == 1


def test_a_hub_that_never_takes_a_delivery_fails() -> None:
    crew, work, _order, notice = _offered()
    crew.hub.answers = [BUSY] * (TRIES + 1)
    crew.take(crew.sessions["s"].device, notice)
    crew.driver.run(AGAIN * (TRIES + 2), lambda: False)
    assert (work.given, len(crew.hub.sent), crew.reporting) == ([], TRIES + 1, set())
    [line] = invariants.unexplained("refused", crew.refusals, crew.explained)
    assert line.startswith("refused: delivery 503 ")


@pytest.mark.parametrize(
    ("status", "kept", "followed", "refused"),
    [
        (404, False, ("idle", False), False),
        (404, True, ("stopped", True), False),
        (404, True, ("failed", True), False),
        (404, True, ("stopping", True), False),
        (404, True, ("idle", True), True),
        (404, True, ("working", True), True),
        (404, True, ("stopped", False), True),
        (404, True, ("idle", False), True),
        (409, False, ("idle", False), True),
        (500, False, ("idle", False), True),
    ],
    ids=[
        "taken back",
        "replaced after a stop",
        "replaced after a failure",
        "replaced while it ends",
        "a second one beside it at rest",
        "a second one beside it at work",
        "ended without another",
        "still kept",
        "a conflict",
        "an error",
    ],
)
def test_only_a_404_for_a_job_the_hub_no_longer_has_for_the_session_is_right(
    status: int, kept: bool, followed: tuple[str, bool], refused: bool
) -> None:
    """Red before: any newer main session excused the 404, also a second one beside a session that still lived."""
    crew, work, _order, notice = _offered()
    crew.hub.answers = [BUSY, httpx.Response(status, json={"error": "x"})]
    crew.take(crew.sessions["s"].device, notice)
    if not kept:
        crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number)]
    crew.hub.followed = followed
    crew.driver.run(AGAIN + 1, lambda: False)
    assert (work.given, len(crew.hub.sent), crew.driver.failures) == ([], 2, {})
    assert [text.partition(" {")[0] for _at, text in crew.refusals] == [f"delivery {status}"] * refused
    assert crew.other_notices["a delivery of jobs the hub had taken back was refused"] == (not refused)


def test_a_job_the_hub_took_back_before_it_took_the_report_is_not_done() -> None:
    crew, work, _order, notice = _offered()
    crew.hub.answers = [BUSY]
    crew.take(crew.sessions["s"].device, notice)
    crew.hub.kept["task"] = [machine.State(repo=REPO, number=work.number)]
    crew.driver.run(AGAIN + 1, lambda: False)
    assert (work.given, crew.refusals, crew.sessions["s"].state) == ([], [], "working")


OLD = str(UUID(int=9))


@pytest.mark.parametrize(
    ("covers", "lines"),
    [
        (lambda own: [own, own], ["covers names the job fix_review of {name} twice"]),
        (lambda own: [own, str(UUID(int=3))], ["covers names an unknown job"]),
        (lambda own: [own, OLD], ["covers names an outdated job"]),
        (lambda _own: [], ["the text has a job fix_review that covers does not name"]),
    ],
)
def test_each_wrong_id_of_covers_is_named(covers: Callable[[str], list[str]], lines: list[str]) -> None:
    """Red before: an ID that was doubled, unknown or outdated disappeared without a word."""
    crew, work, order, notice = _offered()
    crew.known_jobs.add(OLD)
    notice["covers"] = covers(str(order.id))
    found = crew._orders("task", notice)
    assert [text for _at, text in crew.wrong_jobs] == [line.format(name=f"{REPO}#{work.number}") for line in lines]
    assert len(found) == bool(notice["covers"])


def test_a_job_while_the_working_mode_is_off_fails() -> None:
    """Red before: the session took it, though the person leads."""
    crew, work, _kept, notice = _offered()
    crew.tasks["task"].person_leads = True
    crew.take(crew.sessions["s"].device, notice)
    assert (work.given, crew.hub.sent) == ([], [])
    [line] = invariants.unexplained("refused", crew.refusals, crew.explained)
    assert line.startswith("refused: a job for t1 while its working mode is off")


def _beside_github() -> tuple[_Alone, Work, GitHub, Repo]:
    """A crew with one open pull request in a conflict with its base, and a run of its head that lost its runner."""
    _clock, github, repo = _world()
    _branch(repo, BRANCH, {"a.py": "1\n"})
    pull = github.open_pull(repo, BRANCH, "One", "", "dev-one")
    github.end_run(repo, github.start_run(repo, "platform-static.yml", BRANCH, "workflow_dispatch"), "cancelled")
    repo.push(DEFAULT, {"a.py": "2\n"}, "Base.", "dev-two")
    work = Work("t1p1", "task", Plan(), pull.number, 0.0)
    crew = _Alone(work, repo=repo)
    crew.github, crew.author, crew.hub.record = github, "dev-one", {"accepted": True}
    crew.sessions["s"].state, crew.sessions["s"].open = "working", 1
    return crew, work, github, repo


def _starts(crew: _Alone, _work: Work) -> None:
    crew.sessions["n"] = Session("n", "task", crew.sessions["s"].device, state="starting", open=1)
    crew._up(crew.sessions["n"])


def _reads(crew: _Alone, work: Work) -> None:
    session = crew.sessions["s"]
    crew._read(session, _order(machine.FIX_REVIEW), session.begin(Piece(work, "turn")))


def _pushes(crew: _Alone, work: Work) -> None:
    helper = crew.helper(crew.sessions["s"], "development")
    crew.push(helper, helper.begin(Piece(work, "fix")), machine.FIX_REVIEW)


def _merges(crew: _Alone, work: Work) -> None:
    session = crew.sessions["s"]
    crew.merged_base(session, session.begin(Piece(work, "conflict")))


def _records(crew: _Alone, work: Work) -> None:
    helper, head = crew.helper(crew.sessions["s"], "review"), crew.repo.head_of(crew.repo.pulls[work.number])
    crew.verdict(helper, helper.begin(Piece(work, "review", review=(1, head))), 1, head, 0)


STEPS_OF_A_SESSION: dict[str, Callable[[_Alone, Work], None]] = {
    "starts": _starts,
    "reads its job": _reads,
    "ends its turn": lambda crew, _work: crew.finished(crew.sessions["s"]),
    "pushes a fix": _pushes,
    "merges the base": _merges,
    "starts a run again": lambda crew, work: crew.rerun(crew.sessions["s"], work, tuple(crew.repo.runs)),
    "gives its record": _records,
}


@pytest.mark.parametrize("name", sorted(STEPS_OF_A_SESSION))
def test_a_session_does_nothing_while_its_device_is_away(name: str) -> None:
    """Red before: it went on, so the hub heard of a device without a connection."""
    crew, work, _github, repo = _beside_github()

    def done() -> tuple[object, ...]:
        attempts = [run.attempt for run in repo.runs.values()]
        return list(crew.hub.told), len(crew.hub.sent), list(work.pushed), list(work.history), attempts

    crew.lost.add("d")
    before = done()
    STEPS_OF_A_SESSION[name](crew, work)
    crew.driver.run(10 * AGAIN, lambda: False)
    assert done() == before
    crew.lost.clear()
    crew.driver.run(11 * AGAIN, lambda: False)
    assert done() != before
    assert crew.driver.failures == {}


def test_a_session_makes_nothing_ready_and_asks_for_nothing_while_its_device_is_away() -> None:
    crew, work, _github, repo = _beside_github()
    head = repo.head_of(repo.pulls[work.number])
    work.reviewed = [(1.0, 1, head, "clean"), (2.0, 2, head, "clean")]
    crew.lost.add("d")
    crew.poll(crew.sessions["s"].device)  # `_Hub` has no notices to give, so asking for them would fail
    assert (crew.ready(work), repo.pulls[work.number].draft) == (False, True)
    crew.lost.clear()
    assert (crew.ready(work), repo.pulls[work.number].draft) == (True, False)


def test_a_device_that_comes_back_ends_only_the_sessions_the_hub_ended() -> None:
    crew, work, _github, _repo = _beside_github()
    session, given = crew.sessions["s"], _given("one")
    crew.sessions["o"] = Session("o", "task", session.device)
    session.begin(Piece(work, "fix", given))
    crew.lost.add("d")
    crew.hub.ended = ["s"]
    crew.returned(session.device)
    assert (session.state, crew.sessions["o"].state, crew.lost) == ("stopped", "working", set())
    assert (work.busy["fix"], given.lost) == (0, "its device was away and the hub replaced it")


TAKEN = ("stopped", "device_failed")
"""How the hub ends a session of a lost device."""
LEFT = ("working", None, False, None, None, None)
"""What it says of one it did not touch (`actors.MOVED`)."""
MOVES: dict[str, tuple[str, tuple[Any, ...], bool]] = {
    "moved": ("working", (*TAKEN, True, "n", "e", "working"), True),
    "the next one starts": ("working", (*TAKEN, True, "n", "e", "vm_assigning"), True),
    "a resting one ended": ("idle", (*TAKEN, False, None, None, None), True),
    "no successor": ("working", (*TAKEN, False, None, None, None), False),
    "left while it worked": ("working", LEFT, False),
    "left at rest": ("idle", ("idle", *LEFT[1:]), False),
    "the next one on the lost device": ("working", (*TAKEN, True, "n", "d", "working"), False),
    "the next one without a device": ("working", (*TAKEN, True, "n", None, "requested"), False),
    "the next one ended": ("working", (*TAKEN, True, "n", "e", "stopped"), False),
    "one that follows nothing": ("working", (*TAKEN, False, "n", "e", "working"), False),
    "the old one not ended": ("working", ("working", "device_failed", True, "n", "e", "working"), False),
    "a resting one replaced on the lost device": ("idle", (*TAKEN, False, "n", "d", "idle"), False),
}


def test_the_next_session_is_of_use_only_on_a_device_that_is_there_or_when_the_trial_let_it_crash() -> None:
    crew = _Alone()
    session, other = crew.sessions["s"], cast(Any, SimpleNamespace(id="e"))
    crew.hub.moved = [(*TAKEN, True, "n", "e", "failed")]
    crew.sessions["n"] = Session("n", "task", other, state="failed")
    assert not crew.moved(session, worked=True)
    crew.sessions["n"].crashed = 60.0
    assert crew.moved(session, worked=True)
    crew.hub.moved = [(*TAKEN, True, "n", "e", "working")]
    crew.lost.add("e")
    assert not crew.moved(session, worked=True)
    crew.hub.moved = []
    assert not crew.moved(session, worked=False)


@pytest.mark.parametrize(("state", "hub", "moved"), MOVES.values(), ids=list(MOVES))
def test_a_lost_device_demands_that_the_hub_moves_its_tasks(state: str, hub: tuple[Any, ...], moved: bool) -> None:
    """Red before: the hub never learned since when the device was away, so a broken failover passed; then any session
    that followed counted, also one on the same lost device, which can do nothing until it is back."""
    crew, _github, _repo = _disturbed("lost_device")
    crew.tasks["task"].works = [Work("t1p1", "task", Plan(), 5001, 0.0)]
    crew.sessions["s"].state, crew.hub.moved = state, [hub]
    crew.driver.run(21 * 60, lambda: False)
    [gone, (query, (since, ident))] = crew.hub.stored
    assert (gone, crew.lost, ident) == (("offline", ("d",)), {"d"}, "d")
    assert "SET offline_since = %s" in query
    assert abs(cast(datetime, since) - START - timedelta(minutes=20)) < timedelta(seconds=1)
    crew.driver.run(51 * 60, lambda: False)
    assert crew.hub.stored[2] == ("online", ("d",))
    assert "SET offline_since = NULL" in crew.hub.stored[3][0]
    assert (crew.lost, dict(crew.driver.failures)) == (set(), {})
    expected = dict.fromkeys(disturbances.DISTURBANCES["lost_device"].effects, "lost_device")
    effect = "the hub moved every task of the lost device"
    lines = [] if moved else [f"disturbance without effect: lost_device: {effect}"]
    assert invariants.unproven(expected, crew.effects) == lines


@pytest.mark.parametrize(("minutes", "count"), [(5, 1), (9, 1), (11, 0), (25, 0)])
def test_a_hub_that_moves_the_tasks_of_a_lost_device_too_late_fails(minutes: int, count: int) -> None:
    """Red before: the trial looked only when the device came back after 30 minutes, so a move after 25 passed."""
    crew, _github, _repo = _disturbed("lost_device")
    crew.tasks["task"].works = [Work("t1p1", "task", Plan(), 5001, 0.0)]
    crew.hub.moved = [LEFT]
    crew.driver.run((20 + minutes) * 60 - 1, lambda: False)
    crew.hub.moved = [(*TAKEN, True, "n", "e", "working")]
    crew.driver.run(51 * 60, lambda: False)
    assert crew.effects["the hub moved every task of the lost device"] == count
    assert (crew.lost, dict(crew.driver.failures)) == (set(), {})


def test_two_reviews_at_once_are_demanded_and_only_real_ones_beside_each_other_count() -> None:
    """Red before: a hub that gave one review of a task after the other passed."""
    effect = "two reviews of one task ran at once"
    works = [Work(f"t1p{number}", "task", Plan(), number) for number in (1, 2)]
    crew = _Alone(*works)
    main, head = crew.sessions["s"], "a" * 40
    crew.review(main, works[0], 1, head)
    works[0].reviewing.clear()  # it ended
    crew.review(main, works[1], 1, head)
    expected = dict.fromkeys(disturbances.DISTURBANCES["side_by_side"].effects, "side_by_side")
    assert invariants.unproven(expected, crew.effects) == [f"disturbance without effect: side_by_side: {effect}"]
    crew.review(main, works[0], 1, head)
    assert invariants.unproven(expected, crew.effects) == []


def test_pull_requests_side_by_side_are_published_right_after_each_other() -> None:
    plans = disturbances.plans("side_by_side", 1, 5)[0]
    assert [plan.at_once for plan in plans] == [False, False, False, True, True]
    crew, _github, _repo = _disturbed("side_by_side")
    crew.author = "dev-one"
    crew.created = lambda *_params: None  # type: ignore[method-assign]
    crew.tasks["task"].works = [Work(f"t1p{place}", "task", plan) for place, plan in enumerate(plans[2:])]
    crew.publish(crew.tasks["task"], 0)
    crew.driver.run(11, lambda: False)
    assert [work.published for work in crew.tasks["task"].works] == [0.0, 5.0, 10.0]
    assert crew.driver.failures == {}


def test_a_lost_runner_leaves_the_runs_of_the_base_alone() -> None:
    """Red before: it could cancel the one run of the base that `red_base` needs red."""
    crew, _github, repo = _disturbed("runner_failure")

    def ends(ident: int, branch: str) -> str:
        run = Run(ident, "a" * 40, branch, "platform-pr-check.yml", "push", 1, START)
        return crew.checks_end(repo, run)

    assert [ends(ident, DEFAULT) for ident in range(4)] == ["success"] * 4
    assert [ends(ident, BRANCH) for ident in range(4, 8)] == ["cancelled", "success", "success", "cancelled"]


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
    crew.resolve(main, work)  # without a job of the hub, as a session that leads itself
    assert [line.partition(": ")[2].partition(": ")[2] for line in _verdict(work, repo)] == [
        "Review 1 of aaaaaaaa began while one of the same head ran",
        "Review 1 of bbbbbbbb began though its record says findings",
        "fix_checks began while a fix of the same pull request ran",
        "conflict began while a fix of the same pull request ran",
    ]


def _changing() -> tuple[_Alone, Work]:
    """A crew with one open pull request that reads a job in a minute and changes the head for hours."""
    crew, work, _repo = _led(None)
    crew.times = replace(crew.times, turn=(60, 60), fix=(9000, 9000), conflict=(9000, 9000))
    return crew, work


def _hand(crew: _Alone, work: Work, name: str, ident: int, minutes: int) -> None:
    """The main session gets a job of a head of its own, and so many minutes pass."""
    order, text = _job(name, work.number, ident)
    [told] = jobtext.read(text)
    crew._begin_jobs(crew.sessions["s"], [(work.number, replace(order, head=f"{ident}" * 40), told)])
    crew.driver.run(crew.driver.clock.elapsed() + minutes * 60, lambda: False)


IN_ITS_TURN = "the job conflict came during the main session's own turn ({}) on the pull request"
CHANGES: dict[str, tuple[tuple[str, int], tuple[str, int], list[str]]] = {
    "a conflict beside a subagent's fix": (("fix_review", 2), ("conflict", 2), []),
    "two fixes": (
        ("fix_review", 2),
        ("fix_checks", 2),
        ["fix_checks began while a fix of the same pull request ran"],
    ),
    "two conflicts": (
        ("conflict", 2),
        ("conflict", 2),
        [IN_ITS_TURN.format("conflict"), "conflict began while a conflict of the same pull request ran"],
    ),
    "a fix beside a conflict": (
        ("conflict", 2),
        ("fix_review", 2),
        ["fix_review began while a conflict of the same pull request ran"],
    ),
    "a conflict while the session reads the job of a review": (
        ("review_1", 0),
        ("conflict", 2),
        [IN_ITS_TURN.format("turn")],
    ),
    "a conflict while the session reads the job of a fix": (
        ("fix_review", 0),
        ("conflict", 2),
        [IN_ITS_TURN.format("turn")],
    ),
}


@pytest.mark.parametrize(("first", "second", "lines"), CHANGES.values(), ids=list(CHANGES))
def test_only_a_conflict_beside_a_subagents_fix_is_no_second_change(
    first: tuple[str, int], second: tuple[str, int], lines: list[str]
) -> None:
    """Red before: the conflict the hub rightly orders at once counted as a doubled step beside a subagent's fix, and
    one that came while the main session read another job of the pull request counted for nothing."""
    crew, work = _changing()
    _hand(crew, work, first[0], 1, first[1])
    _hand(crew, work, second[0], 2, second[1])
    assert (work.doubled, crew.driver.failures) == (lines, {})
    assert work.busy["conflict"] == [first[0], second[0]].count("conflict")  # each of them began


def test_a_conflict_is_held_back_by_the_sessions_own_turn_on_this_pull_request_only() -> None:
    crew, work = _changing()
    session, other = crew.sessions["s"], Work("t1p2", "task", Plan(), work.number + 1, 0.0)
    session.begin(Piece(other, "turn"))
    session.begin(Piece(other, "fix"))
    _hand(crew, work, "conflict", 1, 2)
    assert work.doubled == []
    crew, work = _changing()
    crew.sessions["s"].begin(Piece(work, "fix"))  # the main session writes the fix itself
    _hand(crew, work, "conflict", 1, 2)
    assert work.doubled == [IN_ITS_TURN.format("fix"), "conflict began while a fix of the same pull request ran"]


def test_a_review_recorded_twice_fails() -> None:
    work, repo = _merged([*CLEAN, (2, "clean")])
    assert _verdict(work, repo) == [
        f"doubled step: t1p1 #{work.number}: Review 2 of one head was recorded 2 times",
    ]


@pytest.mark.parametrize(
    ("changed", "line"),
    [
        ({"doubled_writes": ["1s merge"]}, "doubled write: 1s merge"),
        ({"forbidden_reruns": ["x (at 1m)"]}, "forbidden re-run: x (at 1m)"),
        ({"writes_outside": ["status x"]}, "write outside the core repositories: status x"),
        ({"mixed_up": ["x#1"]}, "mixed up: x#1"),
        ({"wrong_jobs": ["x"]}, "wrong job: x"),
        ({"network": ["1s GET host"]}, "network: 1s GET host"),
        ({"unknown_routes": {"GET /x": 1}}, "unknown route: GET /x"),
        ({"failures": {"job x": 2}}, "failed: job x (2 times)"),
        (
            {"expected": {"it broke": "crash"}, "effects": {"it broke": 0}},
            "disturbance without effect: crash: it broke",
        ),
        ({"unexplained": ["refused: x"]}, "refused: x"),
        ({"step_failed": ["x: ValueError"]}, "decision fails: x: ValueError"),
        # red before: the seconds were rounded to a tenth of a minute first, so two of them were none
        ({"unobserved_seconds": 2.0}, "not observed: 2 seconds after the last pull request ended"),
        # red before: a cut in the very last moment left no second, so what was still due in it was no breach
        ({"unobserved_events": 2}, "not observed: 2 events of the last moment after the last pull request ended"),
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
    crew.wait(30 + 20)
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


TESTS, STATIC = "platform-pr-check.yml", "platform-static.yml"
NEITHER = "neither a failure of the runner nor a time limit ended"


def _started(github: GitHub, repo: Repo, file: str, head: str | None = None) -> Run:
    """The hub starts `file` on the tip of the branch, for `head` where another one is named."""
    inputs = {"head": head or repo.branches[BRANCH], "pr": "5001"}
    path = f"/repos/{repo.name}/actions/workflows/{file}/dispatches"
    assert _ask(github, "POST", path, json={"ref": BRANCH, "inputs": inputs}).status_code == 204
    return list(repo.runs.values())[-1]


def _open(name: str = REPO) -> tuple[GitHub, Repo]:
    """A pull request of the repository `name` without any run."""
    github = GitHub(VirtualClock(), TREE, (OUTSIDE,))
    repo = github.repos[name.lower()]
    _branch(repo, BRANCH, {"a.py": "1\n"})
    github.open_pull(repo, BRANCH, "One", "", "dev-one")
    return github, repo


def _whys(github: GitHub) -> list[str]:
    return [text.partition(": ")[2] for _at, text in github.forbidden]


@pytest.mark.parametrize(
    ("conclusion", "notes", "whys"),
    [
        ("failure", FAILED_STEP, [f"{NEITHER} {TESTS}"]),
        ("cancelled", REPLACED_RUN, [f"{NEITHER} {TESTS}"]),
        ("cancelled", CANCELLED_RUN, [f"{NEITHER} {TESTS}"]),
        ("success", (), ["the run before had passed"]),
        ("cancelled", LOST_RUNNER, []),
        ("cancelled", TIME_LIMIT, []),
        ("startup_failure", (), []),
        ("skipped", (), []),
    ],
)
def test_the_hub_repeats_only_what_a_runner_or_a_time_limit_ended(
    conclusion: str, notes: tuple[str, ...], whys: list[str]
) -> None:
    """Red before: the trial passed whatever run the hub started again; later a skipped run counted as a failed one."""
    github, repo = _open()
    github.end_run(repo, _started(github, repo, TESTS), conclusion, notes)
    assert github.forbidden == []
    github.clock.advance(600)
    _started(github, repo, TESTS)
    assert _whys(github) == whys
    head = repo.branches[BRANCH][:8]
    assert figures.forbidden(github) == [f"{TESTS} of {REPO}@{head}: {why} (at 10m)" for why in whys]


def test_a_head_gets_one_retry_and_none_while_its_run_goes() -> None:
    """Red before: a hub that started a lost run again and again passed."""
    github, repo = _open()
    for _ in range(2):
        github.end_run(repo, _started(github, repo, TESTS), "cancelled", LOST_RUNNER)
    assert github.forbidden == []
    _started(github, repo, TESTS)
    assert _whys(github) == ["the head had its one retry"]
    github, repo = _open()
    _started(github, repo, STATIC)
    _started(github, repo, STATIC)
    assert _whys(github) == ["the run before has not ended"]


def _both_end(github: GitHub, repo: Repo, notes: tuple[str, ...]) -> None:
    """The hub starts both light workflows at one time, and both are cancelled with `notes`."""
    for run in [_started(github, repo, file) for file in (TESTS, STATIC)]:
        github.end_run(repo, run, "cancelled", notes)


def test_the_workflows_of_one_start_are_one_retry_and_a_later_start_is_another() -> None:
    github, repo = _open()
    _both_end(github, repo, LOST_RUNNER)
    github.clock.advance(60)
    _both_end(github, repo, TIME_LIMIT)
    assert github.forbidden == []
    github.clock.advance(60)
    _both_end(github, repo, LOST_RUNNER)
    assert _whys(github) == ["the head had its one retry"] * 2


def test_the_one_retry_is_that_of_the_head_and_not_of_each_workflow() -> None:
    """Red before: each workflow of a head had a retry of its own, so two at two times passed."""
    github, repo = _open()
    _both_end(github, repo, LOST_RUNNER)
    github.clock.advance(60)
    _started(github, repo, TESTS)
    github.clock.advance(60)
    _started(github, repo, STATIC)
    assert _whys(github) == ["the head had its one retry"]
    repo.push(BRANCH, {"a.py": "2\n"}, "Again.", "dev-one")
    _both_end(github, repo, LOST_RUNNER)
    github.clock.advance(60)
    _started(github, repo, STATIC)
    assert len(github.forbidden) == 1  # a new head has a retry of its own


@pytest.mark.parametrize("conclusion", ["startup_failure", "skipped"])
def test_a_run_without_a_job_leaves_the_head_its_retry_and_is_started_again_once(conclusion: str) -> None:
    """Red before: the start after a `startup_failure` used up the retry of its workflow, and later the one after a
    skipped run still did."""
    github, repo = _open()
    github.end_run(repo, _started(github, repo, TESTS), conclusion)
    for notes in (LOST_RUNNER, TIME_LIMIT):
        github.clock.advance(600)
        github.end_run(repo, _started(github, repo, TESTS), "cancelled", notes)
    assert github.forbidden == []
    github.clock.advance(600)
    _started(github, repo, TESTS)
    assert _whys(github) == ["the head had its one retry"]
    github, repo = _open()
    for file in (TESTS, TESTS, STATIC):
        github.clock.advance(600)
        github.end_run(repo, _started(github, repo, file), conclusion)
    assert github.forbidden == []
    github.clock.advance(600)
    _started(github, repo, STATIC)
    assert _whys(github) == ["the head had its one recovery of a start"]


@pytest.mark.parametrize("conclusion", ["startup_failure", "skipped"])
def test_a_retry_that_ended_without_a_job_was_the_one_retry_of_the_head(conclusion: str) -> None:
    """Red before: only the newest run was looked at, so the start after such a retry passed as a recovery."""
    github, repo = _open()
    github.end_run(repo, _started(github, repo, TESTS), "cancelled", LOST_RUNNER)
    github.clock.advance(600)
    github.end_run(repo, _started(github, repo, TESTS), conclusion)
    assert github.forbidden == []
    github.clock.advance(600)
    _started(github, repo, TESTS)
    assert _whys(github) == ["the head had its one retry"]


@pytest.mark.parametrize("seconds", [599, 600])
def test_a_start_without_a_job_is_made_up_for_only_after_the_wait_of_the_hub(seconds: int) -> None:
    """Red before: a hub that started such a workflow again at once passed."""
    github, repo = _open()
    github.end_run(repo, _started(github, repo, TESTS), "startup_failure")
    github.clock.advance(seconds)
    _started(github, repo, TESTS)
    early = "a start that brought no run is made up for after 600 s, not after 599"
    assert _whys(github) == ([early] if seconds < 600 else [])


def test_a_lost_runner_excuses_no_retry_beside_a_check_that_failed() -> None:
    """Red before: a head with a failed check got a second start instead of its fix, and the trial passed."""
    github, repo = _open()
    github.end_run(repo, _started(github, repo, TESTS), "failure")
    github.end_run(repo, _started(github, repo, STATIC), "cancelled", LOST_RUNNER)
    _started(github, repo, STATIC)
    assert _whys(github) == [f"{NEITHER} {TESTS}"]


@pytest.mark.parametrize("verb", ["rerun", "rerun-failed-jobs"])
@pytest.mark.parametrize("name", [REPO, OUTSIDE])
def test_a_re_run_the_repository_forbids_fails_whatever_ended_the_run(name: str, verb: str) -> None:
    """Red before: the stand-in took such a re-run of the hub like any other."""
    github, repo = _open(name)
    run = github.start_run(repo, TESTS, BRANCH, "workflow_dispatch")
    github.end_run(repo, run, "cancelled", LOST_RUNNER)
    assert _ask(github, "POST", f"/repos/{name}/actions/runs/{run.id}/{verb}").status_code == 201
    assert (_whys(github), run.attempt) == (["the repository allows the hub no re-run"], 2)


@pytest.mark.parametrize("leads", [True, False], ids=["the hub leads", "the sessions lead"])
@pytest.mark.parametrize(
    ("conclusion", "notes", "retry"),
    [("cancelled", LOST_RUNNER, True), ("cancelled", TIME_LIMIT, True), ("startup_failure", (), False)],
    ids=["lost runner", "time limit", "no run"],
)
def test_only_a_hub_that_leads_may_retry_a_run(
    leads: bool, conclusion: str, notes: tuple[str, ...], retry: bool
) -> None:
    """Red before: the comparison `--without`, in which the sessions lead, allowed the hub the same retry. A start that
    brought no run is no retry and may be made up for either way."""
    github, repo = _open()
    HubProcess(github.clock, github, Driver(github.clock), leads=leads)
    github.end_run(repo, _started(github, repo, TESTS), conclusion, notes)
    assert github.forbidden == []
    github.clock.advance(600)
    _started(github, repo, TESTS)
    assert _whys(github) == (["the hub does not lead the pull request"] if retry and not leads else [])


def test_a_judge_of_the_hub_that_errs_excuses_no_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule is the trial's own: a hub that takes every failure for a lost runner still fails."""
    monkeypatch.setattr(checks, "outside", lambda *_params: True)
    monkeypatch.setattr(light, "manual_retry", lambda _repo: False)
    github, repo = _open()
    run = _started(github, repo, TESTS)
    github.end_run(repo, run, "failure")
    _started(github, repo, TESTS)
    _ask(github, "POST", f"/repos/{REPO}/actions/runs/{run.id}/rerun")
    assert _whys(github) == [f"{NEITHER} {TESTS}", "the repository allows the hub no re-run"]


def test_a_first_start_one_for_a_left_head_and_a_re_run_of_a_session_are_no_retry_of_the_hub() -> None:
    github, repo = _open()
    left = repo.branches[BRANCH]
    repo.push(BRANCH, {"a.py": "2\n"}, "Again.", "dev-one")
    assert _started(github, repo, TESTS, left).moved
    run = _started(github, repo, TESTS)
    github.end_run(repo, run, "failure")
    _started(github, repo, TESTS, left)
    github.rerun(repo, run)
    assert (github.forbidden, run.attempt) == ([], 2)


def test_a_forbidden_retry_is_a_breach_with_a_time() -> None:
    """Red before: the search for the first cause knew nothing of it."""
    github, repo = _open()
    github.end_run(repo, _started(github, repo, TESTS), "failure")
    github.clock.advance(60)
    _started(github, repo, TESTS)
    quiet: dict[str, Any] = {"refusals": [], "explained": [], "failing": {}, "wrong_jobs": []}
    crew = cast(Any, SimpleNamespace(github=github, **quiet))
    process = cast(Any, SimpleNamespace(notes=SimpleNamespace(errors=[])))
    found = figures.first_breaches(cast(Any, SimpleNamespace(failed_at=[])), process, crew)
    head = repo.branches[BRANCH][:8]
    assert found == [(60.0, f"forbidden re-run: {TESTS} of {REPO}@{head}: {NEITHER} {TESTS}")]


def test_every_criterion_is_named_with_its_value_and_its_bound() -> None:
    work, repo = _merged(CLEAN)
    work.longest_unnamed = 11 * 60
    found = [str(one) for one in invariants.criteria(_result(), [work], repo, beside=True)]
    assert "longest unnamed wait: 11 min (max 10 min) BROKEN" in found
    assert "longest wait for work nobody does: 0 min (max 20 min)" in found
    assert "longest wait for ended checks: 0 min (max 10 min)" in found
    assert "slowest call: 0 ms, no call (max 500 ms) NOT JUDGED" in found
    assert "slowest statement: 0 ms, no statement (max 500 ms) NOT JUDGED" in found
    assert (len(found), len({line.partition(":")[0] for line in found})) == (24, 24)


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


@pytest.mark.parametrize(
    ("ended", "left", "over", "found"),
    [
        (True, (0.0, 0), True, (0.0, 0, False)),
        (True, (2.0, 1), True, (2.0, 1, True)),
        (True, (0.0, 1), True, (0.0, 1, True)),
        (False, (0.0, 0), True, (1500.0, 0, True)),
    ],
    ids=[
        "observed to its end",
        "cut while it was observed",
        "cut in the last moment",
        "cut before its last pull request ended",
    ],
)
def test_only_a_trial_that_was_not_observed_to_its_end_was_cut(
    ended: bool, left: tuple[float, int], over: bool, found: tuple[float, int, bool]
) -> None:
    """Red before: the clock was read once more after the figures were made, so a trial that had ended was named cut."""
    driver = SimpleNamespace(run=lambda _until, _done: True, observe=lambda _seconds, _cut: left)
    assert _script().watch(driver, 3600.0, lambda: over, lambda: ended) == found


@pytest.mark.parametrize(
    ("until", "end"),
    [(None, 160.0), (5000.0, 160.0), (1030.0, 80.0), (900.0, -50.0)],
    ids=["its own minutes alone", "a later end of its set", "an earlier one", "one that is over"],
)
def test_a_trial_ends_at_the_latest_with_its_set(
    until: float | None, end: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: each trial had only its own minutes, however late in its set it began. It was ready at 40 on a clock
    that says 50 now, while 1000 seconds have passed since 1970."""
    script = _script()
    monkeypatch.setattr(script, "time", SimpleNamespace(perf_counter=lambda: 50.0, time=lambda: 1000.0))
    assert script.real_end(argparse.Namespace(minutes=2.0, until=until), 40.0) == end


def test_the_times_of_shards_that_run_at_once_are_not_judged() -> None:
    """Red before: eight hubs shared the machine, and each was judged as if it had it for itself."""
    script = _script()
    several = script.split(argparse.Namespace(tasks=10, shards=8, seed=1, beside=False))
    assert [(one.tasks, one.seed) for one in several[:3]] == [(2, 1), (2, 1001), (1, 2001)]
    assert (len(several), {one.beside for one in several}) == (8, {True})
    [alone] = script.split(argparse.Namespace(tasks=1, shards=8, seed=1, beside=False))
    assert not alone.beside


@pytest.mark.parametrize(
    ("name", "value"),
    [("tasks", "0"), ("pulls", "0"), ("shards", "0"), ("tasks", "-1"), ("minutes", "0"), ("hours", "nan")],
)
def test_a_trial_of_nothing_does_not_begin(name: str, value: str) -> None:
    """Red before: a trial of 0 tasks passed without one pull request."""
    parser = _script().arguments()
    assert parser.parse_args([f"--{name}", "1"]) is not None
    with pytest.raises(SystemExit):
        parser.parse_args([f"--{name}", value])


def test_a_trial_without_a_pull_request_proves_nothing() -> None:
    _clock, _github, repo = _world()
    assert invariants.broken(_result(), [], repo) == [invariants.EMPTY]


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
    down = Explained("github_down", disturbances.DOWN, 60, 120)
    pulls, coordinator = (f"agent_hub.{name} failed E('unavailable (503)')" for name in ("pulls", "coordinator"))
    said = [(90.0, pulls), (130.0, pulls), (90.0, coordinator)]
    assert invariants.unexplained("logged error", said, [down]) == [
        f"logged error: {pulls} (1 times, first at 2m)",
        f"logged error: {coordinator} (1 times, first at 2m)",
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
    assert not _covered(crew, "agent_hub.prflow.live prflow.dispatch key=x failed ValueError('z')")


def test_a_refused_start_explains_the_missing_start_of_its_own_head_only() -> None:
    """Red before: nothing explained it. The hub counts a start as not carried out when one of its two workflows was
    refused, and a late notice of the other one's run leaves it at that."""
    crew, github, _repo = _disturbed("light_start_fails")

    def missing(number: int, head: str) -> str:
        said = "its light checks may start and none did after 120 s"
        return f"agent_hub.prflow prflow start missing repo={REPO} number={number} head={head}: {said}"

    path = f"/repos/{REPO}/actions/workflows/platform-static.yml/dispatches"
    body = {"ref": "one", "inputs": {"pr": "5001", "head": "a" * 40}}
    assert not _covered(crew, missing(5001, "a" * 40))
    assert _ask(github, "POST", path, json=body).status_code == 502
    told = missing(5001, "a" * 40)
    assert [_covered(crew, told, after) for after in (0, 19, 21)] == [True, True, False]
    assert not _covered(crew, missing(5001, "b" * 40))
    assert not _covered(crew, missing(5002, "a" * 40))


def _hub_asks(github: GitHub) -> int:
    """A request of the hub while GitHub may refuse it, without a token of its own."""
    return github.handle(httpx.Request("GET", f"https://api.github.com/repos/{REPO}")).status_code


@pytest.mark.parametrize("late", ["review_late", "light_late"])
def test_an_outage_explains_a_late_step_but_no_failed_decision(late: str) -> None:
    """Red before: the pattern had `late` as a word of its own, which neither of the hub's two texts has."""
    crew, github, _repo = _disturbed("github_down")
    text = f"agent_hub.coordinator coordinator task=x pull=y {late} cause=z"
    crew.driver.clock.advance(21 * 60)
    assert not _covered(crew, text)
    assert _hub_asks(github) == 503
    assert (_covered(crew, text), _covered(crew, text, 14), _covered(crew, text, 16)) == (True, True, False)
    assert not _covered(crew, "agent_hub.coordinator coordinator task=x pull=y failed ValueError('z')")


def test_an_outage_explains_only_the_errors_of_a_refused_request() -> None:
    """Red before: during an outage every logged error of whole packages was explained, whatever it was."""
    crew, github, _repo = _disturbed("github_down")
    refused = "agent_hub.pulls.reader x failed GitHubAppError('unavailable (503)')"
    crew.driver.clock.advance(21 * 60)
    assert not _covered(crew, refused)  # nothing was refused yet
    assert _hub_asks(github) == 503
    assert (_covered(crew, refused), _covered(crew, refused, 2)) == (True, False)
    assert _covered(crew, "agent_hub.merging.executor merging.execute request failed WriterError('http_503')")
    assert _covered(crew, "record waits: 503 busy")
    for other in ("ValueError('z')", "GitHubAppError('refused (422)')", "GitHubAppError('rate_limited (403)')"):
        assert not _covered(crew, f"agent_hub.pulls.reader x failed {other}")


@pytest.mark.parametrize(("name", "minute", "until"), [("primary_limit", 21, 25), ("secondary_limit", 16, 2)])
def test_a_limit_explains_its_code_until_its_pause_is_over(name: str, minute: int, until: int) -> None:
    crew, github, _repo = _disturbed(name)
    crew.driver.clock.advance(minute * 60)
    held = "agent_hub.pulls.reader x failed GitHubAppError('throttled')"
    assert not _covered(crew, held)
    assert _hub_asks(github) == 403
    assert [_covered(crew, held, after) for after in (0, until - 0.5, until + 0.5)] == [True, True, False]
    assert not _covered(crew, "agent_hub.pulls.reader x failed ValueError('z')")


def test_an_error_names_what_it_was_raised_from() -> None:
    """Red before: a package that wraps the refusal in an error of its own logged no code, only its own words."""
    notes = Notes(VirtualClock())
    try:
        try:
            raise RuntimeError("unavailable (503)")
        except RuntimeError as refused:
            raise ValueError("the read failed") from refused
    except ValueError as error:
        told = (type(error), error, None)
    notes.emit(logging.LogRecord("agent_hub.pulls.reader", logging.ERROR, "", 1, "x failed", None, told))
    [(_at, text)] = notes.errors
    assert text == (
        "agent_hub.pulls.reader x failed ValueError('the read failed') from RuntimeError('unavailable (503)')"
    )
    assert Explained("github_down", disturbances.DOWN).covers(0, text)


def test_a_long_error_with_an_exception_is_judged_by_every_pull_request_it_names() -> None:
    """Red before: its line was cut after 200 characters first, so one nothing explains was excused by the others."""
    notes, error = Notes(VirtualClock()), ValueError("late")
    for last in (5001, 5002):
        line = f"x #5001 {'y' * 200} #{last} failed"
        told = (type(error), error, None)
        notes.emit(logging.LogRecord("agent_hub.pulls.reader", logging.ERROR, "", 1, line, None, told))
    explained = [Explained("webhooks", r"\blate\b", pull=5001)]
    assert [actors.explains(explained, at, text) for at, text in notes.errors] == [True, False]


def test_a_failed_merge_call_explains_the_merge_of_that_minute_only() -> None:
    crew, github, _repo = _disturbed("merge_fails")
    path = f"/repos/{REPO}/pulls/5001/merge"
    assert _ask(github, "PUT", path, json={}).status_code == 502
    crew.driver.clock.advance(240)
    assert _ask(github, "PUT", path, json={}).status_code == 502
    assert (_covered(crew, MERGING), _covered(crew, MERGING, 2), len(crew.explained)) == (True, False, 2)
    assert not _covered(crew, "agent_hub.merging.executor the row of a merge is gone")
    assert not _covered(crew, "agent_hub.merging.executor merging.execute request failed ValueError('z')")


def test_a_refused_token_explains_the_errors_of_that_minute_only() -> None:
    crew, github, _repo = _disturbed("expired_tokens")
    request = httpx.Request("GET", f"https://api.github.com/repos/{REPO}", headers={"Authorization": "token old"})
    assert not _covered(crew, "agent_hub.pulls.reader x failed DfxAppError('unauthorized (401)')")
    assert [github.handle(request).status_code for _ in range(2)] == [401, 401]
    assert len(crew.explained) == 1
    assert _covered(crew, "agent_hub.pulls.reader x failed DfxAppError('unauthorized (401)')")
    assert not _covered(crew, "agent_hub.pulls.reader x failed DfxAppError('unauthorized (401)')", 2)
    assert not _covered(crew, "agent_hub.pulls.reader head=ab401cd failed")


def _facts_late(*numbers: int) -> str:
    """The hub's error over the pull requests whose facts it read too late."""
    each = ", ".join(f"{REPO}#{number} 900 s" for number in numbers)
    return f"agent_hub.automerge.hubfacts pulls.facts late: 1 open heads wait for their facts: {each}"


def _not_seen(number: int, head: str) -> str:
    return f"record {{'refused': 'head_not_seen'}} (#{number} at {head[:8]})"


@pytest.mark.parametrize("lot", [0.5, 2.0], ids=["lost", "late"])
def test_a_lost_or_late_delivery_explains_only_its_own_pull_request_and_head(
    lot: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: one lost delivery explained for 35 minutes that the hub knew the head of no pull request at all."""
    crew, github, repo = _disturbed("webhooks")
    for name in ("one", "two"):
        _branch(repo, name, {f"{name}.py": "1\n"})
        github.open_pull(repo, name, name, "", "dev-one")
    head = repo.head_of(repo.pulls[5001])
    drawn = [9.0]
    monkeypatch.setattr(crew, "draw", lambda _key, _span: drawn[0])
    crew.deliveries(5001)
    assert not _covered(crew, _facts_late(5001))
    drawn[0] = lot
    crew.deliveries(5001)
    for text in (_facts_late(5001), _not_seen(5001, head)):
        assert (_covered(crew, text), _covered(crew, text, 36)) == (True, False)
    for text in (_facts_late(5002), _facts_late(5001, 5002), _not_seen(5002, head), _not_seen(5001, "f" * 40)):
        assert not _covered(crew, text)
    newer, drawn[0] = repo.push("one", {"one.py": "2\n"}, "Again.", "dev-one"), 9.0
    crew.deliveries(5001)
    assert not _covered(crew, _facts_late(5001), 2)
    assert not _covered(crew, _not_seen(5001, newer))


@pytest.mark.parametrize("beside", [5, 40])
def test_a_late_pull_request_nothing_explains_is_judged_beside_those_something_does(beside: int) -> None:
    """The hub's own error, as a trial makes it log and keeps it. Red before: it named the five longest waits alone, so
    the sixth, which nothing explains, was excused with them; and a long line was cut before it was judged."""
    crew, github, repo = _disturbed("webhooks")
    for place in range(beside + 1):
        _branch(repo, f"p{place}", {f"p{place}.py": "1\n"})
        github.open_pull(repo, f"p{place}", f"p{place}", "", "dev-one")
    numbers = sorted(repo.pulls)
    for number in numbers[:beside]:
        disturbances._unheard(crew, number)
    now, ident, process = START + timedelta(hours=1), UUID(int=1), _Process(crew.driver)
    rows = [
        (ident, number, REPO, now - timedelta(seconds=900 - place), False, False, True, now)
        for place, number in enumerate(numbers)
    ]

    def look(late: list[Any]) -> str:
        """What the hub logs when `late` wait, the longest first. As in the reader, which measures again and again, a
        measurement before the changes found none of them: a wait counts from there on at the earliest."""
        hubfacts.reset()
        answers = iter([SimpleNamespace(fetchall=list), SimpleNamespace(fetchall=lambda: late)])
        connection = cast(Any, SimpleNamespace(execute=lambda *_asked: next(answers)))
        hubfacts.look(connection, now - timedelta(seconds=1000), [ident])
        hubfacts.look(connection, now, [ident])
        return process.notes.errors[-1][1]

    logger = logging.getLogger("agent_hub")
    logger.addHandler(process.notes)
    try:
        process._patched()
        explained, mixed = look(rows[:beside]), look(rows)
    finally:
        process._patch.undo()
        logger.removeHandler(process.notes)
        hubfacts.reset()
    assert (_covered(crew, explained), _covered(crew, mixed)) == (True, False)
    assert f"#{numbers[-1]} " in mixed


def test_the_refusal_of_a_record_names_its_pull_request_and_its_head() -> None:
    crew, given = _refused("head_not_seen", moved=False)
    [(_at, text)] = crew.refusals
    assert text.endswith(f" (#5001 at {given.head[:8]})")


def test_a_person_explains_a_refused_record_only_of_the_pull_request_of_the_push() -> None:
    crew = _Alone(Work("t1p1", "task", Plan(), 5001))
    disturbances._gone(crew, crew.works[5001])
    refused = "record {{'refused': 'stale_head'}} (#{} at abcdef12)"
    assert (_covered(crew, refused.format(5001)), _covered(crew, refused.format(5002))) == (True, False)


@pytest.mark.parametrize("reads", [True, False], ids=["a hub that reads by itself", "one that waits for the notice"])
def test_no_notice_of_one_final_check_arrives(reads: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: any lost delivery counted, though every notice of the end of each check may have arrived."""
    crew, github, repo = _disturbed("webhooks")
    crew.deliveries = lambda _number: [1.0]  # no other notice is lost
    told: list[str] = []
    monkeypatch.setattr(actors, "QUEUE", SimpleNamespace(enqueue=lambda _key, reason: told.append(reason)))
    crew._repo_id = UUID(int=1)
    _branch(repo, BRANCH, {"a.py": "1\n"})
    work = Work("t1p1", "task", Plan(), github.open_pull(repo, BRANCH, "One", "", "dev-one").number, 0.0)
    crew.works, crew.planned = {work.number: work}, [work]
    head = repo.branches[BRANCH]
    waits = machine.State(repo=REPO, number=work.number, head=head, wait_reason=machine.CHECKS_PENDING)
    crew.hub.kept["task"] = [waits]
    github.end_run(repo, github.start_run(repo, STATIC, BRANCH, "workflow_dispatch", work.number), "success")
    github.on_change, github.on_run, crew.driver.on_events = crew.webhook, crew.run_started, crew.look
    run = github.start_run(repo, disturbances.LAST_LIGHT, BRANCH, "workflow_dispatch", work.number)
    crew.driver.run(3600, lambda: run.status == "completed")
    crew.driver.run(crew.driver.clock.elapsed() + 5 * 60, lambda: False)
    effect = disturbances.DISTURBANCES["webhooks"].effects[-1]
    assert (told, crew.effects[effect], crew.arrives(work.number)) == (["check"], 0, False)  # only of its begin
    if reads:
        crew.hub.kept["task"] = [replace(waits, wait_reason=machine.READY_PENDING)]
    crew.driver.run(crew.driver.clock.elapsed() + 10 * 60, lambda: False)
    assert (told, crew.effects[effect], crew.arrives(work.number)) == (["check"], 1, reads)
    crew.sample()
    assert (work.longest_missed > invariants.MISSED_MINUTES * 60, dict(crew.driver.failures)) == (not reads, {})
    assert disturbances.UNHEARD == invariants.MISSED_MINUTES


def _silent(monkeypatch: pytest.MonkeyPatch) -> tuple[_Alone, GitHub, Repo, Work, list[str]]:
    """A hub that waits for the final check of a pull request, which has just ended without a notice, and the reasons of
    the notices that reach the hub from now on."""
    crew, github, repo = _disturbed("webhooks")
    crew.deliveries = lambda _number: [1.0]  # no other notice is lost
    told: list[str] = []
    monkeypatch.setattr(actors, "QUEUE", SimpleNamespace(enqueue=lambda _key, reason: told.append(reason)))
    crew._repo_id = UUID(int=1)
    _branch(repo, BRANCH, {"a.py": "1\n"})
    work = Work("t1p1", "task", Plan(), github.open_pull(repo, BRANCH, "One", "", "dev-one").number, 0.0)
    crew.works, crew.planned = {work.number: work}, [work]
    head = repo.branches[BRANCH]
    waits = machine.State(repo=REPO, number=work.number, head=head, wait_reason=machine.CHECKS_PENDING)
    crew.hub.kept["task"] = [waits]
    github.end_run(repo, github.start_run(repo, STATIC, BRANCH, "workflow_dispatch", work.number), "success")
    github.on_run = crew.run_started
    run = github.start_run(repo, disturbances.LAST_LIGHT, BRANCH, "workflow_dispatch", work.number)
    crew.driver.run(3600, lambda: run.status == "completed")
    return crew, github, repo, work, told


@pytest.mark.parametrize("then", ["pushed", "closed"])
def test_the_notice_of_a_new_head_or_of_an_end_arrives_during_the_silence(
    then: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: only the number was compared, so for up to a minute after a push its notice was lost as well, which
    nothing explained."""
    crew, github, repo, work, told = _silent(monkeypatch)
    lost = crew.driver.clock.elapsed()
    crew.webhook(repo, work.number, "check")
    crew.driver.run(lost + 10, lambda: False)
    assert told == []
    if then == "pushed":
        repo.push(BRANCH, {"a.py": "2\n"}, "Again.", "dev-one")
    else:
        github.close(repo, repo.pulls[work.number])
    crew.webhook(repo, work.number, "pull_request")
    crew.driver.run(lost + 20, lambda: False)
    assert (told, dict(crew.driver.failures)) == (["pull_request"], {})


@pytest.mark.parametrize("job", [False, True], ids=["then a reason", "then a job"])
@pytest.mark.parametrize(
    "shown",
    [
        *("another head", "a turn", "nothing", "not read", "a conflict", machine.AUTO_FIX, machine.CONFLICT_LIST),
        *(machine.CARRY_PENDING, machine.REVIEW2_UNREAD, machine.CHECKS_HELD, machine.CHANGE_UNREAD),
    ],
)
def test_only_progress_at_the_same_head_ends_the_silence_about_a_final_check(
    shown: str, job: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: whatever else the hub said counted as progress, also that it waits for the checks of an older head;
    the notices then came again, and the next one told a hub that reads nothing by itself of the end."""
    crew, _github, repo, work, told = _silent(monkeypatch)
    [waits], head = crew.hub.kept["task"], repo.branches[BRANCH]
    lost = crew.driver.clock.elapsed()
    conflict = machine.Order(UUID(int=1), machine.CONFLICT, head, crew.driver.clock())
    crew.hub.kept["task"] = [
        {
            "another head": replace(waits, head="b" * 40),
            "a turn": replace(waits, wait_reason=machine.TURN_OPEN),
            "nothing": replace(waits, wait_reason=None),
            "not read": replace(waits, wait_reason="read_failed"),
            "a conflict": replace(waits, wait_reason=None, order=conflict),
        }.get(shown, replace(waits, wait_reason=shown))
    ]
    crew.driver.run(lost + 3 * 60, lambda: False)
    crew.webhook(repo, work.number, "check")
    crew.driver.run(lost + 5 * 60, lambda: False)
    effect = disturbances.DISTURBANCES["webhooks"].effects[-1]
    assert (told, crew.effects[effect], crew.arrives(work.number)) == ([], 0, False)
    review = machine.Order(UUID(int=2), machine.REVIEW_2, head, crew.driver.clock(), run=2)
    after = replace(waits, wait_reason=None, order=review) if job else replace(waits, wait_reason=machine.READY_PENDING)
    crew.hub.kept["task"] = [after]
    crew.driver.run(lost + 7 * 60, lambda: False)
    assert (crew.effects[effect], crew.arrives(work.number), dict(crew.driver.failures)) == (1, True, {})


@pytest.mark.parametrize("delivered", [False, True], ids=["ordered", "delivered"])
@pytest.mark.parametrize(
    ("reason", "run", "knows"),
    [
        (machine.NOT_MERGED, None, True),
        (machine.MERGE_RING, None, True),
        (machine.MIGRATIONS, None, True),  # of a finished head
        (machine.MIGRATIONS, 1, False),
        (machine.MIGRATIONS, 2, False),
        (machine.CHECKS_REASON, None, False),
        (machine.NO_VERDICT, 1, False),
        (machine.ROUNDS_REASON, None, False),
    ],
)
def test_a_question_shows_the_end_of_the_checks_only_at_a_finished_head(
    reason: str, run: int | None, knows: bool, delivered: bool
) -> None:
    """Red before: every job `ask` counted, also the one for migrations that comes before the machine looks at the
    checks, and the one that says that the wait for them is over; and later still each of them once a session had it,
    by the reason `session_asked`."""
    crew, head = _disturbed("webhooks")[0], "a" * 40
    work = Work("t1p1", "task", Plan(), 5001)
    order = machine.Order(UUID(int=1), machine.ASK, head, crew.driver.clock(), reason=reason, run=run)
    state = machine.State(repo=REPO, number=work.number, head=head, order=order)
    if delivered:
        order = replace(order, delivered_at=crew.driver.clock())
        state = replace(state, order=order, wait_reason=machine.SESSION_ASKED)
    crew.hub.kept["task"] = [state]
    assert disturbances._went_on(crew, work, head, 0.0) is knows


@pytest.mark.parametrize(
    ("static", "shown", "arrives"),
    [("success", None, False), (None, None, True), ("failure", None, True), ("success", "b" * 40, True)],
    ids=["the final one", "another one never started", "another one failed", "the hub waits at another head"],
)
def test_only_the_last_check_the_hub_waits_for_at_this_head_goes_unheard(
    static: str | None, shown: str | None, arrives: bool
) -> None:
    """Red before: without any run of the other workflow the check counted as the final one, and so did one at a head
    the hub did not wait at; the effect then proved nothing of a lost final check."""
    crew, github, repo = _disturbed("webhooks")
    _branch(repo, BRANCH, {"a.py": "1\n"})
    work = Work("t1p1", "task", Plan(), github.open_pull(repo, BRANCH, "One", "", "dev-one").number, 0.0)
    crew.works = {work.number: work}
    head = shown or repo.branches[BRANCH]
    state = machine.State(repo=REPO, number=work.number, head=head, wait_reason=machine.CHECKS_PENDING)
    crew.hub.kept["task"] = [state]
    if static is not None:
        github.end_run(repo, github.start_run(repo, STATIC, BRANCH, "workflow_dispatch", work.number), static)
    run = github.start_run(repo, disturbances.LAST_LIGHT, BRANCH, "workflow_dispatch", work.number)
    assert crew.checks_end(repo, run) == "success"
    assert crew.arrives(work.number) is arrives


def test_only_the_job_of_the_hub_ends_a_ring_of_merge_orders() -> None:
    """Red before: a person ended the ring after two hours, though the hub gives a session the job for it."""
    crew, github, repo = _disturbed("mutual_order")
    crew.author = "dev-one"
    works = []
    for name in ("one", "two"):
        _branch(repo, name, {f"{name}.py": "1\n"})
        works.append(Work(name, "task", Plan(), github.open_pull(repo, name, name, "", "dev-one").number, 0.0))
    crew.tasks["task"].works = works
    [effect] = disturbances.DISTURBANCES["mutual_order"].effects
    crew.driver.run(130 * 60, lambda: False)
    first, second = (repo.pulls[work.number] for work in works)
    assert (crew.effects[effect], dict(crew.driver.failures)) == (0, {})
    assert f"after #{second.number}" in first.body
    assert f"after #{first.number}" in second.body
    order = machine.Order(UUID(int=1), machine.ASK, "a" * 40, START, reason=machine.MERGE_RING)
    for worked in (True, False):  # the text has no order left the second time
        given = Given("one", machine.ASK, machine.MERGE_RING, "a" * 40)
        crew.decide(crew.sessions["s"], works[1], order, given)
        assert (given.worked, crew.effects[effect]) == (worked, 1)
    assert second.body == body_of("two")
    assert f"after #{second.number}" in first.body


@pytest.mark.parametrize("both", [False, True], ids=["the newest one twice", "both"])
def test_a_ring_of_merge_orders_gives_its_job_to_one_pull_request(both: bool) -> None:
    """Red before: a hub that gave it to both passed, though each session then took its own order out."""
    crew, github, repo = _disturbed("mutual_order")
    crew.author = "dev-one"
    states: list[machine.State] = []
    texts_of: list[str] = []
    for place, name in enumerate(("one", "two")):
        _branch(repo, name, {f"{name}.py": "1\n"})
        number = github.open_pull(repo, name, name, body_of(name), "dev-one").number
        crew.works[number] = Work(name, "task", Plan(), number, 0.0)
        order, text = _job("ask merge_order_ring", number, 7 + place)
        states.append(machine.State(repo=REPO, number=number, head=order.head, order=order))
        texts_of.append(text)
    crew.tasks["task"].works = list(crew.works.values())
    crew.hub.kept["task"] = states
    crew.works[5002].give(Given("before", machine.ASK, machine.MERGE_RING, "c" * 40, "its session crashed"))
    handed = [0, 1] if both else [1]
    covers = [str(cast(machine.Order, states[place].order).id) for place in handed]
    text = texts.prompt([texts_of[place] for place in handed], parallel=True, mid=False)
    notice = {"id": "n", "kind": "coordinator", "session_id": "s", "covers": covers, "text": text}
    crew.take(crew.sessions["s"].device, notice)
    assert [len(work.given) for work in crew.works.values()] == [int(both), 2]
    lines = [text for _at, text in crew.wrong_jobs]
    said = "#{} and #{} of one ring both got the job to correct their order"
    assert lines == ([said.format(5001, 5002), said.format(5002, 5001)] if both else [])


@pytest.mark.parametrize("name", ["closing", "ask not_merged"])
def test_ready_beside_an_open_earlier_pull_request_is_refused_and_its_job_is_wrong(name: str) -> None:
    """Red before: the session made it Ready, which the platform refuses, and the job for it passed."""
    work, repo = _merged(CLEAN)
    work.ended = None
    crew, (_clock, github, _repo) = _Alone(work, repo=repo), _world()
    crew.github, crew.author = github, "dev-one"
    _branch(repo, "two", {"two.py": "1\n"})
    earlier = github.open_pull(repo, "two", "Two", body_of("two"), "dev-one")
    pull = repo.pulls[work.number]
    pull.body = body_of("one").replace(actors.NO_ORDER, f"- Merge order: after #{earlier.number}")
    pull.draft = True
    order, _text = _job(name, work.number)
    session = crew.sessions["s"]
    session.state = "working"
    assert not crew.ready(work)  # a session that leads itself is refused as well, and nobody asked for it
    assert crew.wrong_jobs == []
    crew.act(session, work, order)
    line = f"Ready of #{work.number} was asked for while the earlier #{earlier.number} is open"
    assert (pull.draft, crew.wrong_jobs) == (True, [(0.0, line)])
    github.close(repo, earlier)
    session.state = "working"
    crew.act(session, work, order)
    assert (pull.draft, len(crew.wrong_jobs)) == (False, 1)


def test_a_session_makes_no_draft_ready_that_a_person_holds() -> None:
    """Red before: it did, though the platform refuses it, so the trial merged against a person's hold."""
    work, repo = _merged(CLEAN)
    crew, (_clock, github, _repo) = _Alone(work, repo=repo), _world()
    crew.github, crew.author = github, "dev-one"
    pull = repo.pulls[work.number]
    pull.draft = True
    github.set_draft(repo, pull, True, "dev-one")  # its own draft holds nothing
    github.set_draft(repo, pull, True, disturbances.STRANGER)
    github.set_draft(repo, pull, True, BOT)
    assert not crew.ready(work)
    assert pull.draft
    github.set_draft(repo, pull, False, disturbances.STRANGER)
    github.set_draft(repo, pull, True, "dev-one")
    assert crew.ready(work)
    assert not pull.draft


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
        # red before: only the begin of a line was read, so a name alone passed beside its verdict
        (["one: exit 0 verdict: pass", "two: exit 0 verdict: pass", "one"], ["not expected: one"]),
        (["one: exit 0 verdict: pass", "two: exit 0 verdict: pass", ""], ["not expected: "]),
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


def _wide(root: Path, trial: str) -> tuple[int, list[str]]:
    """The exit code and the lines of the judgement of the set `wide` in `root`, whose trial is the shell code
    `trial`."""
    script = Path(__file__).resolve().parents[3] / "scripts/coordinator_trial_all.sh"
    found = subprocess.run(
        ["bash", str(script), "wide"],
        cwd=root,
        env={**os.environ, "BASH_FUNC_python%%": f"() {{ {trial}\n}}"},
        capture_output=True,
        text=True,
        check=False,
    )
    return found.returncode, found.stdout.partition("== judgement\n")[2].splitlines()


def test_a_set_judges_only_lines_it_wrote_itself(tmp_path: Path) -> None:
    """Red before: a file of verdicts nobody could write kept the success of an earlier run, and the set passed."""
    out = tmp_path / "trial-out"
    out.mkdir()
    verdicts = out / "verdicts"
    verdicts.write_text("wide: exit 0 verdict: pass\n", encoding="utf-8")
    verdicts.chmod(0o444)
    assert _wide(tmp_path, "return 1;") == (1, ["not passed: wide: exit 1 "])
    assert _wide(tmp_path, "echo 'verdict: pass';") == (0, ["every expected trial and check passed"])
    # no file can grow any more once the trial ended
    full = "trap '' XFSZ; ulimit -f 0;"
    lines = ["not passed: wide has 0 verdicts", "not passed: a verdict or a figure could not be written"]
    assert _wide(tmp_path, full) == (1, lines)
    verdicts.unlink()
    verdicts.mkdir()
    assert _wide(tmp_path, "echo 'verdict: pass';") == (2, [])


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/coordinator_trial_all.sh"
PASSES = {"BASH_FUNC_python%%": "() { echo 'verdict: pass'; }", "BASH_FUNC_nproc%%": "() { echo 8; }"}
"""A trial that passes and a machine of eight cores, for the script."""


def test_the_set_proof_runs_every_disturbance_within_one_test_run(tmp_path: Path) -> None:
    """Red before: four trials were cut by their end in real time; then only `fast` and `all` were counted, though all
    of them together could take 91 minutes on 8 cores. A test run has 88, the setup and the checks included, so every
    trial ends with the set, and the two longest have their whole time until then."""
    told = tmp_path / "told"
    stubs = dict.fromkeys(("BASH_FUNC_ruff%%", "BASH_FUNC_mypy%%"), "() { :; }")
    python = f"() {{ echo \"$*\" >> '{told}'; echo 'verdict: pass'; }}"
    env = {**os.environ, **PASSES, **stubs, "BASH_FUNC_python%%": python}
    began = int(time.time())
    found = subprocess.run(["bash", str(SCRIPT), "proof"], cwd=tmp_path, env=env, capture_output=True, check=False)
    assert found.returncode == 0
    parser = _script().arguments()
    asked: dict[str, argparse.Namespace] = {}
    for line in told.read_text(encoding="utf-8").splitlines():
        if line.startswith("scripts/coordinator_trial.py "):
            options = parser.parse_args(line.split()[1:])
            assert options.profile not in asked
            asked[options.profile] = options
    assert asked.keys() == disturbances.PROFILES.keys()
    beside = [options.minutes for name, options in asked.items() if name != "fast"]
    assert [name for name, options in asked.items() if not options.beside] == ["fast"]
    assert max(beside) == asked["all"].minutes
    assert asked["fast"].minutes + asked["all"].minutes <= 75
    [until] = {options.until for options in asked.values()}
    assert began + 75 * 60 <= until <= time.time() + 75 * 60


@pytest.mark.parametrize("cores", [1, 7])
def test_the_set_proof_refuses_a_machine_with_too_few_cores_before_its_first_check(tmp_path: Path, cores: int) -> None:
    """Red before: it began on any machine, and the end of the test run cut it without a judgement."""
    told = tmp_path / "told"
    stub = f"() {{ echo \"$*\" >> '{told}'; }}"
    env = {**os.environ, **{f"BASH_FUNC_{name}%%": stub for name in ("python", "ruff", "mypy")}}
    env["BASH_FUNC_nproc%%"] = f"() {{ echo {cores}; }}"
    command = ["bash", str(SCRIPT), "proof"]
    found = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
    assert (found.returncode, found.stdout, told.exists()) == (2, "", False)
    assert found.stderr.endswith(f"proof needs 8 cores, this machine has {cores}\n")


def _unwritable(root: Path, arguments: list[str], stream: str) -> int:
    """The exit code of the script in `root` while nobody can write its `stream`."""
    with open("/dev/full", "w", encoding="utf-8") as full:
        streams: dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, stream: full}
        command = ["bash", str(SCRIPT), *arguments]
        return subprocess.run(command, cwd=root, env={**os.environ, **PASSES}, check=False, **streams).returncode


@pytest.mark.parametrize(
    "lines",
    [[], ["one: exit 1 verdict: fail"], ["one: exit 0 verdict: pass", "two: exit 0 verdict: pass"]],
    ids=["no verdict", "a failed one", "one not expected"],
)
def test_a_failed_judgement_fails_also_when_nobody_can_write_it(tmp_path: Path, lines: list[str]) -> None:
    """Red before: the failure was kept only once its line was written, so a full output ended with 0."""
    verdicts = tmp_path / "verdicts"
    verdicts.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    assert _unwritable(tmp_path, ["judge", str(verdicts), "one"], "stdout") == 1


def test_a_set_whose_judgement_or_refusal_nobody_can_write_never_ends_with_0(tmp_path: Path) -> None:
    """Red before: a set that passed ended with 0 without its last line, and `full` began on a machine too small."""
    assert _unwritable(tmp_path, ["wide"], "stderr") == 0
    assert _unwritable(tmp_path, ["wide"], "stdout") == 1
    assert _unwritable(tmp_path, ["full"], "stderr") == 2
    assert _unwritable(tmp_path, ["unknown"], "stderr") == 2


@pytest.mark.parametrize("names", [[], ["one"]], ids=["without a name", "with one"])
def test_a_missing_file_of_verdicts_fails(tmp_path: Path, names: list[str]) -> None:
    """Red before: without a name nothing failed, since only the names were counted."""
    missing = tmp_path / "missing"
    command = ["bash", str(SCRIPT), "judge", str(missing), *names]
    found = subprocess.run(command, capture_output=True, text=True, check=False)
    assert (found.returncode, found.stdout) == (1, f"not passed: no file of verdicts: {missing}\n")


def _asked_for(largest: float, text: str = "SELECT ?", **known: Any) -> dict[str, Any]:
    """A statement as `figures.judged` has it, by default without a time of the server."""
    unknown = {"server": None, "server_over": 0, "by_timer": largest, "unknown": int(largest > 500)}
    return {"largest": largest, "over": int(largest > 500), "count": 9, "text": text, **unknown, **known}


def test_a_slow_call_statement_or_pass_fails_unless_the_trial_ran_beside_others() -> None:
    load = {
        "statements_ms": {
            "job x 01ab": _asked_for(500.5),
            "job y 02cd": _asked_for(500.0, "COMMIT"),
            "job z 03ef": _asked_for(650.0, server=520.25, server_over=1, by_timer=0.0, unknown=0),
        },
        "routes_ms": {
            "GET /x": {"largest": 501.5, "over": 1, "db_ms": 12.25, "statements": 4},
            "GET /y": {"largest": 499.0, "over": 0},
        },
        "job_pass_ms": {
            "slow": {"largest": 61_000.5, "interval": 60_000.0},
            "pulls.read": {"largest": 4100.0, "interval": 1000.0, "longest_pass_builds": 48},
            "fast": {"largest": 1.0, "interval": 60_000.0},
        },
    }
    work, repo = _merged(CLEAN)
    assert _verdict(work, repo, load=load) == [
        "statement over 500 ms: job x 01ab: 500.5 ms by the hub's timer, unknown at the server (1 times): SELECT ?",
        "statement over 500 ms: job z 03ef: 520.25 ms at the server (1 times), 650 ms by the hub's timer: SELECT ?",
        "route over 500 ms: GET /x: 501.5 ms (1 calls), 12.2 ms of the slowest in 4 statements",
        "a pass longer than its interval: slow: 61000.5 of 60000.0 ms",
        "a pass longer than its interval: pulls.read: 4100 of 1000.0 ms, with 48 builds",
    ]
    assert invariants.broken(_result(load=load), [work], repo, beside=True) == []


def test_a_statement_slow_by_the_hubs_timer_alone_breaks_nothing_and_stays_shown() -> None:
    """Red before: a thread that waited for the interpreter made a statement of 2 ms a defect of the hub."""
    waited = _asked_for(606.7, server=12.0, by_timer=0.0, unknown=0)
    load = {"statements_ms": {"job x 01ab": waited}, "routes_ms": {}, "job_pass_ms": {}}
    work, repo = _merged(CLEAN)
    assert _verdict(work, repo, load=load) == []
    found = [str(one) for one in invariants.criteria(_result(load=load), [work], repo)]
    assert "slowest statement: 12 ms, job x 01ab; 606.7 ms by the hub's timer (max 500 ms)" in found


def _slow(pid: int | None = 7, began: float = 10.0, ended: float = 10.25) -> where.Slow:
    return where.Slow("job x 01ab", "SELECT ?", ended - began, began, ended, pid)


@pytest.mark.parametrize(
    ("found", "ms"),
    [
        ([], 10.0),
        ([(10.1, 3.0), (10.2, 120.0)], 129.0),
        ([(9.9, 50.0), (10.001, 150.0), (10.2, 4.0), (10.4, 90.0)], 12.0),
        ([(10.249, 248.0)], 250.0),
        ([(10.2, 300.0)], None),
        ([(10.2, None)], None),
        ([(9.5, None)], 10.0),
        # red before: a failure of another statement within two milliseconds of this one made its time unknown
        ([(9.9985, None)], 10.0),
        ([(10.2505, None)], 10.0),
        ([(9.9995, None)], None),
    ],
    ids=[
        "nothing logged",
        "its steps",
        "others before and after",
        "never more than the hub's timer",
        "no step of it alone",
        "it failed",
        "failed before",
        "failed just before",
        "failed just after",
        "perhaps failed itself, since the log cuts its times",
    ],
)
def test_the_time_of_the_server_is_that_of_the_steps_within_the_statement(
    found: list[tuple[float, float | None]], ms: float | None
) -> None:
    assert where.at_most(_slow(), [where.Step(*one) for one in found]) == ms


def test_a_statement_of_no_single_connection_has_no_time_of_the_server() -> None:
    assert where.at_most(_slow(None), []) is None


def test_the_log_is_read_over_the_ends_of_its_parts_and_its_texts_forge_no_line() -> None:
    log = (
        b"10.100 7 LOG:  duration: 3.250 ms  parse <unnamed>: SELECT 1\n"
        b"\t10.150 7 LOG:  duration: 999.000 ms  forged\n"
        b"10.200 8 LOG:  duration: 50.000 ms  statement: COMMIT\n"
        b"10.300 7 ERROR:  canceling statement\n"
        b"10.400 7 LOG:  duration: 1"
    )
    for size in (1, 7, len(log)):
        parts = [log[start : start + size] for start in range(0, len(log), size)]
        assert where.steps(parts, {7}) == {7: [where.Step(10.1, 3.25), where.Step(10.3, None)]}


class _Server:
    """A connection of a superuser whose server has the log `log`; `SELECT pg_sleep` adds the line `proof` to it."""

    def __init__(self, log: bytes, proof: bytes) -> None:
        self.log, self.proof = log, proof
        self.info = SimpleNamespace(backend_pid=99)
        self.said: list[str] = []

    def execute(self, query: Any, values: tuple[Any, ...] = (), **_options: Any) -> Any:
        text = query if isinstance(query, str) else query.as_string(None)
        self.said.append(text)
        row: Any = None
        if "pg_sleep" in text:
            self.log += self.proof
        elif "pg_stat_file" in text:
            row = (len(self.log) if self.log else None,)
        elif "pg_read_binary_file" in text:
            row = (self.log[values[1] : values[1] + values[2]],)
        return SimpleNamespace(fetchone=lambda: row)


PROOF = b"20.000 99 LOG:  duration: 50.100 ms  execute <unnamed>: SELECT pg_sleep($1)\n"


@pytest.mark.parametrize(
    ("proof", "server"), [(PROOF, 129.0), (b"", None)], ids=["a log that can be read", "one that cannot"]
)
def test_a_log_without_the_proof_gives_no_time_of_the_server(proof: bytes, server: float | None) -> None:
    old = b"10.100 7 LOG:  duration: 90.000 ms  statement: of another trial\n"
    admin = _Server(old, proof)
    statements = where.Statements()
    statements.begin(cast(Any, admin), "trial_one")
    assert admin.said[0] == 'ALTER DATABASE "trial_one" SET "log_min_duration_statement" = \'2ms\''
    admin.log += b"10.100 7 LOG:  duration: 3.000 ms  bind\n10.200 7 LOG:  duration: 120.000 ms  execute\n"
    statements.slow = [_slow(), _slow(None, 11.0, 11.5)]
    waited, slow = statements.judged(cast(Any, admin))
    assert (waited.ms, waited.server, slow.ms, slow.server) == (500.0, None, 250.0, server)
    assert str(waited) == "500.0 by the hub's timer, unknown at the server: job x 01ab: SELECT ?"


def test_a_log_the_server_does_not_give_leaves_every_time_unknown() -> None:
    def execute(*_query: Any, **_options: Any) -> Any:
        raise psycopg.errors.InsufficientPrivilege("invented")

    statements = where.Statements()
    statements.slow = [_slow()]
    admin = SimpleNamespace(info=SimpleNamespace(backend_pid=99), execute=execute)
    assert [one.server for one in statements.judged(cast(Any, admin))] == [None]


def test_a_statement_that_ends_while_the_log_is_read_is_left_out() -> None:
    """Red before: the list was read again after the connections were chosen, which ended in a `KeyError`."""
    statements = where.Statements()
    statements.slow = [_slow()]

    class Late(_Server):
        def execute(self, query: Any, values: tuple[Any, ...] = (), **options: Any) -> Any:
            if "pg_read_binary_file" in str(query):  # a thread of the hub ends a slow statement meanwhile
                statements.slow.append(_slow(8))
            return super().execute(query, values, **options)

    log = b"10.200 7 LOG:  duration: 120.000 ms  execute\n"
    assert [one.server for one in statements.judged(cast(Any, Late(log, PROOF)))] == [128.0]
    assert len(statements.slow) == 2


def _cursor(kind: type[Any] = timing.TimedCursor, *, autocommit: bool = True, block: bool = False, **said: Any) -> Any:
    """A cursor without a server: of a connection in autocommit, inside a transaction block with `block`."""
    status = pq.TransactionStatus.INTRANS if block else pq.TransactionStatus.IDLE
    pgconn = SimpleNamespace(pipeline_status=0, backend_pid=7, transaction_status=status)
    found = cast(Any, kind).__new__(kind)
    found._conn = SimpleNamespace(pgconn=pgconn, autocommit=autocommit, prepare_threshold=said.get("threshold", 5))
    found.format = said.get("format", pq.Format.TEXT)
    return found


NEVER = {"prepare": False}


@pytest.mark.parametrize(
    ("cursor", "params", "options", "pid"),
    [
        (_cursor(), (1,), {}, None),
        (_cursor(), (1,), NEVER, None),
        (_cursor(), None, NEVER, 7),
        (_cursor(threshold=None), None, {}, 7),
        (_cursor(), None, {}, None),
        (_cursor(), None, {**NEVER, "binary": True}, None),
        (_cursor(format=pq.Format.BINARY), None, NEVER, None),
        (_cursor(WholeCursor), None, NEVER, None),
        (_cursor(block=True), (1,), {}, 7),
        (_cursor(autocommit=False), (1,), {}, 7),
    ],
    ids=[
        "with parameters",
        "with parameters and never prepared",
        "one simple query, as the pool's RESET",
        "a connection that prepares nothing",
        "perhaps prepared",
        "a binary answer",
        "a cursor of binary answers",
        "a whole answer",
        "in a transaction block",
        "no autocommit",
    ],
)
def test_the_time_of_a_commit_the_server_does_not_log_is_unknown(
    cursor: Any, params: Any, options: dict[str, Any], pid: int | None
) -> None:
    """Red before: a statement with parameters in autocommit that took 702.7 ms, nearly all of it its commit, was shown
    with at most 10 ms at the server."""
    statements = where.Statements()

    def execute(_cursor: Any, query: str, _params: Any = None, **_options: Any) -> None:
        statements.done(query, 0.6)

    statements.executing(execute)(cursor, "SELECT a", params, **options)
    assert [one.pid for one in statements.slow] == [pid]


def test_a_slow_statement_is_kept_with_its_connection_and_one_of_a_pipeline_without() -> None:
    statements = where.Statements()

    def connection(pipeline: int = 0) -> Any:
        return SimpleNamespace(pgconn=SimpleNamespace(pipeline_status=pipeline, backend_pid=7), autocommit=False)

    def execute(_cursor: Any, query: str, seconds: float) -> str:
        statements.done(query, seconds)
        return query

    def command(_connection: Any, query: str) -> Any:
        yield "waits"
        statements.done(query, 0.6, command=True)
        return "done"

    run = statements.executing(execute)
    assert run(SimpleNamespace(connection=connection()), "SELECT a", 0.6) == "SELECT a"
    run(SimpleNamespace(connection=connection()), "SELECT b", 0.5)
    run(SimpleNamespace(connection=connection(1)), "SELECT c", 0.6)
    with timing.attributed("trial.job"):
        assert list(statements.commanding(command)(connection(), "COMMIT")) == ["waits"]
    statements.done("SELECT d", 0.6)
    statements.done(None, 0.6, fixed=timing.PIPELINE_SHAPE)
    assert [(one.text, one.pid) for one in statements.slow] == [
        ("SELECT a", 7),
        ("SELECT c", None),
        ("COMMIT", 7),
        ("SELECT d", None),
        (timing.PIPELINE_WAIT, None),
    ]
    assert statements.slow[2].name == f"job trial.job {timing.command_shape('COMMIT').digest}"
    assert all(one.began <= one.ended for one in statements.slow)


@pytest.mark.parametrize("kind", ["statement", "command"])
def test_the_time_of_a_statement_that_failed_on_the_side_of_the_hub_is_unknown(kind: str) -> None:
    """Red before: without a line of the failure in the log it was shown with the few milliseconds of its logged steps,
    though it took longer than its maximum."""
    statements = where.Statements()
    pgconn = SimpleNamespace(pipeline_status=0, backend_pid=7)
    connection = SimpleNamespace(pgconn=pgconn, autocommit=False)

    def answer(query: str) -> None:
        try:
            if query == "lost":
                raise psycopg.OperationalError("invented")
        finally:
            statements.done(query, 0.6)

    def execute(_cursor: Any, query: str, _params: Any = None) -> None:
        answer(query)

    def command(_connection: Any, query: str) -> Any:
        yield "waits"
        answer(query)

    def run(query: str) -> None:
        if kind == "statement":
            statements.executing(execute)(SimpleNamespace(connection=connection), query)
        else:
            list(statements.commanding(command)(connection, query))

    run("before")
    with pytest.raises(psycopg.OperationalError, match="invented"):
        run("lost")
    run("after")
    assert [one.pid for one in statements.slow] == [7, None, 7]


def test_a_closed_connection_has_no_process_of_the_server() -> None:
    class Closed:
        pipeline_status = 0

        @property
        def backend_pid(self) -> int:
            raise psycopg.OperationalError("the connection is closed")

    assert where._pid(SimpleNamespace(pgconn=Closed())) is None


def test_the_slowest_call_of_a_route_is_kept_once_with_its_statements() -> None:
    calls = where.Calls()

    def record(clock: Any, _now: float) -> None:
        clock.recorded = True

    run = calls.recording(record)
    for seconds, spent, count in ((0.1, 0.01, 1), (0.3, 0.02, 4), (0.2, 0.15, 9)):
        owner = timing.Owner("GET", "/x", statements=count, statement_seconds=spent)
        clock = SimpleNamespace(recorded=False, begun=5.0, owner=owner)
        run(clock, 5.0 + seconds)
        run(clock, 9.0)  # its end is told again and counts no more
    assert list(calls.slowest) == ["GET /x"]
    slowest = calls.slowest["GET /x"]
    assert (round(slowest.seconds, 3), slowest.database, slowest.statements) == (0.3, 0.02, 4)


def test_only_the_builds_in_the_passes_of_the_reader_count() -> None:
    builds = where.Builds()
    ran: list[int] = []

    async def build(number: int) -> None:
        ran.append(number)
        if number < 0:
            raise ValueError("invented")

    def pass_(job: str, *numbers: int) -> None:
        async def every() -> None:
            await asyncio.gather(*(builds.building(build)(number) for number in numbers))

        try:
            with timing.attributed(job), builds.of_pass(job):
                asyncio.run(every())
        finally:
            builds.passed(job, 0.5)

    assert figures.built(builds) == {}
    pass_("pulls.read", 1, 2)
    pass_("pulls.ready", 3)
    with pytest.raises(ValueError, match="invented"):
        pass_("pulls.read", -1)
    asyncio.run(cast(Any, builds.building(build)(4)))
    assert ran == [1, 2, 3, -1, 4]
    assert (builds.passes, len(builds.seconds)) == ([(0.5, 2), (0.5, 1)], 3)
    builds.passes = [(4.1, 48), (0.5, 50)]
    found = figures.built(builds)
    assert (found["longest_pass_builds"], found["builds_per_pass"]["max"], found["build_ms"]["count"]) == (48, 50, 3)


def test_the_builds_of_the_longest_pass_are_those_of_the_pass_the_driver_judges() -> None:
    """Red before: the builds had a clock of their own, so a pass that was long outside of it was shown with the builds
    of another one."""
    driver = Driver(VirtualClock())
    builds = HubProcess(driver.clock, GitHub(driver.clock, TREE), driver).builds
    # the seconds before and within the part the builds are counted in, and their number
    passes = [(0.2, 0.0, 1), (0.0, 0.05, 2)]

    def pass_(job: Job) -> None:
        before, within, count = passes.pop(0)
        time.sleep(before)
        with builds.of_pass(job.name):
            time.sleep(within)
            builds.seconds += [0.01] * count

    driver.start_jobs([Job(where.READER, 10.0, lambda _context: None)], pass_, {})
    driver.run(600, lambda: not passes)
    driver.stop_jobs()
    assert [seconds for seconds, _count in builds.passes] == driver.passes[where.READER].seconds
    assert [count for _seconds, count in builds.passes] == [1, 2]
    assert figures.built(builds)["longest_pass_builds"] == 1


def test_the_maximum_of_a_call_and_a_statement_is_the_one_the_repository_keeps(monkeypatch: pytest.MonkeyPatch) -> None:
    assert invariants.CALL_MS == maximum.DEFAULT_MS == 500
    assert invariants.EXEMPT == {}
    monkeypatch.setattr(invariants, "EXEMPT", {"GET /x": 50, "job x 01ab": 40})
    timed = _asked_for(60.0)
    load = {"statements_ms": {"job x 01ab": timed}, "routes_ms": {"GET /x": timed, "GET /y": timed}, "job_pass_ms": {}}
    assert invariants.slow(load) == [
        "statement over 40 ms: job x 01ab: 60 ms by the hub's timer, unknown at the server (0 times): SELECT ?",
        "route over 50 ms: GET /x: 60 ms (0 calls)",
    ]


def test_a_time_just_over_its_maximum_is_not_rounded_down_to_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the figures were rounded to a tenth of a millisecond first, so a time 0.04 ms over the maximum passed
    as the maximum itself."""
    timings = timing.Timings()
    timings.request("GET", "/x", "plain", 0.50004)
    shape = timing.shape_of("SELECT a FROM b")
    timings.statement("job x", shape, 0.50004)
    for place in range(9):  # longer ones hide none
        timings.statement(f"job {place}", shape, 0.6)
    monkeypatch.setattr(timing, "TIMINGS", timings)
    driver = Driver(VirtualClock())
    driver.passes["trial.job"] = Passes([60.00004], interval=60.0)
    process = SimpleNamespace(
        audit_lock=SimpleNamespace(seconds={}),
        notes=SimpleNamespace(slow=[]),
        hub=SimpleNamespace(app=SimpleNamespace(router=SimpleNamespace(routes=[]))),
        calls=where.Calls(),
        builds=where.Builds(),
        slow_statements=lambda: [],  # none of them was seen, so the hub's timer judges each
    )
    crew = SimpleNamespace(works={}, github=_world()[1])
    found = figures.load(driver, cast(Any, process), cast(Any, crew))
    assert (found["routes_ms"]["GET /x"]["max"], found["job_pass_ms"]["trial.job"]["max"]) == (500.0, 60_000.0)
    *statements, call, pass_ = invariants.slow(found)
    assert len(statements) == 10
    timer = "500.04 ms by the hub's timer, unknown at the server (1 times)"
    assert f"statement over 500 ms: job x {shape.digest}: {timer}: SELECT a FROM b" in statements
    assert [call, pass_] == [
        "route over 500 ms: GET /x: 500.04 ms (1 calls)",
        "a pass longer than its interval: trial.job: 60000.04 of 60000.0 ms",
    ]


def test_the_result_says_where_the_time_of_what_was_slow_went(monkeypatch: pytest.MonkeyPatch) -> None:
    timings = timing.Timings()
    timings.request("GET", "/x", "plain", 0.6114)
    timings.request("GET", "/y", "plain", 0.05)
    read, commit = timing.shape_of("SELECT a FROM b"), timing.command_shape("COMMIT")
    reset = timing.shape_of("RESET ALL; SET ROLE NONE")
    for shape, seconds in ((read, 0.6067), (read, 0.55), (read, 0.01), (commit, 0.52), (reset, 0.51)):
        timings.statement("job pulls.read", shape, seconds)
    monkeypatch.setattr(timing, "TIMINGS", timings)
    driver = Driver(VirtualClock())
    driver.passes["pulls.read"] = Passes([0.5, 4.1], interval=1.0)
    builds, calls = where.Builds(), where.Calls()
    builds.passes, builds.seconds = [(0.5, 2), (4.1, 48)], [0.08] * 50
    calls.slowest = {"GET /x": where.Call(0.6114, 0.0031, 4), "GET /y": where.Call(0.05, 0.001, 1)}
    name = f"job pulls.read {read.digest}"
    slow = [
        where.Judged(name, read.text, 606.7, 12.0),
        where.Judged(name, read.text, 550.0, 530.0),
        where.Judged(f"job pulls.read {commit.digest}", "COMMIT", 520.0, 10.0),
        where.Judged(f"job pulls.read {reset.digest}", reset.text, 510.0, None),
    ]
    process = SimpleNamespace(
        audit_lock=SimpleNamespace(seconds={}),
        notes=SimpleNamespace(slow=[]),
        hub=SimpleNamespace(app=SimpleNamespace(router=SimpleNamespace(routes=[]))),
        calls=calls,
        builds=builds,
        slow_statements=lambda: slow,
    )
    crew = SimpleNamespace(works={}, github=_world()[1])
    found = figures.load(driver, cast(Any, process), cast(Any, crew))
    counts = {"by_timer": 4, "server": 1, "unknown": 1, "BEGIN": 0, "COMMIT": 1, "RESET": 1}
    assert found["slow_statements"] == counts
    first = f"606.7 by the hub's timer, at most 12.0 at the server: {name}: SELECT a FROM b"
    assert found["slow_statements_each"][0] == first
    judged = sorted(line.split(": ")[2] for line in invariants.slow(found)[:2])
    assert judged == [
        "510 ms by the hub's timer, unknown at the server (1 times)",
        "530 ms at the server (1 times), 606.7 ms by the hub's timer",
    ]
    assert figures.whereabouts(found) == [
        "longest statements: 4 over 500 ms by the hub's timer (BEGIN 0, COMMIT 1, RESET 1), 1 at the server,"
        " 1 unknown there",
        "longest call of GET /x: 611.4 ms, 3.1 ms of it in 4 statements",
        "longest pass of pulls.read: 4100 ms with 48 builds; builds per pass"
        " {'count': 2, 'median': 2, 'p90': 48, 'max': 48}, ms per build"
        " {'count': 50, 'median': 80.0, 'p90': 80.0, 'max': 80.0}",
    ]
    assert figures.whereabouts(_result()["load"]) == []


def test_the_server_of_a_trial_begins_each_line_of_its_log_with_the_time_and_the_connection() -> None:
    setup = (Path(__file__).resolve().parents[3] / "scripts/coordinator_trial_setup.sh").read_text(encoding="utf-8")
    assert "-c log_line_prefix='%n %p '" in setup
    assert f"-l {where.SERVER_LOG} " in setup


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
    noted.NOTED._tasks.clear()
    noted.NOTED._called = False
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
    """Red before when an earlier test of the process had stopped a hub: `restarts.STATE` refers to its context from
    then on, and so do the contexts its areas are bound to, which a trial empties before each start (`_start`), and the
    job `subscriptions.sum_usage_days`, which takes another context for a new hub. They are emptied here for that and
    are no exception: a holder in one of them is still named."""
    found = {f"{one.__name__}._context": vars(one).get("_context") for one in modules()}
    bound = {name: one for name, one in found.items() if isinstance(one, dict)}  # a function may have that name too
    assert {"agent_hub.device.signals._context", "agent_hub.scheduler.signals._context"} <= bound.keys()
    [days] = [job.run for job in subscription_jobs.JOBS if isinstance(job.run, subscription_jobs.DaySums)]
    try:
        restarts.STATE.stopping = queue.SimpleQueue()
        days.started = queue.SimpleQueue()
        for context in bound.values():
            context["hub"] = queue.SimpleQueue()  # in place of the context an earlier test may have left
        assert unheld() == sorted(["agent_hub.health.restarts.STATE", "agent_hub.subscriptions.jobs.JOBS", *bound])
    finally:
        restarts.STATE.reset()
        days.started = None
        for context in bound.values():
            context.clear()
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


LOCAL = "host=127.0.0.1 port=55432 user=trial dbname=postgres"


def test_the_throwaway_server_of_the_machine_is_accepted() -> None:
    local_server({TEST_POSTGRES: LOCAL})
    local_server({TEST_POSTGRES: "postgresql://trial@127.0.0.1:55432/postgres"})


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {TEST_POSTGRES: ""},
        {TEST_POSTGRES: "no connection string"},
        {TEST_POSTGRES: LOCAL.replace("127.0.0.1", "db.example.org")},
        {TEST_POSTGRES: LOCAL.replace("127.0.0.1", "127.0.0.1,db.example.org")},
        {TEST_POSTGRES: LOCAL.replace("55432", "5432")},
        {TEST_POSTGRES: LOCAL.replace("port=55432 ", "")},
        {TEST_POSTGRES: f"{LOCAL} hostaddr=192.0.2.1"},
        {TEST_POSTGRES: f"{LOCAL} service=other"},
        {TEST_POSTGRES: f"{LOCAL} options=-cx=y"},
        *({TEST_POSTGRES: LOCAL, name: "x"} for name in trial_process.OVERRIDES),
    ],
)
def test_every_other_server_is_refused(environ: dict[str, str]) -> None:
    with pytest.raises(NotLocal):
        local_server(environ)


def test_a_trial_refuses_another_server_before_it_connects(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: it made roles and databases on whatever server the environment named."""
    asked: list[object] = []
    monkeypatch.setenv(TEST_POSTGRES, LOCAL.replace("127.0.0.1", "db.example.org"))
    monkeypatch.setattr(trial_process, "own_database", lambda **options: asked.append(options))
    with pytest.raises(NotLocal):
        _Process(Driver(VirtualClock())).open()
    assert asked == []


def test_only_a_slow_statement_of_the_hub_under_trial_counts_as_one() -> None:
    """Red before: each warning of the hub's timing counted, also of a whole request and from the setup."""
    process = _Process(Driver(VirtualClock()))
    notes, before = process.notes, timing.TIMINGS

    def warn(line: str) -> None:
        notes.emit(logging.LogRecord(timing.LOGGER, logging.WARNING, "", 1, line, None, None))

    warn("hub.statement owner=setup ms=200.0")
    assert len(notes.slow) == 1
    try:
        process._measured()
        assert notes.slow == []
        assert timing.TIMINGS is not before
        warn("hub.slow route=/x ms=1200.0")
        assert notes.slow == []
        warn("hub.statement owner=x ms=101.0")
        assert notes.slow == ["hub.statement owner=x ms=101.0"]
    finally:
        process._patch.undo()
    assert timing.TIMINGS is before


def test_only_a_write_of_a_working_mode_says_that_the_hub_wrote_one() -> None:
    process = _Process(Driver(VirtualClock()))
    for query, wrote in (
        ("SELECT driver_state FROM hub.task_mode FOR UPDATE", False),
        ("UPDATE hub.task SET state = %s", False),
        ("UPDATE hub.task_mode SET driver_state = %s", True),
    ):
        process._done(query, 0.0)
        assert (process.wrote(), process.wrote()) == (wrote, False)


def test_an_end_that_fails_keeps_no_other_one_from_its_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the first failure left the database, the log handler and every patch of the hub in place."""
    process, before = _Process(Driver(VirtualClock())), timing.TIMINGS
    ended: list[str] = []

    def fails() -> None:
        raise ValueError("invented")

    def stops() -> None:
        raise RuntimeError("invented")

    process._patch.setattr(timing, "TIMINGS", timing.Timings())
    process.clock.moved = lambda _now: None
    process._ends = [lambda: ended.append("first"), fails, lambda: ended.append("last")]
    monkeypatch.setattr(process.driver, "close", fails)
    monkeypatch.setattr(process, "_stop", stops)
    with pytest.raises(ExceptionGroup) as raised:
        process.close()
    assert [type(error) for error in raised.value.exceptions] == [ValueError, RuntimeError, ValueError]
    assert (ended, cast(Any, process.clock).moved, timing.TIMINGS is before) == (["last", "first"], None, True)
    _Process(Driver(VirtualClock())).close()  # nothing fails: nothing is raised


def test_the_hub_that_dies_starts_again_with_nothing_in_memory_and_the_trial_goes_on() -> None:
    noted.NOTED._called = False
    coordinator_jobs._stepped.clear()
    crew, work, repo = _led(machine.CHECKS_PENDING)
    _tests_run(repo).status = "in_progress"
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
