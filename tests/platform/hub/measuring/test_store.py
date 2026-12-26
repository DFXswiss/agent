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


def listed(writer: psycopg.Connection[Any], name: str) -> UUID:
    repo_id = UUID(uuid7())
    writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        (repo_id, ORG, name, NOW),
    )
    return repo_id


@pytest.fixture
def repo(writer: psycopg.Connection[Any]) -> UUID:
    return listed(writer, "invented-org/core")


def begin(writer: psycopg.Connection[Any], repo: UUID, **cause: Any) -> store.Started:
    return store.start(writer, org_id=ORG, repo_id=repo, head=HEAD, now=NOW, **(cause or {"person": PERSON}))


def stop(writer: psycopg.Connection[Any], run_id: UUID) -> bool:
    return store.stop(writer, run_id, PERSON, NOW, org_id=ORG)


def take(writer: psycopg.Connection[Any], device: UUID = DEVICE) -> store.Placement:
    """The next waiting job, placed on the device."""
    placed = store.place(writer, store.waiting(writer, 1)[0].id, device, NOW)
    assert placed is not None
    return placed


def state(writer: psycopg.Connection[Any], run_id: UUID) -> Any:
    return writer.execute("SELECT state, reason FROM hub.measuring_run WHERE id = %s", (run_id,)).fetchone()


def report(row: tuple[str, str], verdict: str = "pass") -> store.Report:
    return store.Report(*row, f"line of {row[1]}", verdict)


def measuring(writer: psycopg.Connection[Any], repo: UUID) -> tuple[UUID, dict[str, store.Placement]]:
    """A run whose three VMs are planned and placed, the longest first."""
    run_id = begin(writer, repo).run_id
    assert store.planned(writer, run_id, PLAN, NOW)
    return run_id, {name: take(writer) for name in ("pulls", "tasks", "times")}


def entering(writer: psycopg.Connection[Any], repo: UUID) -> UUID:
    """A run with one result whose VMs are done, so its results wait to be entered."""
    run_id, jobs = measuring(writer, repo)
    assert store.reported(writer, jobs["tasks"], [report(TASKS)], NOW)
    for placement in jobs.values():
        assert store.ended(writer, placement, NOW)
    return run_id


def test_a_run_goes_from_its_start_to_its_pull_request(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    assert state(writer, run_id) == ("listing", None)
    assert store.planned(writer, run_id, PLAN, NOW)
    assert not store.planned(writer, run_id, PLAN, NOW)  # it has its plan
    assert [job.cores for job in store.waiting(writer, 5)] == [2, 4, 1]  # the longest first
    jobs = {name: take(writer) for name in ("pulls", "tasks", "times")}
    for job, rows in (("pulls", [report(PULLS, "fail")]), ("tasks", [report(TASKS)]), ("times", [report(ME)])):
        assert store.reported(writer, jobs[job], rows, NOW)
        assert state(writer, run_id) == ("measuring", None)
        assert store.ended(writer, jobs[job], NOW)
    assert state(writer, run_id) == ("entering", None)
    assert [job.kind for job in store.waiting(writer, 5)] == [rules.ENTER]
    assert store.ended(writer, take(writer), NOW)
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
    assert stop(writer, first.run_id)
    assert not begin(writer, repo).joined


def test_a_night_has_one_run_whatever_became_of_it(writer: psycopg.Connection[Any], repo: UUID) -> None:
    night = date(2026, 12, 27)
    first = begin(writer, repo, night=night)
    assert stop(writer, first.run_id)
    assert begin(writer, repo, night=night) == store.Started(first.run_id, joined=True)
    assert not begin(writer, repo, night=date(2026, 12, 28)).joined


def test_a_run_without_a_row_to_measure_fails(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    assert store.planned(writer, run_id, [], NOW)
    assert state(writer, run_id) == ("failed", "lists_empty")


def test_a_lost_vm_keeps_its_finished_rows_and_only_the_others_are_repeated(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    run_id, jobs = measuring(writer, repo)
    first = jobs["times"]
    assert store.open_rows(writer, first.job_id) == [ME, ORGS]
    assert store.reported(writer, first, [report(ME)], NOW)
    assert store.lost(writer, first, "vm_lost", NOW)
    assert not store.lost(writer, first, "vm_lost", NOW)  # the same report again
    [again] = store.waiting(writer, 5)
    assert (again.id, again.attempts) == (first.job_id, 1)
    assert store.open_rows(writer, first.job_id) == [ORGS]
    second = take(writer, OTHER)
    assert store.reported(writer, second, [report(ME, "fail")], NOW)  # a finished row is never replaced
    assert store.lost(writer, second, "vm_lost", NOW)
    assert store.waiting(writer, 5) == []
    for name in ("pulls", "tasks"):
        assert store.ended(writer, jobs[name], NOW)
    assert state(writer, run_id) == ("entering", None)
    rows = writer.execute("SELECT entry, verdict FROM hub.measuring_row WHERE report IS NOT NULL").fetchall()
    assert rows == [("GET /v1/me", "pass")]


def test_a_late_message_of_the_first_vm_on_the_same_device_changes_nothing(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    """The repetition may go to the device that lost the first VM, so the device alone does not tell them apart."""
    _run_id, jobs = measuring(writer, repo)
    first = jobs["times"]
    assert store.lost(writer, first, "vm_lost", NOW)
    second = take(writer)
    assert (second.job_id, second.device_id, second.number) == (first.job_id, first.device_id, 2)
    assert not store.reported(writer, first, [report(ORGS)], NOW)
    assert not store.ended(writer, first, NOW)
    assert not store.lost(writer, first, "vm_lost", NOW)
    assert store.open_rows(writer, first.job_id) == [ME, ORGS]
    assert store.reported(writer, second, [report(ORGS)], NOW)


def test_a_vm_lost_after_its_last_row_is_done(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    assert store.reported(writer, jobs["times"], [report(ME), report(ORGS)], NOW)
    assert store.lost(writer, jobs["times"], "vm_lost", NOW)
    assert store.waiting(writer, 5) == []
    for name in ("pulls", "tasks"):
        assert store.ended(writer, jobs[name], NOW)
    assert state(writer, run_id) == ("entering", None)


def test_a_lost_vm_that_enters_the_results_is_repeated_once(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = entering(writer, repo)
    assert store.lost(writer, take(writer), "vm_lost", NOW)
    assert state(writer, run_id) == ("entering", None)
    assert store.lost(writer, take(writer), "vm_lost", NOW)
    assert state(writer, run_id) == ("failed", "enter_unfinished")


def test_results_are_entered_before_the_tests_of_another_run(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = entering(writer, repo)
    other = begin(writer, listed(writer, "invented-org/other")).run_id
    assert store.planned(writer, other, PLAN, NOW)
    waits = store.waiting(writer, 5)
    assert [(job.run_id, job.kind) for job in waits[:2]] == [(run_id, rules.ENTER), (other, rules.TEST)]
    assert len(waits) == 4


def test_a_run_whose_pull_request_cannot_be_written_fails(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = entering(writer, repo)
    assert not store.unpublished(writer, run_id, "refused", NOW)  # it is not that far
    assert store.ended(writer, take(writer), NOW)
    assert store.unpublished(writer, run_id, "refused", NOW)
    assert state(writer, run_id) == ("failed", "refused")
    assert not begin(writer, repo).joined


def test_a_run_without_a_result_fails(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    for placement in jobs.values():
        assert store.ended(writer, placement, NOW)
    assert state(writer, run_id) == ("failed", "nothing_measured")
    assert not begin(writer, repo).joined


def test_a_stopped_run_takes_nothing_any_more(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    waits = jobs["times"]
    assert store.lost(writer, waits, "vm_lost", NOW)
    assert not store.stop(writer, run_id, PERSON, NOW, org_id=OTHER)  # a run of another organization
    assert stop(writer, run_id)
    assert not stop(writer, run_id)
    assert store.waiting(writer, 5) == []
    assert store.place(writer, waits.job_id, DEVICE, NOW) is None
    tasks = jobs["tasks"]
    assert not store.reported(writer, tasks, [report(TASKS)], NOW)
    assert not store.ended(writer, tasks, NOW)
    assert not store.lost(writer, tasks, "vm_lost", NOW)
    assert not store.planned(writer, run_id, PLAN, NOW)
    assert state(writer, run_id) == ("stopped", None)


def test_a_report_of_another_device_or_job_changes_nothing(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    job = jobs["tasks"]
    assert store.place(writer, job.job_id, OTHER, NOW) is None
    foreign = store.Placement(job.job_id, OTHER, job.number)
    assert not store.reported(writer, foreign, [report(TASKS)], NOW)
    assert not store.ended(writer, foreign, NOW)
    assert not store.ended(writer, store.Placement(UUID(uuid7()), DEVICE, 1), NOW)
    assert store.open_rows(writer, job.job_id) == [TASKS]
    assert state(writer, run_id) == ("measuring", None)


def test_the_device_of_a_lost_vm_is_kept_in_the_history(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The repetition overwrites the device and the time of the first VM; the trigger keeps them (E-66)."""
    _run_id, jobs = measuring(writer, repo)
    assert store.lost(writer, jobs["tasks"], "vm_lost", NOW)
    kept = writer.execute(
        "SELECT old_values ->> 'device_id' FROM hub.row_history WHERE table_name = 'measuring_job' AND op = 'update'"
        " AND row_key ->> 'id' = %s AND old_values ->> 'state' = 'placed'",
        (str(jobs["tasks"].job_id),),
    ).fetchall()
    assert kept == [(str(DEVICE),)]


def test_a_whole_night_of_one_repository_is_planned(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The size of the largest repository of today, doubled; a statement over 100 ms fails every hub test."""
    tests = [store.Planned(rules.TEST, 4, number, (("test-results", f"run {number}"),)) for number in range(500)]
    times = [("response-times", f"GET /v1/{number}") for number in range(1500)]
    plan = [*tests, store.Planned(rules.TIME, 1, 1000, tuple(times))]
    assert store.planned(writer, begin(writer, repo).run_id, plan, NOW)
    assert store.reported(writer, take(writer), [report(row) for row in times], NOW)
    count = writer.execute("SELECT count(*) FROM hub.measuring_row WHERE report IS NOT NULL").fetchone()
    assert count == (1500,)
