"""The rows of the measuring runs (ADR-2852, migration `20261226105500_measuring_runs`).

Every function writes in the transaction of its caller. The functions that change a run or one of its jobs lock the
run's row first, so its changes follow each other; `start` holds the lock of the repository, so two starts at the same
time give one run.

A report names its job, the device and the placement (`Placement`, the number `place` gave). One that does not fit - of
an ended run, of another device, of a placement before the current one, also on the same device - changes nothing: it is
late or was sent twice.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7
from agent_hub.measuring import rules

Connection = psycopg.Connection[Any]
LOCK = 2852
"""The key space of the lock of a repository's starts (`start`)."""
SMALL_CORES = 2
"""The cores of the VM that enters the results: it runs no test."""


@dataclass(frozen=True)
class Started:
    """The run a start gave: `joined` when it is one that was there already."""

    run_id: UUID
    joined: bool


@dataclass(frozen=True)
class Planned:
    """One VM of a run and the rows `(list, entry)` it renews; `seconds` is how long it is expected to take."""

    kind: str
    cores: int
    seconds: float
    rows: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Report:
    """One finished row: the line the repository's own script printed, and whether it is in order."""

    list: str
    entry: str
    line: str
    verdict: str


@dataclass(frozen=True)
class Job:
    """A job that waits for its device."""

    id: UUID
    run_id: UUID
    kind: str
    cores: int
    attempts: int


@dataclass(frozen=True)
class Placement:
    """One VM of a job: the device that hosts it and the number of the placement."""

    job_id: UUID
    device_id: UUID
    number: int


def start(
    connection: Connection,
    *,
    org_id: UUID,
    repo_id: UUID,
    head: str,
    now: datetime,
    person: UUID | None = None,
    night: date | None = None,
) -> Started:
    """Start a run of the repository at `head`, by hand (`person`) or for a night. While one runs, the start joins it;
    a night that had its run already gets no second one. The job `measuring.plan` plans its VMs."""
    connection.execute("SELECT pg_advisory_xact_lock(%s::int4, hashtext(%s))", (LOCK, str(repo_id)))
    held = connection.execute(
        "SELECT id FROM hub.measuring_run WHERE repo_id = %s AND (ended_at IS NULL OR night = %s)"
        " ORDER BY ended_at NULLS FIRST LIMIT 1",
        (repo_id, night),
    ).fetchone()
    if held is not None:
        return Started(held[0], joined=True)
    run_id = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, started_by, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (run_id, org_id, repo_id, head, night, person, rules.LISTING, now),
    )
    return Started(run_id, joined=False)


def planned(connection: Connection, run_id: UUID, jobs: Sequence[Planned], now: datetime) -> bool:
    """The VMs of a run and their rows; a run without any fails. False when the run does not wait for its plan."""
    run = _run(connection, run_id)
    if run is None or run[2] != rules.LISTING:
        return False
    if jobs:
        _insert_jobs(connection, run[1], run_id, jobs)
        _set(connection, run_id, rules.MEASURING, None, now)
    else:
        _set(connection, run_id, rules.FAILED, "lists_empty", now)
    return True


def stop(connection: Connection, run_id: UUID, person: UUID, now: datetime, *, org_id: UUID) -> bool:
    """Stop a run of the organization by hand; False when it is unknown there or ended already. Its open jobs end
    `unfinished`."""
    run = _run(connection, run_id)
    if run is None or run[1] != org_id:
        return False
    connection.execute(
        "UPDATE hub.measuring_job SET state = %s, reason = 'stopped', ended_at = %s"
        " WHERE run_id = %s AND ended_at IS NULL",
        (rules.UNFINISHED, now, run_id),
    )
    connection.execute(
        "UPDATE hub.measuring_run SET state = %s, stopped_by = %s, ended_at = %s WHERE id = %s",
        (rules.STOPPED, person, now, run_id),
    )
    return True


def waiting(connection: Connection, limit: int) -> list[Job]:
    """The jobs that wait for a device: first those that enter the results of a finished run, so that no run waits for
    the tests of another one, then the longest."""
    rows = connection.execute(
        "SELECT id, run_id, kind, cores, attempts FROM hub.measuring_job WHERE state = 'waiting'"
        " ORDER BY kind = %s DESC, seconds DESC, id LIMIT %s",
        (rules.ENTER, limit),
    ).fetchall()
    return [Job(*row) for row in rows]


def place(connection: Connection, job_id: UUID, device_id: UUID, now: datetime) -> Placement | None:
    """Place a waiting job on a device; None when it does not wait any more."""
    if _run_of(connection, job_id) is None:
        return None
    placed = connection.execute(
        "UPDATE hub.measuring_job SET state = %s, device_id = %s, placed_at = %s, attempts = attempts + 1,"
        " reason = NULL WHERE id = %s AND state = 'waiting' RETURNING attempts",
        (rules.PLACED, device_id, now, job_id),
    ).fetchone()
    return None if placed is None else Placement(job_id, device_id, placed[0])


def open_rows(connection: Connection, job_id: UUID) -> list[tuple[str, str]]:
    """The rows `(list, entry)` of a job that have no report yet: what its VM has to do, also after a loss."""
    rows = connection.execute(
        "SELECT list, entry FROM hub.measuring_row WHERE job_id = %s AND report IS NULL ORDER BY list, entry", (job_id,)
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def reported(connection: Connection, placement: Placement, rows: Sequence[Report], now: datetime) -> bool:
    """Keep finished rows of a placed job, each once, while its VM still works on the others. False for a report that
    does not fit."""
    if _run_of(connection, placement.job_id) is None or not _current(connection, placement):
        return False
    connection.execute(
        "UPDATE hub.measuring_row AS r SET report = n.report, verdict = n.verdict, at = %s"
        " FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[]) AS n(list, entry, report, verdict)"
        " WHERE r.job_id = %s AND r.list = n.list AND r.entry = n.entry AND r.report IS NULL",
        (
            now,
            [row.list for row in rows],
            [row.entry for row in rows],
            [row.line for row in rows],
            [row.verdict for row in rows],
            placement.job_id,
        ),
    )
    return True


def ended(connection: Connection, placement: Placement, now: datetime) -> bool:
    """The VM of a job did its work, whatever its results are. False for a report that does not fit."""
    run = _run_of(connection, placement.job_id)
    if run is None or not _current(connection, placement):
        return False
    _end(connection, placement.job_id, rules.DONE, None, now)
    _advance(connection, run, now)
    return True


def lost(connection: Connection, placement: Placement, reason: str, now: datetime) -> bool:
    """The platform lost the VM of a job: it is done when every row has its report, else it waits for its one repetition
    or ends `unfinished` (`rules.after_loss`). The rows it finished stay. False for a report that does not fit."""
    run = _run_of(connection, placement.job_id)
    if run is None or not _current(connection, placement):
        return False
    rows = connection.execute(
        "SELECT count(*), count(report) FROM hub.measuring_row WHERE job_id = %s", (placement.job_id,)
    ).fetchone()
    assert rows is not None
    # the job that enters the results has no rows, so its loss is never complete
    state = rules.after_loss(placement.number, complete=rows[0] > 0 and rows[0] == rows[1])
    if state == rules.WAITING:
        connection.execute(
            "UPDATE hub.measuring_job SET state = %s, device_id = NULL, placed_at = NULL, reason = %s WHERE id = %s",
            (state, reason, placement.job_id),
        )
        return True
    _end(connection, placement.job_id, state, reason, now)
    _advance(connection, run, now)
    return True


def published(connection: Connection, run_id: UUID, commit_sha: str, number: int, now: datetime) -> bool:
    """The hub wrote the commit and the pull request of the run; False when the run does not wait for them."""
    done = connection.execute(
        "UPDATE hub.measuring_run SET state = %s, commit_sha = %s, number = %s, ended_at = %s"
        " WHERE id = %s AND state = 'publishing'",
        (rules.DONE, commit_sha, number, now, run_id),
    )
    return done.rowcount == 1


def unpublished(connection: Connection, run_id: UUID, reason: str, now: datetime) -> bool:
    """The hub gave up writing the pull request of the run, which fails and so holds no later start; its results stay.
    False when the run does not wait for it."""
    failed = connection.execute(
        "UPDATE hub.measuring_run SET state = %s, reason = %s, ended_at = %s WHERE id = %s AND state = 'publishing'",
        (rules.FAILED, reason, now, run_id),
    )
    return failed.rowcount == 1


Run = tuple[UUID, UUID, str]
"""A run that has not ended: its ID, its organization and its state."""


def _locked(connection: Connection, statement: str, key: UUID) -> Run | None:
    """The run of the statement, its row locked; None for an unknown or ended one."""
    found = connection.execute(statement, (key,)).fetchone()
    if found is None or found[2] in (rules.DONE, rules.FAILED, rules.STOPPED):
        return None
    return found[0], found[1], found[2]


def _run(connection: Connection, run_id: UUID) -> Run | None:
    return _locked(connection, "SELECT id, org_id, state FROM hub.measuring_run WHERE id = %s FOR UPDATE", run_id)


def _run_of(connection: Connection, job_id: UUID) -> Run | None:
    """The run of a job, as `_locked`."""
    return _locked(
        connection,
        "SELECT r.id, r.org_id, r.state FROM hub.measuring_run r JOIN hub.measuring_job j ON j.run_id = r.id"
        " WHERE j.id = %s FOR UPDATE OF r",
        job_id,
    )


def _current(connection: Connection, placement: Placement) -> bool:
    """Whether the job is placed right now as `placement` says; its run is locked, so that stays so."""
    found = connection.execute(
        "SELECT 1 FROM hub.measuring_job WHERE id = %s AND device_id = %s AND attempts = %s AND state = 'placed'",
        (placement.job_id, placement.device_id, placement.number),
    ).fetchone()
    return found is not None


def _end(connection: Connection, job_id: UUID, state: str, reason: str | None, now: datetime) -> None:
    connection.execute(
        "UPDATE hub.measuring_job SET state = %s, reason = %s, ended_at = %s WHERE id = %s",
        (state, reason, now, job_id),
    )


def _set(connection: Connection, run_id: UUID, state: str, reason: str | None, now: datetime) -> None:
    """Move a run to its next state; `failed` ends it."""
    connection.execute(
        "UPDATE hub.measuring_run SET state = %s, reason = %s, ended_at = %s WHERE id = %s",
        (state, reason, now if state == rules.FAILED else None, run_id),
    )


def _insert_jobs(connection: Connection, org_id: UUID, run_id: UUID, jobs: Sequence[Planned]) -> None:
    ids = [uuid7() for _ in jobs]
    connection.execute(
        "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, cores, seconds)"
        " SELECT n.id, %s, %s, n.kind, 'waiting', n.cores, n.seconds"
        " FROM unnest(%s::uuid[], %s::text[], %s::int[], %s::float8[]) AS n(id, kind, cores, seconds)",
        (org_id, run_id, ids, [job.kind for job in jobs], [job.cores for job in jobs], [job.seconds for job in jobs]),
    )
    rows = [(job_id, *row) for job_id, job in zip(ids, jobs, strict=True) for row in job.rows]
    connection.execute(
        "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id)"
        " SELECT %s, %s, n.list, n.entry, n.job_id FROM unnest(%s::uuid[], %s::text[], %s::text[])"
        " AS n(job_id, list, entry)",
        (org_id, run_id, [row[0] for row in rows], [row[1] for row in rows], [row[2] for row in rows]),
    )


def _advance(connection: Connection, run: Run, now: datetime) -> None:
    """Move the run on once its jobs allow it (`rules.following`); `entering` gets its job here."""
    run_id, org_id, state = run
    jobs = connection.execute("SELECT kind, state FROM hub.measuring_job WHERE run_id = %s", (run_id,)).fetchall()
    measured = connection.execute(
        "SELECT EXISTS (SELECT FROM hub.measuring_row WHERE run_id = %s AND report IS NOT NULL)", (run_id,)
    ).fetchone()
    assert measured is not None
    following, reason = rules.following(state, jobs, measured=measured[0])
    if following == state:
        return
    _set(connection, run_id, following, reason, now)
    if following == rules.ENTERING:
        _insert_jobs(connection, org_id, run_id, [Planned(rules.ENTER, SMALL_CORES, 0, ())])
