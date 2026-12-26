"""The rows of the measuring runs with a real PostgreSQL (`agent_hub.measuring.store`, ADR-2852)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.measuring import rules, store

NOW = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
HEAD, PLANNED_HEAD = "a" * 40, "d" * 40
ORG, PERSON, DEVICE, OTHER = (UUID(uuid7()) for _ in range(4))
TASKS, PULLS = ("test-results", "hub/tasks"), ("test-results", "hub/pulls")
ME, ORGS = ("response-times", "GET /v1/me"), ("response-times", "GET /v1/orgs")
PLAN = [
    store.Planned(rules.TEST, 4, 200, (TASKS,)),
    store.Planned(rules.TEST, 2, 900, (PULLS,)),
    store.Planned(rules.TIME, 1, 60, (ME, ORGS)),
]
FILES = {"test-results": "test,last_run\n", "response-times": "endpoint,duration_ms\n"}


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


def plan(writer: psycopg.Connection[Any], run_id: UUID, jobs: list[store.Planned] = PLAN) -> bool:
    return store.planned(writer, run_id, PLANNED_HEAD, jobs, NOW)


def stop(writer: psycopg.Connection[Any], run_id: UUID) -> list[UUID] | None:
    return store.stop(writer, run_id, PERSON, NOW, org_id=ORG)


def take(writer: psycopg.Connection[Any], device: UUID = DEVICE) -> store.Placement:
    """The next waiting job, placed on the device."""
    placed = store.place(writer, store.waiting(writer, 1)[0].id, device, NOW)
    assert placed is not None
    return placed


def state(writer: psycopg.Connection[Any], run_id: UUID) -> Any:
    """The state of the run once the hub's job moved it on."""
    store.settle(writer, NOW)
    return writer.execute("SELECT state, reason FROM hub.measuring_run WHERE id = %s", (run_id,)).fetchone()


def job(writer: psycopg.Connection[Any], job_id: UUID, columns: str) -> Any:
    return writer.execute(f"SELECT {columns} FROM hub.measuring_job WHERE id = %s", (job_id,)).fetchone()


def reports(writer: psycopg.Connection[Any]) -> list[Any]:
    return writer.execute(
        "SELECT entry, verdict FROM hub.measuring_row WHERE report IS NOT NULL ORDER BY entry"
    ).fetchall()


def report(row: tuple[str, str], verdict: str = "pass") -> store.Report:
    return store.Report(*row, f"line of {row[1]}", verdict)


def measuring(writer: psycopg.Connection[Any], repo: UUID) -> tuple[UUID, dict[str, store.Placement]]:
    """A run whose three VMs are planned and placed, the longest first."""
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    return run_id, {name: take(writer) for name in ("pulls", "tasks", "times")}


def entering(writer: psycopg.Connection[Any], repo: UUID) -> UUID:
    """A run with one result whose VMs are done, so its results wait to be entered."""
    run_id, jobs = measuring(writer, repo)
    for name, placement in jobs.items():
        assert store.finished(writer, placement, [report(TASKS)] if name == "tasks" else [], NOW)
    assert state(writer, run_id) == ("entering", None)
    return run_id


def test_a_run_goes_from_its_start_to_its_pull_request(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    assert state(writer, run_id) == ("listing", None)
    assert plan(writer, run_id)
    assert not plan(writer, run_id)  # it has its plan
    head = writer.execute("SELECT head FROM hub.measuring_run WHERE id = %s", (run_id,)).fetchone()
    assert head == (PLANNED_HEAD,)  # the commit its lists belong to
    assert [found.cores for found in store.waiting(writer, 5)] == [2, 4, 1]  # the longest first
    jobs = {name: take(writer) for name in ("pulls", "tasks", "times")}
    for name, rows in (("pulls", [report(PULLS, "fail")]), ("tasks", [report(TASKS)]), ("times", [report(ME)])):
        assert state(writer, run_id) == ("measuring", None)
        assert store.finished(writer, jobs[name], rows, NOW)
    assert state(writer, run_id) == ("entering", None)
    assert [found.kind for found in store.waiting(writer, 5)] == [rules.ENTER]
    assert store.results(writer, run_id) == [
        ("response-times", "line of GET /v1/me"),
        ("test-results", "line of hub/pulls"),
        ("test-results", "line of hub/tasks"),
    ]
    assert store.finished(writer, take(writer), [], NOW, files=FILES)
    assert state(writer, run_id) == ("publishing", None)
    kept = writer.execute("SELECT list, csv FROM hub.measuring_file WHERE run_id = %s", (run_id,)).fetchall()
    assert dict(kept) == FILES
    assert store.published(writer, run_id, "b" * 40, 7, NOW)
    assert state(writer, run_id) == ("done", None)
    assert not store.published(writer, run_id, "c" * 40, 8, NOW)
    # GET /v1/orgs is missing: its VM ended without it, so it was not finished
    assert reports(writer) == [("GET /v1/me", "pass"), ("hub/pulls", "fail"), ("hub/tasks", "pass")]


def test_a_second_start_joins_the_run_under_way(writer: psycopg.Connection[Any], repo: UUID) -> None:
    first = begin(writer, repo)
    assert not first.joined
    assert begin(writer, repo) == store.Started(first.run_id, joined=True)
    assert stop(writer, first.run_id) == []
    assert not begin(writer, repo).joined


def test_a_night_has_one_run_whatever_became_of_it(writer: psycopg.Connection[Any], repo: UUID) -> None:
    night = date(2026, 12, 27)
    first = begin(writer, repo, night=night)
    assert stop(writer, first.run_id) == []
    assert begin(writer, repo, night=night) == store.Started(first.run_id, joined=True)
    assert not begin(writer, repo, night=date(2026, 12, 28)).joined


def test_a_run_without_a_row_to_measure_fails(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id, [])
    assert state(writer, run_id) == ("failed", "lists_empty")
    assert not store.unplanned(writer, run_id, "lists_not_read", NOW)


def test_a_lost_vm_keeps_its_finished_rows_and_only_the_others_are_repeated(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    run_id, jobs = measuring(writer, repo)
    first = jobs["times"]
    assert store.open_rows(writer, first.job_id) == [ME, ORGS]
    assert store.lost(writer, first, "vm_lost", NOW, [report(ME)])
    assert not store.lost(writer, first, "vm_lost", NOW)  # the same report again
    assert [again.id for again in store.waiting(writer, 5)] == [first.job_id]
    assert store.open_rows(writer, first.job_id) == [ORGS]
    second = take(writer, OTHER)
    assert store.lost(writer, second, "vm_lost", NOW, [report(ME, "fail")])  # a finished row is never replaced
    assert store.waiting(writer, 5) == []
    assert job(writer, first.job_id, "state, reason, losses") == ("unfinished", "vm_lost", 2)
    for name in ("pulls", "tasks"):
        assert store.finished(writer, jobs[name], [], NOW)
    assert state(writer, run_id) == ("entering", None)
    assert reports(writer) == [("GET /v1/me", "pass")]


def test_a_late_message_of_the_first_vm_on_the_same_device_changes_nothing(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    """The repetition may go to the device that lost the first VM, so the device alone does not tell them apart."""
    _run_id, jobs = measuring(writer, repo)
    first = jobs["times"]
    assert store.lost(writer, first, "vm_lost", NOW)
    second = take(writer)
    assert (second.job_id, second.device_id, second.number) == (first.job_id, first.device_id, 2)
    assert not store.claim(writer, first, UUID(uuid7()), NOW)
    assert not store.finished(writer, first, [report(ORGS)], NOW)
    assert not store.lost(writer, first, "vm_lost", NOW)
    assert not store.refused(writer, first, "no_room", NOW)
    assert store.open_rows(writer, first.job_id) == [ME, ORGS]
    assert store.finished(writer, second, [report(ORGS)], NOW)


def test_a_vm_lost_after_its_last_row_is_done(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    assert store.lost(writer, jobs["times"], "vm_lost", NOW, [report(ME), report(ORGS)])
    assert store.waiting(writer, 5) == []
    for name in ("pulls", "tasks"):
        assert store.finished(writer, jobs[name], [], NOW)
    assert state(writer, run_id) == ("entering", None)


@pytest.mark.parametrize("files", [None, {"test-results": ""}, {"test-results": "\0"}, {"test-results": "x" * 2**21}])
def test_the_entering_vm_without_usable_files_is_repeated_once(
    writer: psycopg.Connection[Any], repo: UUID, files: dict[str, str] | None
) -> None:
    run_id = entering(writer, repo)
    assert store.finished(writer, take(writer), [], NOW, files=files)
    assert state(writer, run_id) == ("entering", None)
    assert store.lost(writer, take(writer), "vm_lost", NOW)
    assert state(writer, run_id) == ("failed", "enter_unfinished")


def test_a_refused_vm_costs_no_repetition(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """Nothing ran, so however many devices refuse, the job still has its one repetition."""
    _run_id, jobs = measuring(writer, repo)
    placement = jobs["times"]
    for _ in range(3):
        assert store.claim(writer, placement, UUID(uuid7()), NOW)
        assert store.refused(writer, placement, "no_capacity", NOW)
        [again] = store.waiting(writer, 5)
        assert (again.refused, again.refused_at) == ((DEVICE,), NOW)
        placement = take(writer)
    assert job(writer, placement.job_id, "attempts, losses") == (4, 0)
    assert store.lost(writer, placement, "vm_lost", NOW)
    assert len(store.waiting(writer, 5)) == 1


def test_a_start_is_repeated_but_a_restarted_runner_lost_the_vm(writer: psycopg.Connection[Any], repo: UUID) -> None:
    _run_id, jobs = measuring(writer, repo)
    first, claim = jobs["times"], UUID(uuid7())
    assert store.claim(writer, first, claim, NOW)
    assert store.claim(writer, first, claim, NOW)  # its answer was lost
    assert not store.claim(writer, first, UUID(uuid7()), NOW)
    assert job(writer, first.job_id, "state, reason, losses, claim") == ("waiting", "runner_restarted", 1, None)


def test_reported_content_the_hub_cannot_keep_leaves_its_row_unfinished(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    """The job ends all the same: nothing a repository's script prints holds a job or its run."""
    _run_id, jobs = measuring(writer, repo)
    broken = [
        store.Report(*ME, "", "pass"),
        store.Report(*ME, "x" * 4097, "pass"),
        store.Report(*ME, "a\0b", "pass"),
        store.Report(*ME, "\ud800", "pass"),
        store.Report(*ME, "a line", "maybe"),
        store.Report("response-times", "\0", "a line", "pass"),
        store.Report("response-times", "GET /unknown", "a line", "pass"),
        report(ORGS),
        report(ORGS, "fail"),  # the same row twice: the first counts
    ]
    assert store.finished(writer, jobs["times"], broken, NOW)
    assert reports(writer) == [("GET /v1/orgs", "pass")]
    assert job(writer, jobs["times"].job_id, "state") == ("done",)


def test_a_job_without_room_ends_and_its_run_goes_on(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    assert store.finished(writer, take(writer), [report(PULLS)], NOW)
    assert store.give_up(writer, NOW + rules.NO_ROOM - timedelta(seconds=1)) == 0
    assert store.give_up(writer, NOW + rules.NO_ROOM) == 2
    assert state(writer, run_id) == ("entering", None)


def test_results_are_entered_before_the_tests_of_another_run(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = entering(writer, repo)
    other = begin(writer, listed(writer, "invented-org/other")).run_id
    assert plan(writer, other)
    waits = store.waiting(writer, 5)
    assert [(found.run_id, found.kind) for found in waits[:2]] == [(run_id, rules.ENTER), (other, rules.TEST)]
    assert len(waits) == 4


def test_a_run_whose_pull_request_cannot_be_written_fails(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = entering(writer, repo)
    assert not store.unpublished(writer, run_id, "refused", NOW)  # it is not that far
    assert store.finished(writer, take(writer), [], NOW, files=FILES)
    assert state(writer, run_id) == ("publishing", None)
    assert store.unpublished(writer, run_id, "refused", NOW)
    assert state(writer, run_id) == ("failed", "refused")
    assert not begin(writer, repo).joined


def test_a_run_without_a_result_fails(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    for placement in jobs.values():
        assert store.finished(writer, placement, [], NOW)
    assert state(writer, run_id) == ("failed", "nothing_measured")
    assert not begin(writer, repo).joined


def test_a_stopped_run_takes_nothing_any_more(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    waits = jobs["times"]
    assert store.lost(writer, waits, "vm_lost", NOW)
    assert store.stop(writer, run_id, PERSON, NOW, org_id=OTHER) is None  # a run of another organization
    assert stop(writer, run_id) == [DEVICE]  # it ends the two VMs it still holds
    assert stop(writer, run_id) is None
    assert store.waiting(writer, 5) == []
    assert store.place(writer, waits.job_id, DEVICE, NOW) is None
    tasks = jobs["tasks"]
    assert not store.claim(writer, tasks, UUID(uuid7()), NOW)
    assert not store.finished(writer, tasks, [report(TASKS)], NOW)
    assert not store.lost(writer, tasks, "vm_lost", NOW)
    assert not plan(writer, run_id)
    assert state(writer, run_id) == ("stopped", None)


def test_a_report_of_another_device_or_job_changes_nothing(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    tasks = jobs["tasks"]
    assert store.place(writer, tasks.job_id, OTHER, NOW) is None
    foreign = store.Placement(tasks.job_id, OTHER, tasks.number)
    assert not store.finished(writer, foreign, [report(TASKS)], NOW)
    assert not store.finished(writer, store.Placement(UUID(uuid7()), DEVICE, 1), [], NOW)
    assert store.open_rows(writer, tasks.job_id) == [TASKS]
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


def test_a_whole_night_of_one_repository_is_planned_and_stopped(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The size of the largest repository of today, doubled; a statement over 100 ms fails every hub test."""
    tests = [store.Planned(rules.TEST, 4, number, (("test-results", f"run {number}"),)) for number in range(500)]
    times = [("response-times", f"GET /v1/{number}") for number in range(1500)]
    batches = [tuple(times[at : at + rules.MAX_ROWS]) for at in range(0, len(times), rules.MAX_ROWS)]
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id, [*tests, *(store.Planned(rules.TIME, 1, 1000, batch) for batch in batches)])
    for _ in batches:
        placement = take(writer)
        rows = store.open_rows(writer, placement.job_id)
        assert store.finished(writer, placement, [report(row) for row in rows], NOW)
    assert len(store.results(writer, run_id)) == 1500
    for _ in range(100):
        take(writer)
    assert len(store.watched(writer)) == 100
    assert stop(writer, run_id) == [DEVICE]
    assert not store.watched(writer)
    assert not store.waiting(writer, 5)
