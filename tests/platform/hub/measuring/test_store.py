"""The rows of the measuring runs with a real PostgreSQL (`agent_hub.measuring.store`, ADR-2852)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.measuring import rules, store

NOW = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
HEAD = "a" * 40
ORG, PERSON, DEVICE, OTHER = (UUID(uuid7()) for _ in range(4))
TASKS, PULLS = ("test-results", "hub/tasks"), ("test-results", "hub/pulls")
ME, ORGS = ("response-times", "GET /v1/me"), ("response-times", "GET /v1/orgs")
PLAN = [
    store.Planned(rules.TEST, 4, 200, (TASKS,)),
    store.Planned(rules.TEST, 2, 900, (PULLS,)),
    store.Planned(rules.TIME, 1, 60, (ME, ORGS)),
]


@pytest.fixture
def repo(writer: psycopg.Connection[Any]) -> UUID:
    repo_id = UUID(uuid7())
    writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'invented-org/core', %s)",
        (repo_id, ORG, NOW),
    )
    return repo_id


def begin(writer: psycopg.Connection[Any], repo: UUID, **cause: Any) -> store.Started:
    return store.start(writer, org_id=ORG, repo_id=repo, head=HEAD, now=NOW, **(cause or {"person": PERSON}))


def take(writer: psycopg.Connection[Any]) -> store.Job:
    """The next waiting job, placed on `DEVICE`."""
    job = store.waiting(writer, 1)[0]
    assert store.place(writer, job.id, DEVICE, NOW)
    return job


def state(writer: psycopg.Connection[Any], run_id: UUID) -> Any:
    return writer.execute("SELECT state, reason FROM hub.measuring_run WHERE id = %s", (run_id,)).fetchone()


def report(row: tuple[str, str], verdict: str = "pass") -> store.Report:
    return store.Report(*row, f"line of {row[1]}", verdict)


def measuring(writer: psycopg.Connection[Any], repo: UUID) -> tuple[UUID, dict[str, store.Job]]:
    """A run whose lists are read and whose three jobs are placed, by the seconds the lists name."""
    run_id = begin(writer, repo).run_id
    assert store.listed(writer, take(writer).id, DEVICE, PLAN, NOW)
    return run_id, {name: take(writer) for name in ("pulls", "tasks", "times")}


def test_a_run_goes_from_its_start_to_its_pull_request(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    assert [jobs[name].cores for name in ("pulls", "tasks", "times")] == [2, 4, 1]  # the longest first
    for job, rows in (("pulls", [report(PULLS, "fail")]), ("tasks", [report(TASKS)]), ("times", [report(ME)])):
        assert store.reported(writer, jobs[job].id, DEVICE, rows, NOW)
        assert state(writer, run_id) == ("measuring", None)
        assert store.ended(writer, jobs[job].id, DEVICE, NOW)
    assert state(writer, run_id) == ("entering", None)
    enter = take(writer)
    assert enter.kind == rules.ENTER
    assert store.ended(writer, enter.id, DEVICE, NOW)
    assert state(writer, run_id) == ("publishing", None)
    assert store.published(writer, run_id, "b" * 40, 7, NOW)
    assert state(writer, run_id) == ("done", None)
    assert not store.published(writer, run_id, "c" * 40, 8, NOW)
    kept = writer.execute("SELECT entry, report, verdict FROM hub.measuring_row ORDER BY entry").fetchall()
    assert kept == [
        ("GET /v1/me", "line of GET /v1/me", "pass"),
        ("GET /v1/orgs", None, None),  # its VM ended without it: not finished
        ("hub/pulls", "line of hub/pulls", "fail"),
        ("hub/tasks", "line of hub/tasks", "pass"),
    ]


def test_a_second_start_joins_the_run_under_way(writer: psycopg.Connection[Any], repo: UUID) -> None:
    first = begin(writer, repo)
    assert not first.joined
    assert begin(writer, repo) == store.Started(first.run_id, joined=True)
    assert store.stop(writer, first.run_id, PERSON, NOW)
    assert not begin(writer, repo).joined


def test_a_night_has_one_run_whatever_became_of_it(writer: psycopg.Connection[Any], repo: UUID) -> None:
    night = date(2026, 12, 27)
    first = begin(writer, repo, night=night)
    assert store.stop(writer, first.run_id, PERSON, NOW)
    assert begin(writer, repo, night=night) == store.Started(first.run_id, joined=True)
    assert not begin(writer, repo, night=date(2026, 12, 28)).joined


def test_a_lost_vm_keeps_its_finished_rows_and_is_repeated_once(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    times = jobs["times"].id
    assert store.reported(writer, times, DEVICE, [report(ME)], NOW)
    assert store.lost(writer, times, DEVICE, "vm_lost", NOW)
    assert not store.lost(writer, times, DEVICE, "vm_lost", NOW)  # the same report again
    [again] = store.waiting(writer, 5)
    assert (again.id, again.attempts) == (times, 1)
    assert store.place(writer, times, OTHER, NOW)
    assert not store.reported(writer, times, DEVICE, [report(ORGS)], NOW)  # the first device, too late
    assert store.reported(writer, times, OTHER, [report(ME, "fail")], NOW)  # a finished row is never replaced
    assert store.lost(writer, times, OTHER, "vm_lost", NOW)
    assert store.waiting(writer, 5) == []
    for name in ("pulls", "tasks"):
        assert store.ended(writer, jobs[name].id, DEVICE, NOW)
    assert state(writer, run_id) == ("entering", None)
    rows = writer.execute("SELECT entry, verdict FROM hub.measuring_row WHERE report IS NOT NULL").fetchall()
    assert rows == [("GET /v1/me", "pass")]


def test_a_run_without_a_result_fails(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    for job in jobs.values():
        assert store.ended(writer, job.id, DEVICE, NOW)
    assert state(writer, run_id) == ("failed", "nothing_measured")
    assert not begin(writer, repo).joined


def test_a_stopped_run_takes_nothing_any_more(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    waits = jobs["times"].id
    assert store.lost(writer, waits, DEVICE, "vm_lost", NOW)
    assert store.stop(writer, run_id, PERSON, NOW)
    assert not store.stop(writer, run_id, PERSON, NOW)
    assert store.waiting(writer, 5) == []
    assert not store.place(writer, waits, DEVICE, NOW)
    tasks = jobs["tasks"].id
    assert not store.reported(writer, tasks, DEVICE, [report(TASKS)], NOW)
    assert not store.ended(writer, tasks, DEVICE, NOW)
    assert not store.lost(writer, tasks, DEVICE, "vm_lost", NOW)
    assert not store.listed(writer, tasks, DEVICE, PLAN, NOW)
    assert state(writer, run_id) == ("stopped", None)


def test_a_report_of_another_device_or_job_changes_nothing(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    job = take(writer)
    assert not store.place(writer, job.id, OTHER, NOW)
    assert not store.listed(writer, job.id, OTHER, PLAN, NOW)
    assert not store.ended(writer, job.id, OTHER, NOW)
    assert not store.ended(writer, UUID(uuid7()), DEVICE, NOW)
    assert state(writer, run_id) == ("listing", None)


def test_the_device_of_a_lost_vm_is_kept_in_the_history(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The repetition overwrites the device and the time of the first VM; the trigger keeps them (E-66)."""
    _run_id, jobs = measuring(writer, repo)
    assert store.lost(writer, jobs["tasks"].id, DEVICE, "vm_lost", NOW)
    kept = writer.execute(
        "SELECT old_values ->> 'device_id' FROM hub.row_history WHERE table_name = 'measuring_job' AND op = 'update'"
        " AND row_key ->> 'id' = %s AND old_values ->> 'state' = 'placed'",
        (str(jobs["tasks"].id),),
    ).fetchall()
    assert kept == [(str(DEVICE),)]


def test_a_whole_night_of_one_repository_is_planned(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The size of the largest repository of today, doubled; a statement over 100 ms fails every hub test."""
    begin(writer, repo)
    tests = [store.Planned(rules.TEST, 4, number, (("test-results", f"run {number}"),)) for number in range(500)]
    times = [("response-times", f"GET /v1/{number}") for number in range(1500)]
    plan = [*tests, store.Planned(rules.TIME, 1, 1000, tuple(times))]
    assert store.listed(writer, take(writer).id, DEVICE, plan, NOW)
    job = take(writer)
    assert store.reported(writer, job.id, DEVICE, [report(row) for row in times], NOW)
    count = writer.execute("SELECT count(*) FROM hub.measuring_row WHERE report IS NOT NULL").fetchone()
    assert count == (1500,)
