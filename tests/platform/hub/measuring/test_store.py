"""The rows of the measuring runs with a real PostgreSQL (`agent_hub.measuring.store`, ADR-2852)."""

from __future__ import annotations

import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db import migrate
from agent_hub.measuring import rules, store
from tests.platform.hub.conftest import HubDatabase

NOW = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
HEAD, LISTS = "a" * 40, ["d" * 40, "e" * 40]
ORG, PERSON, DEVICE, OTHER, SESSION = (UUID(uuid7()) for _ in range(5))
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
    cause = cause or {"person": PERSON}
    return store.start(writer, org_id=ORG, repo_id=repo, head=HEAD, lists=LISTS, now=NOW, **cause)


def plan(writer: psycopg.Connection[Any], run_id: UUID, jobs: list[store.Planned] = PLAN) -> bool:
    return store.planned(writer, run_id, jobs, NOW)


def stop(writer: psycopg.Connection[Any], run_id: UUID) -> list[UUID] | None:
    return store.stop(writer, run_id, PERSON, NOW, org_id=ORG)


def take(writer: psycopg.Connection[Any], device: UUID = DEVICE, *, start: bool = True) -> store.Placement:
    """The next waiting job, placed on the device, which starts it."""
    placed = store.place(writer, store.waiting(writer, 1)[0].id, device, NOW, SESSION)
    assert placed is not None
    if start:
        assert store.claim(writer, placed, UUID(uuid7()), NOW) == "first"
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


def measuring(
    writer: psycopg.Connection[Any], repo: UUID, *, start: bool = True
) -> tuple[UUID, dict[str, store.Placement]]:
    """A run whose three VMs are planned, placed and started, the longest first."""
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    return run_id, {name: take(writer, start=start) for name in ("pulls", "tasks", "times")}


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
    kept = writer.execute("SELECT head, lists FROM hub.measuring_run WHERE id = %s", (run_id,)).fetchone()
    assert kept == (HEAD, LISTS)
    assert [found.cores for found in store.waiting(writer, 5)] == [2, 4, 1]  # the longest first
    jobs = {name: take(writer) for name in ("pulls", "tasks", "times")}
    for name, rows in (("pulls", [report(PULLS, "fail")]), ("tasks", [report(TASKS)]), ("times", [report(ME)])):
        assert state(writer, run_id) == ("measuring", None)
        assert store.finished(writer, jobs[name], rows, NOW)
    assert state(writer, run_id) == ("entering", None)
    assert [found.kind for found in store.waiting(writer, 5)] == [rules.ENTER]
    enter = take(writer)
    assert store.results(writer, enter.job_id) == [
        ("response-times", "line of GET /v1/me"),
        ("test-results", "line of hub/pulls"),
        ("test-results", "line of hub/tasks"),
    ]
    assert store.finished(writer, enter, [], NOW)
    assert state(writer, run_id) == ("publishing", None)
    assert store.published(writer, run_id, "b" * 40, 7, NOW, text="a text", again=NOW)
    assert state(writer, run_id) == ("done", None)
    assert not store.published(writer, run_id, "c" * 40, 8, NOW, text="a text", again=NOW)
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
    assert store.claim(writer, first, UUID(uuid7()), NOW) is None  # no loss: nothing changed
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


def test_the_vm_that_enters_the_results_is_repeated_once(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = entering(writer, repo)
    assert store.lost(writer, take(writer), "vm_lost", NOW)
    assert state(writer, run_id) == ("entering", None)
    assert store.lost(writer, take(writer), "vm_lost", NOW)
    assert state(writer, run_id) == ("failed", "enter_unfinished")


def test_a_refused_vm_costs_no_repetition(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """Nothing ran, so however many devices refuse, the job still has its one repetition."""
    _run_id, jobs = measuring(writer, repo, start=False)
    placement = jobs["times"]
    for _ in range(3):
        assert store.claim(writer, placement, UUID(uuid7()), NOW)
        assert store.refused(writer, placement, "no_capacity", NOW)
        [again] = store.waiting(writer, 5)
        assert (again.refused, again.refused_at) == ((DEVICE,), NOW)
        placement = take(writer, start=False)
    assert job(writer, placement.job_id, "attempts, losses") == (4, 0)
    assert store.claim(writer, placement, UUID(uuid7()), NOW)
    assert store.lost(writer, placement, "vm_lost", NOW)
    assert len(store.waiting(writer, 5)) == 1


def test_many_waiting_jobs_of_one_size_never_hide_another(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    large = [store.Planned(rules.TEST, 16, 900 - n, (("test-results", f"large {n}"),)) for n in range(4)]
    small = store.Planned(rules.TEST, 2, 1, (("test-results", "small"),))
    assert store.planned(writer, run_id, [*large, small], NOW)
    assert [found.cores for found in store.waiting(writer, 2)] == [16, 16, 2]
    # one that a device refused lately is offered to the others beside those nobody refused
    writer.execute("UPDATE hub.measuring_job SET refused = %s, refused_at = %s WHERE seconds = 897", ([DEVICE], NOW))
    assert len(store.waiting(writer, 2, NOW)) == 3  # not after that time any more
    assert [found.cores for found in store.waiting(writer, 2, NOW - timedelta(seconds=1))] == [16, 16, 16, 2]


def test_the_urgent_jobs_come_first_and_count_for_themselves(writer: psycopg.Connection[Any], repo: UUID) -> None:
    large = [store.Planned(rules.TEST, 16, 900 - n, (("test-results", f"large {n}"),)) for n in range(4)]
    assert plan(writer, begin(writer, repo).run_id, [*large, store.Planned(rules.TEST, 2, 1, (TASKS,))])
    # the shortest two of the large ones, the shorter one first
    named = (
        "SELECT id AS job_id, %(due)s::timestamptz + seconds * interval '1 second' AS due_at"
        " FROM hub.measuring_job WHERE seconds IN (897, 898)"
    )
    urgent = (named, {"due": NOW})
    due = [NOW + timedelta(seconds=897), NOW + timedelta(seconds=898)]
    found = [(one.cores, one.due_at) for one in store.waiting(writer, 2, None, urgent)]
    assert found == [(16, due[0]), (16, due[1]), (16, None), (16, None), (2, None)]
    found = [(one.cores, one.due_at) for one in store.waiting(writer, 1, None, urgent)]
    assert found == [(16, due[0]), (16, None), (2, None)]
    assert {one.due_at for one in store.waiting(writer, 5)} == {None}


def ran(writer: psycopg.Connection[Any], repo: UUID, **hours: int | None) -> None:
    """Develop's list of test runs has these rows, each of a run so many hours ago; None for one that never ran."""
    writer.execute(
        "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
        " VALUES (%s, %s, 'develop', 'test-results', 'docs/test-results.csv', %s, %s, %s, %s)",
        (ORG, repo, HEAD, NOW, HEAD, NOW),
    )
    for entry, ago in hours.items():
        at = None if ago is None else NOW - timedelta(hours=ago)
        writer.execute(
            "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at)"
            " VALUES (%s, %s, 'develop', 'test-results', %s, %s, %s)",
            (ORG, repo, entry, "never" if at is None else "run", at),
        )


def vm_of(seconds: int, *entries: str) -> store.Planned:
    return store.Planned(rules.TEST, 2, seconds, tuple(("test-results", entry) for entry in entries))


def test_the_vm_with_the_oldest_row_comes_first(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """Whatever it takes; of two with equally old rows the longer one. A row that never ran is the oldest of all, and a
    VM whose rows all left the list comes last."""
    ran(writer, repo, young=1, old=50, short=20, long=20, never=None)
    rows = {"gone": 900, "young": 800, "short": 5, "long": 10, "never": 1}
    jobs = [*(vm_of(seconds, entry) for entry, seconds in rows.items()), vm_of(2, "old", "young 2")]
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id, jobs)
    seconds = [job(writer, found.id, "seconds")[0] for found in store.waiting(writer, 9)]
    assert seconds == [1, 2, 10, 5, 800, 900]
    # the limit keeps the first of this order, not the longest
    assert [job(writer, found.id, "seconds")[0] for found in store.waiting(writer, 2)] == [1, 2]


def test_a_repeated_vm_is_as_old_as_the_rows_it_still_has_to_measure(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    ran(writer, repo, old=50, young=1, middle=20)
    assert plan(writer, begin(writer, repo).run_id, [vm_of(100, "old", "young"), vm_of(50, "middle")])
    first = take(writer)
    assert store.open_rows(writer, first.job_id) == [("test-results", "old"), ("test-results", "young")]
    assert store.lost(writer, first, "vm_lost", NOW, [report(("test-results", "old"))])
    assert [found.id == first.job_id for found in store.waiting(writer, 5)] == [False, True]


@pytest.mark.parametrize("gives", ["placed", "refused", "lost", "done"])
def test_the_run_that_had_its_turn_longest_ago_comes_first(
    writer: psycopg.Connection[Any], repo: UUID, gives: str
) -> None:
    """However much longer its VMs take, and whatever became of the VM it had."""
    long, short = begin(writer, repo).run_id, begin(writer, listed(writer, "invented-org/other")).run_id
    assert plan(writer, long, [vm_of(900 - number, f"long {number}") for number in range(4)])
    assert plan(writer, short, [vm_of(10 - number, f"short {number}") for number in range(4)])
    given = []
    for turn in range(4):
        at = NOW + timedelta(minutes=turn)
        found = store.waiting(writer, 1)
        assert {one.run_id for one in found} == {long, short}
        given.append(found[0].run_id)
        placed = store.place(writer, found[0].id, DEVICE, at, SESSION)
        assert placed is not None
        assert store.claim(writer, placed, UUID(uuid7()), at) == "first"
        if gives == "refused":
            assert store.refused(writer, placed, "no_capacity", at)
        elif gives == "lost":
            assert store.lost(writer, placed, "vm_lost", at)
        elif gives == "done":
            assert store.finished(writer, placed, [], at)
    assert given in ([long, short, long, short], [short, long, short, long])


def test_a_missing_source_ends_what_waits_for_it_alone(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The VM that has its links goes on, a placed one without them ends as one that waits, and the run names the
    repository."""
    run_id, jobs = measuring(writer, repo)
    beside = listed(writer, "invented-org/beside")
    source = (
        "INSERT INTO hub.measuring_source (org_id, job_id, placement, wanted, asked_at, links, fetched_at)"
        " VALUES (%s, %s, 1, %s, %s, NULL, %s)"
    )
    writer.execute(source, (ORG, jobs["pulls"].job_id, False, NOW, NOW))
    writer.execute(source, (ORG, jobs["tasks"].job_id, True, NOW, None))
    lacks = (beside, "source_http_404")
    assert store.unsourced(writer, jobs["tasks"].job_id, 2, *lacks, now=NOW) is None
    assert store.unsourced(writer, jobs["tasks"].job_id, 1, *lacks, now=NOW) == [DEVICE]
    assert store.unsourced(writer, jobs["tasks"].job_id, 1, *lacks, now=NOW) is None  # it ended a moment ago
    assert job(writer, jobs["pulls"].job_id, "state") == ("placed",)
    for name in ("tasks", "times"):
        assert job(writer, jobs[name].job_id, "state, reason") == ("unfinished", rules.SOURCE_MISSING)
    assert state(writer, run_id) == ("measuring", None)
    assert store.finished(writer, jobs["pulls"], [report(PULLS)], NOW)
    assert state(writer, run_id) == ("entering", None)
    kept = writer.execute("SELECT lacks, lacks_why FROM hub.measuring_run WHERE id = %s", (run_id,)).fetchone()
    assert kept == (beside, "source_http_404")
    assert store.lost(writer, take(writer), "vm_lost", NOW)
    assert store.lost(writer, take(writer), "vm_lost", NOW)
    assert state(writer, run_id) == ("failed", "enter_unfinished")  # not for the source its tests lacked


@pytest.mark.parametrize("ends", ["done", "lost", "nothing"])
def test_a_missing_source_ends_nothing_once_its_vm_is_gone(
    writer: psycopg.Connection[Any],
    repo: UUID,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
) -> None:
    """The last VM of the run ends, and `settle` makes the jobs that enter its results, right before the run is locked
    for the failure of that VM: those jobs stay. A VM that was lost meanwhile keeps its repetition."""
    run_id, jobs = measuring(writer, repo)
    for name in ("pulls", "times"):
        assert store.finished(writer, jobs[name], [report(PULLS)] if name == "pulls" else [], NOW)
    last, lacks, locks = jobs["tasks"], (listed(writer, "invented-org/beside"), "not_permitted"), store._run

    def meanwhile(connection: psycopg.Connection[Any], ident: UUID) -> store.Run | None:
        monkeypatch.setattr(store, "_run", locks)
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
            if ends == "done":
                assert store.finished(other, last, [report(TASKS)], NOW)
            elif ends == "lost":
                assert store.lost(other, last, "vm_lost", NOW)
            assert store.settle(other, NOW) == ([run_id] if ends == "done" else [])
        return locks(connection, ident)

    monkeypatch.setattr(store, "_run", meanwhile)
    with writer.transaction():
        told = store.unsourced(writer, last.job_id, last.number, *lacks, now=NOW)
    assert told == ([DEVICE] if ends == "nothing" else None)
    kept = writer.execute("SELECT state, lacks, lacks_why FROM hub.measuring_run WHERE id = %s", (run_id,)).fetchone()
    if ends == "nothing":
        assert kept == ("measuring", *lacks)
        return
    assert kept == ("entering" if ends == "done" else "measuring", None, None)
    [waits] = store.waiting(writer, 5)
    assert waits.kind == (rules.ENTER if ends == "done" else rules.TEST)
    assert store.finished(writer, take(writer), [], NOW)
    assert state(writer, run_id) == ("publishing" if ends == "done" else "entering", None)


def test_a_missing_source_waits_for_a_report_under_way(
    writer: psycopg.Connection[Any], repo: UUID, migrated_db: HubDatabase
) -> None:
    """The device reports the end of the VM in a transaction that is still open: the failure holds the run and waits
    for the job, the report needs nothing of the run, and then the failure ends nothing."""
    run_id, jobs = measuring(writer, repo)
    for name in ("pulls", "times"):
        assert store.finished(writer, jobs[name], [], NOW)
    last, beside = jobs["tasks"], listed(writer, "invented-org/beside")
    with (
        ThreadPoolExecutor(max_workers=1) as threads,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as other,
        migrated_db.admin() as admin,
    ):

        def fails() -> list[UUID] | None:
            with other.transaction():
                return store.unsourced(other, last.job_id, last.number, beside, "not_permitted", now=NOW)

        with writer.transaction():
            assert store.finished(writer, last, [report(TASKS)], NOW)
            failure = threads.submit(fails)
            until = time.monotonic() + 30
            asks = "SELECT cardinality(pg_blocking_pids(%s))"
            while admin.execute(asks, (other.info.backend_pid,)).fetchone() == (0,):
                assert time.monotonic() < until
                time.sleep(0.01)
            assert store.settle(writer, NOW) == []  # the run is locked: it is left to the next pass
        assert failure.result(timeout=30) is None
    assert job(writer, last.job_id, "state") == ("done",)
    assert state(writer, run_id) == ("entering", None)


def test_a_job_its_device_never_started_has_no_end(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """No VM ran, so there is no result and no loss; the job stays placed and can still be given back."""
    _run_id, jobs = measuring(writer, repo, start=False)
    times = jobs["times"]
    assert not store.finished(writer, times, [report(ME), report(ORGS)], NOW)
    assert not store.lost(writer, times, "vm_lost", NOW, [report(ME)])
    assert reports(writer) == []
    assert job(writer, times.job_id, "state, losses") == ("placed", 0)
    assert store.refused(writer, times, "not_started", NOW, unstarted=True)


def test_a_start_is_repeated_but_a_restarted_runner_lost_the_vm(writer: psycopg.Connection[Any], repo: UUID) -> None:
    _run_id, jobs = measuring(writer, repo, start=False)
    first, claim = jobs["times"], UUID(uuid7())
    assert store.claim(writer, first, claim, NOW) == "first"
    assert not store.refused(writer, first, "not_started", NOW, unstarted=True)
    assert store.claim(writer, first, claim, NOW) == "again"  # its answer was lost
    assert store.claim(writer, first, UUID(uuid7()), NOW) == "lost"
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


def test_only_the_vm_that_enters_a_row_reports_its_change_and_each_once(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    run_id, jobs = measuring(writer, repo)
    slow = store.Report(*ME, "a line", "pass", 12.5)
    foreign = store.Change(*TASKS, "was", "becomes")
    assert store.finished(writer, jobs["times"], [slow, store.Report(*ORGS, "a line", "pass", -1.0)], NOW, [foreign])
    assert store.finished(writer, jobs["tasks"], [report(TASKS)], NOW)
    assert store.finished(writer, jobs["pulls"], [], NOW)
    assert state(writer, run_id) == ("entering", None)
    changes = [
        store.Change(*ME, "me,1", "me,2"),
        store.Change(*ORGS, "orgs,1", "orgs,2\norgs,3"),  # two lines
        store.Change(*TASKS, "", "tasks,2"),
        store.Change(*PULLS, "pulls,1", "pulls,2"),  # it has no result
        store.Change("response-times", "\0", "x", "y"),
    ]
    assert store.finished(writer, take(writer), [], NOW, changes)
    kept = writer.execute("SELECT entry, was, becomes, milliseconds FROM hub.measuring_row ORDER BY entry").fetchall()
    assert kept == [
        ("GET /v1/me", "me,1", "me,2", 12.5),
        ("GET /v1/orgs", None, None, None),
        ("hub/pulls", None, None, None),
        ("hub/tasks", None, None, None),
    ]


def test_a_job_without_room_ends_and_its_run_goes_on(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    assert store.finished(writer, take(writer), [report(PULLS)], NOW)
    assert store.give_up(writer, NOW + rules.NO_ROOM - timedelta(seconds=1)) == 0
    assert store.give_up(writer, NOW + rules.NO_ROOM) == 2
    assert state(writer, run_id) == ("entering", None)


def begun(writer: psycopg.Connection[Any], at: datetime) -> store.Placement:
    """The next waiting job, placed and started at this time."""
    placed = store.place(writer, store.waiting(writer, 1)[0].id, DEVICE, at, SESSION)
    assert placed is not None
    assert store.claim(writer, placed, UUID(uuid7()), at) == "first"
    return placed


def test_a_job_waits_on_while_vms_of_its_organization_start(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The bounds let a long run place its VMs one after the other: waiting for its turn is no lack of room."""
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    placed_at = NOW + timedelta(hours=5)
    begun(writer, placed_at)
    assert store.give_up(writer, NOW + rules.NO_ROOM) == 0
    writer.execute("UPDATE hub.measuring_job SET org_id = %s WHERE state = 'placed'", (OTHER,))
    assert store.give_up(writer, NOW + rules.NO_ROOM) == 2  # another organization's VM is no turn of its own
    writer.execute("UPDATE hub.measuring_job SET state = 'waiting', ended_at = NULL WHERE state = 'unfinished'")
    writer.execute("UPDATE hub.measuring_job SET org_id = %s", (ORG,))
    assert store.give_up(writer, placed_at + rules.NO_ROOM) == 2


@pytest.mark.parametrize("left", [False, True])
def test_a_started_vm_that_was_lost_was_a_turn_all_the_same(
    writer: psycopg.Connection[Any], repo: UUID, left: bool
) -> None:
    """Also when a device refuses the repetition, which is no turn of its own."""
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    started_at = NOW + timedelta(hours=11)
    assert store.lost(writer, begun(writer, started_at), "vm_lost", started_at, left=left)
    assert store.give_up(writer, NOW + rules.NO_ROOM) == 0
    again = store.place(writer, store.waiting(writer, 1)[0].id, DEVICE, started_at + timedelta(hours=1), SESSION)
    assert again is not None
    assert store.claim(writer, again, UUID(uuid7()), started_at + timedelta(hours=1)) == "first"
    assert store.refused(writer, again, "no_capacity", started_at + timedelta(hours=1))
    writer.execute("UPDATE hub.measuring_run SET created_at = %s", (started_at,))  # its last limit is not near
    late = started_at + rules.NO_ROOM
    assert store.give_up(writer, late - timedelta(seconds=1)) == 0
    assert store.give_up(writer, late) == 3


def test_a_placement_without_a_started_vm_keeps_no_job_waiting(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """Neither one a device refuses, before its start or after it, nor one that is only placed."""
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    for hour in range(1, 12):
        at = NOW + timedelta(hours=hour)
        refuses = store.place(writer, store.waiting(writer, 1)[0].id, DEVICE, at, SESSION)
        assert refuses is not None
        if hour % 2:
            assert store.claim(writer, refuses, UUID(uuid7()), at) == "first"
        assert store.refused(writer, refuses, "no_capacity", at)
        assert store.give_up(writer, at) == 0
    assert store.place(writer, store.waiting(writer, 1)[0].id, DEVICE, NOW + timedelta(hours=11), SESSION) is not None
    assert store.give_up(writer, NOW + rules.NO_ROOM) == 2
    ended = writer.execute("SELECT DISTINCT reason FROM hub.measuring_job WHERE state = 'unfinished'").fetchall()
    assert ended == [(rules.NO_DEVICE,)]


def test_the_last_limit_ends_what_still_waits_whatever_else_starts(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id)
    assert store.finished(writer, take(writer), [report(PULLS)], NOW)
    second = begun(writer, NOW + rules.MEASURED_WITHIN - timedelta(hours=1))
    [last] = store.waiting(writer, 5)
    assert store.give_up(writer, NOW + rules.MEASURED_WITHIN - timedelta(seconds=1)) == 0
    assert store.give_up(writer, NOW + rules.MEASURED_WITHIN) == 1  # the VM that runs goes on
    assert job(writer, last.id, "state, reason") == ("unfinished", rules.TOO_LATE)
    assert store.finished(writer, second, [report(TASKS)], NOW)
    assert state(writer, run_id) == ("entering", None)
    [enter] = store.waiting(writer, 5)
    assert store.give_up(writer, NOW + rules.ENTERED_WITHIN - timedelta(seconds=1)) == 0
    assert store.give_up(writer, NOW + rules.ENTERED_WITHIN) == 1
    assert job(writer, enter.id, "kind, state, reason") == ("enter", "unfinished", rules.TOO_LATE)
    assert state(writer, run_id) == ("failed", "enter_unfinished")


@pytest.mark.parametrize(("enters", "limit"), [(False, rules.MEASURED_WITHIN), (True, rules.ENTERED_WITHIN)])
def test_a_job_read_before_the_last_limit_is_not_placed_after_it(
    writer: psycopg.Connection[Any], repo: UUID, enters: bool, limit: timedelta
) -> None:
    """The statement that places it asks itself, however old the list of the caller is."""
    if enters:
        entering(writer, repo)
    else:
        assert plan(writer, begin(writer, repo).run_id)
    found = store.waiting(writer, 5)[0]
    assert (found.kind == rules.ENTER) is enters
    assert store.place(writer, found.id, DEVICE, NOW + limit, SESSION) is None
    assert job(writer, found.id, "state, attempts, placed_at") == ("waiting", 0, None)
    last = store.place(writer, found.id, DEVICE, NOW + limit - timedelta(seconds=1), SESSION)
    assert last == store.Placement(found.id, DEVICE, 1)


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
    assert store.finished(writer, take(writer), [], NOW)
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


def test_a_run_whose_pull_request_is_being_written_cannot_be_stopped(
    writer: psycopg.Connection[Any], repo: UUID
) -> None:
    """GitHub is asked outside of any transaction, so a stop in between would leave a pull request without its run."""
    run_id = entering(writer, repo)
    assert store.finished(writer, take(writer), [], NOW)
    assert state(writer, run_id) == ("publishing", None)
    with pytest.raises(store.Publishing):
        stop(writer, run_id)
    assert store.published(writer, run_id, "b" * 40, 7, NOW, text="a text", again=NOW)
    assert stop(writer, run_id) is None


def test_a_stopped_run_takes_nothing_any_more(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    waits = jobs["times"]
    assert store.lost(writer, waits, "vm_lost", NOW)
    assert store.stop(writer, run_id, PERSON, NOW, org_id=OTHER) is None  # a run of another organization
    assert stop(writer, run_id) == [DEVICE]  # it ends the two VMs it still holds
    assert stop(writer, run_id) is None
    assert store.waiting(writer, 5) == []
    assert store.place(writer, waits.job_id, DEVICE, NOW, SESSION) is None
    tasks = jobs["tasks"]
    left = "left_devices, left_placements, left_starts"  # its device may still run the one the hub took back
    assert job(writer, tasks.job_id, left) == ([DEVICE], [1], [NOW])
    assert job(writer, waits.job_id, left) == ([], [], [])
    assert store.claim(writer, tasks, UUID(uuid7()), NOW) is None
    assert not store.finished(writer, tasks, [report(TASKS)], NOW)
    assert not store.lost(writer, tasks, "vm_lost", NOW)
    assert not plan(writer, run_id)
    assert state(writer, run_id) == ("stopped", None)


def test_a_report_of_another_device_or_job_changes_nothing(writer: psycopg.Connection[Any], repo: UUID) -> None:
    run_id, jobs = measuring(writer, repo)
    tasks = jobs["tasks"]
    assert store.place(writer, tasks.job_id, OTHER, NOW, SESSION) is None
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


def test_the_migration_raises_a_total_below_the_largest_vm(hub_db: HubDatabase, tmp_path: Path) -> None:
    """MIG-01 for migration 20261230130300_measuring_bounds_hold: it applies on the previous schema with data. A stored
    `total_cores` below 16 becomes 16 and the history keeps the value it had; one the table takes stays as it is."""
    migrations = Path(migrate.__file__).with_name("migrations")
    own = migrations / "20261230130300_measuring_bounds_hold.sql"
    files = [path for path in sorted(migrations.glob("*.sql")) if path.name < own.name]
    for path in files:
        shutil.copy(path, tmp_path / path.name)
    assert migrate.run_migrate(hub_db.migrate_env(), directory=tmp_path) == (f"applied {len(files)}", 0)
    task, group = UUID(uuid7()), UUID(uuid7())
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer, writer.transaction():
        writer.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, 'h')",
            (ORG, group, PERSON, NOW),
        )
        writer.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
            (task, ORG, group, PERSON, NOW, NOW, NOW),
        )
        for org, cores in ((ORG, 15), (OTHER, 17)):
            writer.execute(
                "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, total_cores, set_by, set_at)"
                " VALUES (%s, %s, 30, %s, %s, %s)",
                (org, task, cores, PERSON, NOW),
            )
    shutil.copy(own, tmp_path / own.name)
    assert migrate.run_migrate(hub_db.migrate_env(), directory=tmp_path) == (f"applied {len(files) + 1}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        now = dict(writer.execute("SELECT org_id, total_cores FROM hub.measuring_setting").fetchall())
        kept = writer.execute(
            "SELECT op, row_key ->> 'org_id', old_values ->> 'total_cores' FROM hub.row_history"
            " WHERE table_name = 'measuring_setting'"
        ).fetchall()
    assert now == {ORG: 16, OTHER: 17}
    assert kept == [("update", str(ORG), "15")]


def test_a_whole_night_of_one_repository_is_planned_and_stopped(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The size of the largest repository of today, doubled; a statement over the maximum fails every hub test."""
    tests = [store.Planned(rules.TEST, 4, number, (("test-results", f"run {number}"),)) for number in range(500)]
    times = [("response-times", f"GET /v1/{number}") for number in range(1500)]
    batches = [tuple(times[at : at + rules.MAX_ROWS]) for at in range(0, len(times), rules.MAX_ROWS)]
    run_id = begin(writer, repo).run_id
    assert plan(writer, run_id, [*tests, *(store.Planned(rules.TIME, 1, 1000, batch) for batch in batches)])
    for _ in batches:
        placement = take(writer)
        rows = store.open_rows(writer, placement.job_id)
        assert store.finished(writer, placement, [report(row) for row in rows], NOW)
    for _ in range(100):
        take(writer)
    assert len(store.watched(writer)) == 100
    assert stop(writer, run_id) == [DEVICE]
    assert not store.watched(writer)
    assert not store.waiting(writer, 5)
