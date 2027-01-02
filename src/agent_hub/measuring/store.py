"""The rows of the measuring runs (ADR-2852, migrations `20261226105500_measuring_runs`,
`20261226190000_measuring_placements`, `20261227073000_measuring_sources`, `20261230155500_measuring_refresh`,
`20261230232000_measuring_pull_text`, `20261231074000_measuring_text_again` and `20270102031500_measuring_lacks`).

Every function writes in the transaction of its caller. **Locks:** what a device reports locks the row of its own job
and nothing of the run, so the reports of one run never wait for each other; the job of the hub alone moves a run on
(`settle`). Only `stop`, `overtaken` and `unsourced` lock more than one job and wait for one, each after the run: a
report and each step of the watcher hold a single job, and `place`, `give_up` and `settle` skip a row another
transaction holds, so no two wait for each other in a circle. `start` holds the lock of the repository, so two starts at
the same time give one run.

A report names its job, the device and the placement (`Placement`, the number `place` gave). One that does not fit - of
an ended run, of another device, of a placement before the current one, also on the same device - changes nothing: it is
late or was sent twice.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import batched
from typing import Any, Literal
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7
from agent_hub.measuring import rules
from agent_hub.notifications.rules import standstill_over_rule, tell_rows
from agent_hub.pulls.derive import storable
from agent_hub.pulls.frames import FRAME
from agent_hub.stream.bus import tell
from agent_hub.stream.publish import Audience, Published

Connection = psycopg.Connection[Any]
LOCK = 2852
"""The key space of the lock of a repository's starts (`start`)."""
SMALL_CORES = 2
"""The cores of the VM that enters the results: it runs no test."""
_LEFT = (
    "left_devices = CASE WHEN started_at IS NULL THEN left_devices ELSE array_prepend(device_id, left_devices) END,"
    " left_placements = CASE WHEN started_at IS NULL THEN left_placements"
    " ELSE array_prepend(attempts, left_placements) END,"
    " left_starts = CASE WHEN started_at IS NULL THEN left_starts ELSE array_prepend(started_at, left_starts) END"
)
"""What an update sets when the hub gives up a VM its device started and may still run: it stays counted until the
device has ended it (`agent_hub.measuring.place`). It joins those the job gave up before, the newest first: the first
may still run when the hub gives up the repetition. A job without a started VM keeps what it had."""
_STOOD = "RETURNING org_id, ended_at IS NOT NULL AND num_nonnulls(stands_since, stands_failed) > 0"
"""The organization of a run an update wrote, and whether the run ended by it with a standstill on its page."""
_LATE = "(r.created_at <= CASE WHEN j.kind = %(enter)s THEN %(entered)s ELSE %(measured)s END)"
"""Whether the run `r` of the job `j` is past its last limit (`_limits`): such a job is ended and never placed."""
_FIRST = "(text_base IS NOT NULL OR text_again_at IS NULL)"
"""Whether GitHub takes the text of the run's commit for the first time (`told`)."""
_SOURCED = (
    "(j.state = 'placed' AND EXISTS (SELECT FROM hub.measuring_source s WHERE s.job_id = j.id"
    " AND s.placement = j.attempts AND NOT s.wanted AND s.fetched_at IS NOT NULL))"
)
"""Whether the placed VM of the job `j` has the links of its source (`unsourced`)."""
NONE_URGENT: tuple[str, Mapping[str, Any]] = (
    "SELECT NULL::uuid AS job_id, NULL::timestamptz AS due_at WHERE false",
    {},
)
"""The statement of `waiting` that names no job as urgent."""
_TURNS = (
    "SELECT r.id AS run_id, max(greatest(p.placed_at, p.refused_at, p.lost_started_at)) AS turn_at"
    " FROM hub.measuring_run r JOIN hub.measuring_job p ON p.run_id = r.id WHERE r.ended_at IS NULL GROUP BY r.id"
)
"""When each run under way had its last turn: a VM of it was placed, also one a device gave back or that was lost."""
_AGES = (
    "SELECT w.job_id, min(CASE WHEN l.repo_id IS NOT NULL THEN coalesce(l.at, '-infinity') END) AS oldest"
    " FROM hub.measuring_run r JOIN hub.measuring_row w ON w.run_id = r.id LEFT JOIN hub.core_list_row l"
    " ON l.repo_id = r.repo_id AND l.branch = 'develop' AND l.list = w.list AND l.entry = w.entry AND l.gone_at IS NULL"
    " WHERE r.ended_at IS NULL AND w.report IS NULL GROUP BY w.job_id"
)
"""When the oldest row of develop ran that each job still has to measure, `-infinity` for one that never did; no time
for a job whose rows all left the lists of develop."""


@dataclass(frozen=True)
class Started:
    """The run a start gave: `joined` when it is one that was there already."""

    run_id: UUID
    joined: bool


@dataclass(frozen=True)
class Planned:
    """One VM of a run and the rows `(list, entry)` it renews; `seconds` is how long it is expected to take (`waiting`:
    of two with equally old rows the longer one is placed first)."""

    kind: str
    cores: int
    seconds: float
    rows: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Report:
    """One finished row: the line the repository's own script printed, whether it is in order, and an endpoint's
    duration."""

    list: str
    entry: str
    line: str
    verdict: str
    milliseconds: float | None = None


@dataclass(frozen=True)
class Change:
    """A line of a list as the measured commit has it (`was`) and as the repository's script wrote it (`becomes`).
    `measured` is whether its duration is the one the VM that measured the row reported
    (`agent_hub.measuring.publish.marked`).
    `good` is what the line the list gets has to be by the maximum it has there, None where the VM reported the value
    itself (`agent_hub.measuring.publish.changes`); the hub stores neither."""

    list: str
    entry: str
    was: str
    becomes: str
    measured: bool = False
    good: bool | None = None


@dataclass(frozen=True)
class Job:
    """A job that waits for its device. `refused` are the devices that refused its VM, the last one at `refused_at`.
    `due_at` is set for an urgent one alone (`agent_hub.measuring.renewal.urgent`): when its first row is too old."""

    id: UUID
    run_id: UUID
    org_id: UUID
    kind: str
    cores: int
    refused: tuple[UUID, ...]
    refused_at: datetime | None
    due_at: datetime | None = None


@dataclass(frozen=True)
class Placement:
    """One VM of a job: the device that hosts it and the number of the placement."""

    job_id: UUID
    device_id: UUID
    number: int


@dataclass(frozen=True)
class Placed:
    """A placed job as the hub watches it (`rules.silent`)."""

    placement: Placement
    placed_at: datetime
    started_at: datetime | None


def lock(connection: Connection, repo_id: UUID) -> None:
    """Hold the starts of a repository until the transaction ends: what the holder reads next of its runs stays so."""
    connection.execute("SELECT pg_advisory_xact_lock(%s::int4, hashtext(%s))", (LOCK, str(repo_id)))


def start(
    connection: Connection,
    *,
    org_id: UUID,
    repo_id: UUID,
    head: str,
    lists: Sequence[str],
    now: datetime,
    person: UUID | None = None,
    night: date | None = None,
    beside: Sequence[tuple[UUID, str]] = (),
) -> Started:
    """Start a run of the repository at `head`, by hand (`person`), for a night or, without both, to renew rows before
    they are too old (`agent_hub.measuring.renewal`); `lists` are the blob IDs of its two lists at that commit, `beside`
    the repositories its VMs need next to it, each with its commit. While one runs, the start joins it; a night that had
    its run already gets no second one. The job `measuring.plan` plans its VMs."""
    lock(connection, repo_id)
    held = connection.execute(
        "SELECT id FROM hub.measuring_run WHERE repo_id = %s AND (ended_at IS NULL OR night = %s)"
        " ORDER BY ended_at NULLS FIRST LIMIT 1",
        (repo_id, night),
    ).fetchone()
    if held is not None:
        return Started(held[0], joined=True)
    run_id = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.measuring_run"
        " (id, org_id, repo_id, head, lists, night, started_by, state, created_at, beside, beside_heads)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s::text[])",
        (
            *(run_id, org_id, repo_id, head, list(lists), night, person, rules.LISTING, now),
            [ident for ident, _head in beside],
            [commit for _ident, commit in beside],
        ),
    )
    return Started(run_id, joined=False)


def planned(connection: Connection, run_id: UUID, jobs: Sequence[Planned], now: datetime) -> bool:
    """The VMs of a run and their rows, planned from the lists of its commit; a run without any VM fails. False when the
    run does not wait for its plan."""
    run = _run(connection, run_id)
    if run is None or run[2] != rules.LISTING:
        return False
    if not jobs:
        _set(connection, run_id, rules.FAILED, "lists_empty", now)
        return True
    _insert_jobs(connection, run[1], run_id, jobs, now)
    _set(connection, run_id, rules.MEASURING, None, now)
    return True


def unplanned(connection: Connection, run_id: UUID, reason: str, now: datetime) -> bool:
    """End a run that cannot be planned; False when it does not wait for its plan."""
    run = _run(connection, run_id)
    if run is None or run[2] != rules.LISTING:
        return False
    _set(connection, run_id, rules.FAILED, reason, now)
    return True


class Publishing(Exception):
    """The run cannot be stopped any more: its VMs have ended and the hub writes its pull request."""


def stop(connection: Connection, run_id: UUID, person: UUID, now: datetime, *, org_id: UUID) -> list[UUID] | None:
    """Stop a run of the organization by hand; None when it is unknown there or ended already. Its open jobs end
    `unfinished`; the answer names the devices that hold a VM of it, which end that VM. The state `publishing` is the
    hub's claim on the run until it ends, also after a restart, so no pull request is written for a stopped run."""
    run = _run(connection, run_id)
    if run is None or run[1] != org_id:
        return None
    if run[2] == rules.PUBLISHING:
        raise Publishing
    devices = _end_jobs(connection, run_id, rules.STOPPED, now)
    done = connection.execute(
        f"UPDATE hub.measuring_run SET state = %s, stopped_by = %s, ended_at = %s WHERE id = %s {_STOOD}",
        (rules.STOPPED, person, now, run_id),
    )
    _ended_still(connection, done, run_id, now)
    return devices


def overtaken(connection: Connection, repo_id: UUID, run_id: UUID, now: datetime) -> list[UUID] | None:
    """End a run that renews a few rows (`agent_hub.measuring.renewal`) for the run of the night, which the caller
    starts in the same transaction; the devices that hold a VM of it, as `stop` names them. None, and nothing done, for
    any other run, for one that has ended and for one whose pull request the hub writes."""
    lock(connection, repo_id)
    found = connection.execute(
        "SELECT 1 FROM hub.measuring_run WHERE id = %s AND ended_at IS NULL AND state <> %s AND night IS NULL"
        " AND started_by IS NULL FOR UPDATE",
        (run_id, rules.PUBLISHING),
    ).fetchone()
    if found is None:
        return None
    devices = _end_jobs(connection, run_id, rules.NIGHT_BEGAN, now)
    _set(connection, run_id, rules.FAILED, rules.NIGHT_BEGAN, now)
    return devices


def unsourced(
    connection: Connection, job_id: UUID, placement: int, lacks: UUID, why: str, *, now: datetime
) -> list[UUID] | None:
    """A placed VM cannot get the source of the repository `lacks`, for the reason `why`, and so no later VM of its run
    can: keep both at the run and end its jobs but for the VMs that have their source, whose results count as ever. The
    next `settle` moves the run on. The devices that hold an ended VM, as `stop` names them; None, and nothing done,
    when the job is not placed so any more. That is read under the lock of the run, which `settle` needs to move it on:
    while this VM is placed, the run has no job of its next state that the failure could end."""
    found = connection.execute("SELECT run_id FROM hub.measuring_job WHERE id = %s", (job_id,)).fetchone()
    run = None if found is None else _run(connection, found[0])
    if run is None or run[2] not in (rules.MEASURING, rules.ENTERING):
        return None
    placed = connection.execute(
        "SELECT 1 FROM hub.measuring_job WHERE id = %s AND attempts = %s AND state = 'placed' FOR UPDATE",
        (job_id, placement),
    ).fetchone()
    if placed is None:
        return None
    connection.execute("UPDATE hub.measuring_run SET lacks = %s, lacks_why = %s WHERE id = %s", (lacks, why, run[0]))
    devices = _end_jobs(connection, run[0], rules.SOURCE_MISSING, now, but=_SOURCED)
    page_changed(connection, run[1])
    return devices


def _end_jobs(connection: Connection, run_id: UUID, reason: str, now: datetime, *, but: str = "false") -> list[UUID]:
    """End the open jobs of a run without a result, `but` those this condition names; the devices that hold a VM of
    one that ended."""
    ended = connection.execute(
        f"UPDATE hub.measuring_job AS j SET state = %s, reason = %s, ended_at = %s, {_LEFT}"
        f" WHERE run_id = %s AND ended_at IS NULL AND NOT {but} RETURNING device_id",
        (rules.UNFINISHED, reason, now, run_id),
    ).fetchall()
    return sorted({row[0] for row in ended if row[0] is not None})


def ended(connection: Connection, at: datetime) -> list[UUID]:
    """The organizations with a run that ended at exactly this time, or a VM of a run under way that did, as after a
    `settle` and a `give_up` of it."""
    rows = connection.execute(
        "SELECT org_id FROM hub.measuring_run WHERE ended_at = %(at)s UNION SELECT j.org_id FROM hub.measuring_run r"
        " JOIN hub.measuring_job j ON j.run_id = r.id WHERE r.ended_at IS NULL AND j.ended_at = %(at)s ORDER BY 1",
        {"at": at},
    ).fetchall()
    return [row[0] for row in rows]


def waiting(
    connection: Connection,
    limit: int,
    held_since: datetime | None = None,
    urgent: tuple[str, Mapping[str, Any]] = NONE_URGENT,
) -> list[Job]:
    """The jobs that wait for a device: first the urgent ones, the one whose row is too old first before the others,
    then those that enter the results of a finished run, so that no run waits for the tests of another one. The others
    come run by run, the one that had its turn longest ago first (`_TURNS`): a repository has one run under way, so
    these are the repositories, and the caller takes them in turn (`agent_hub.measuring.place`). Within a run the job
    whose oldest row is oldest comes first (`_AGES`), then the longest. At most `limit` of the same run, kind and size
    that the same devices refused after `held_since`: the same devices take them, so many that find none never hide one
    that fits. The urgent ones count for themselves, as they may take other devices. `urgent` is the statement that
    names them (`job_id`, `due_at`) with its values, part of this one."""
    named, values = urgent
    rows = connection.execute(
        f"WITH urgent AS ({named}), turns AS ({_TURNS}), ages AS ({_AGES})"
        " SELECT id, run_id, org_id, kind, cores, refused, refused_at, due_at FROM (SELECT j.*, u.due_at, t.turn_at,"
        " a.oldest, row_number() OVER (PARTITION BY j.run_id, j.kind, j.cores,"
        " CASE WHEN j.refused_at > %(held_since)s::timestamptz THEN j.refused ELSE '{}' END, u.due_at IS NOT NULL"
        " ORDER BY u.due_at, a.oldest NULLS LAST, j.seconds DESC, j.id) AS place"
        " FROM hub.measuring_job j LEFT JOIN urgent u ON u.job_id = j.id LEFT JOIN turns t ON t.run_id = j.run_id"
        " LEFT JOIN ages a ON a.job_id = j.id WHERE j.state = 'waiting') w"
        " WHERE place <= %(limit)s ORDER BY due_at NULLS LAST, kind = %(enter)s DESC, turn_at NULLS FIRST, run_id,"
        " oldest NULLS LAST, seconds DESC, id",
        {**values, "held_since": held_since, "limit": limit, "enter": rules.ENTER},
    ).fetchall()
    return [Job(row[0], row[1], row[2], row[3], row[4], tuple(row[5]), row[6], row[7]) for row in rows]


def _limits(now: datetime) -> dict[str, Any]:
    """The values `_LATE` asks for."""
    return {"enter": rules.ENTER, "entered": now - rules.ENTERED_WITHIN, "measured": now - rules.MEASURED_WITHIN}


def place(connection: Connection, job_id: UUID, device_id: UUID, now: datetime, session_id: UUID) -> Placement | None:
    """Place a waiting job on a device, for the session its VM belongs to and is billed to; None when it does not wait
    any more, when its run is past its last limit `now`, however long ago the caller read the job (`give_up` ends it),
    or while another transaction holds it: a stop may wait for the placement lock the caller holds."""
    placed = connection.execute(
        "UPDATE hub.measuring_job SET state = %(placed)s, device_id = %(device)s, placed_at = %(now)s,"
        " session_id = %(session)s, attempts = attempts + 1, reason = NULL"
        " WHERE id = (SELECT j.id FROM hub.measuring_job j JOIN hub.measuring_run r ON r.id = j.run_id"
        f" WHERE j.id = %(job)s AND j.state = 'waiting' AND NOT {_LATE} FOR UPDATE OF j SKIP LOCKED)"
        " RETURNING attempts",
        {
            **_limits(now),
            "placed": rules.PLACED,
            "device": device_id,
            "now": now,
            "session": session_id,
            "job": job_id,
        },
    ).fetchone()
    return None if placed is None else Placement(job_id, device_id, placed[0])


def open_rows(connection: Connection, job_id: UUID) -> list[tuple[str, str]]:
    """The rows `(list, entry)` of a job that have no report yet: what its VM has to do, also after a loss."""
    rows = connection.execute(
        "SELECT list, entry FROM hub.measuring_row WHERE job_id = %s AND report IS NULL ORDER BY list, entry", (job_id,)
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def results(connection: Connection, job_id: UUID) -> list[tuple[str, str]]:
    """The reports `(list, line)` a job enters: what its VM gives to the repository's scripts."""
    rows = connection.execute(
        "SELECT list, report FROM hub.measuring_row WHERE enter_job_id = %s ORDER BY list, entry", (job_id,)
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def claim(
    connection: Connection, placement: Placement, ident: UUID, now: datetime
) -> Literal["first", "again", "lost"] | None:
    """The device starts the VM of a job placed on it; only then may it obtain the VM. The same `ident` again is the
    same start, sent again (`again`). Another one is a runner that restarted: the VM of the first start is `lost`, and
    nothing starts here. None, and nothing changed, when the job is not placed there as `placement` says."""
    held = _held(connection, placement)
    if held is None:
        return None
    if held.claim is None:
        connection.execute(
            "UPDATE hub.measuring_job SET claim = %s, started_at = %s WHERE id = %s", (ident, now, placement.job_id)
        )
        return "first"
    if held.claim == ident:
        return "again"
    _lose(connection, placement, held.losses, "runner_restarted", now)
    return "lost"


def started(connection: Connection, placement: Placement, ident: UUID) -> bool:
    """Whether the job is placed right now as `placement` says and its device started it with this `ident`."""
    held = _held(connection, placement)
    return held is not None and held.claim == ident


def finished(
    connection: Connection,
    placement: Placement,
    rows: Sequence[Report],
    now: datetime,
    changes: Sequence[Change] = (),
) -> bool:
    """The VM of a job did its work, whatever its results are: keep them and the lines it changed, and end the job.
    False for a report that does not fit, also for a job its device has not started: it has no VM."""
    held = _held(connection, placement)
    if held is None or held.claim is None:
        return False
    _keep(connection, placement.job_id, rows, now)
    _change(connection, placement.job_id, changes)
    _end(connection, placement.job_id, rules.DONE, None, now)
    return True


def lost(
    connection: Connection,
    placement: Placement,
    reason: str,
    now: datetime,
    rows: Sequence[Report] = (),
    *,
    left: bool = False,
) -> bool:
    """The platform lost the VM of a job, after it finished `rows`: the job is done when every row has its report, else
    it waits for its one repetition or ends `unfinished` (`rules.after_loss`). False as for `finished`. `left` when the
    hub gives the VM up without a word of its device, which may still run it (`_LEFT`)."""
    held = _held(connection, placement)
    if held is None or held.claim is None:
        return False
    if left:
        connection.execute(f"UPDATE hub.measuring_job SET {_LEFT} WHERE id = %s", (placement.job_id,))
    _keep(connection, placement.job_id, rows, now)
    _lose(connection, placement, held.losses, reason, now)
    return True


def refused(
    connection: Connection, placement: Placement, reason: str, now: datetime, *, unstarted: bool = False
) -> bool:
    """The device gives the job back without a VM: nothing ran, so nothing is lost, and the job waits for another
    device. False for a report that does not fit, and with `unstarted` for a job its device has started. The `reason`
    stays beside the time of the refusal (`refused_why`) when the job is placed again."""
    held = _held(connection, placement)
    if held is None or (unstarted and held.claim is not None):
        return False
    connection.execute(
        "UPDATE hub.measuring_job SET state = %s, device_id = NULL, placed_at = NULL, claim = NULL, started_at = NULL,"
        " reason = %s, refused = array_append(array_remove(refused, %s), %s), refused_at = %s, refused_why = %s"
        " WHERE id = %s",
        (rules.WAITING, reason, placement.device_id, placement.device_id, now, reason, placement.job_id),
    )
    return True


def watched(connection: Connection) -> list[Placed]:
    """Every placed job, the oldest first."""
    rows = connection.execute(
        "SELECT id, device_id, attempts, placed_at, started_at FROM hub.measuring_job WHERE state = 'placed'"
        " ORDER BY placed_at, id"
    ).fetchall()
    return [Placed(Placement(*row[:3]), row[3], row[4]) for row in rows]


def give_up(connection: Connection, now: datetime) -> int:
    """End the waiting jobs whose run is past its last limit (`rules.MEASURED_WITHIN`, `rules.ENTERED_WITHIN`), and
    those that waited `rules.NO_ROOM` without a VM of their organization started meanwhile; their number. A VM the
    platform lost afterwards is such a VM, a placement nobody started, or a device refused, is none. A job another
    transaction holds is left to the next pass."""
    done = connection.execute(
        f"WITH given_up AS (SELECT j.id, CASE WHEN {_LATE} THEN %(too_late)s ELSE %(no_device)s END AS reason"
        " FROM hub.measuring_job j JOIN hub.measuring_run r ON r.id = j.run_id"
        f" WHERE j.state = 'waiting' AND ({_LATE} OR (j.waits_since <= %(since)s AND NOT EXISTS"
        " (SELECT FROM hub.measuring_job p WHERE p.org_id = j.org_id AND p.started_at > %(since)s) AND NOT EXISTS"
        " (SELECT FROM hub.measuring_job l WHERE l.org_id = j.org_id AND l.lost_started_at > %(since)s)))"
        " FOR UPDATE OF j SKIP LOCKED)"
        " UPDATE hub.measuring_job j SET state = %(state)s, reason = g.reason, ended_at = %(now)s"
        " FROM given_up g WHERE j.id = g.id",
        {
            **_limits(now),
            "too_late": rules.TOO_LATE,
            "no_device": rules.NO_DEVICE,
            "since": now - rules.NO_ROOM,
            "state": rules.UNFINISHED,
            "now": now,
        },
    )
    return done.rowcount


def settle(connection: Connection, now: datetime) -> list[UUID]:
    """Move every run on whose jobs have all ended (`rules.following`); their IDs. A run another transaction holds is
    left to the next pass."""
    runs = connection.execute(
        "SELECT r.id, r.org_id, r.state FROM hub.measuring_run r WHERE r.ended_at IS NULL"
        " AND r.state IN ('measuring', 'entering') AND NOT EXISTS"
        " (SELECT FROM hub.measuring_job j WHERE j.run_id = r.id AND j.ended_at IS NULL)"
        " ORDER BY r.created_at, r.id FOR UPDATE OF r SKIP LOCKED"
    ).fetchall()
    for run_id, org_id, state in runs:
        _advance(connection, (run_id, org_id, state), now)
    return [run[0] for run in runs]


def wrote(connection: Connection, run_id: UUID, commit_sha: str) -> None:
    """Keep the commit the hub wrote for a run whose pull request is not there yet, so that the next pass knows it
    (`writer.Proposal`)."""
    connection.execute(
        "UPDATE hub.measuring_run SET commit_sha = %s WHERE id = %s AND state = 'publishing'", (commit_sha, run_id)
    )


def published(
    connection: Connection, run_id: UUID, commit_sha: str, number: int, now: datetime, *, text: str, again: datetime
) -> bool:
    """The hub wrote the commit and the pull request of the run; False when the run does not wait for them. The `text`
    of the pull request is kept to be sent once more from `again` on (`told`)."""
    done = connection.execute(
        "UPDATE hub.measuring_run SET state = %s, commit_sha = %s, number = %s, ended_at = %s, text_sha = %s,"
        f" open_text = %s, text_again_at = %s WHERE id = %s AND state = 'publishing' {_STOOD}",
        (rules.DONE, commit_sha, number, now, commit_sha, text, again, run_id),
    )
    _ended_still(connection, done, run_id, now)
    return done.rowcount == 1


def refreshed(connection: Connection, run_id: UUID, commit_sha: str, text: str, *, follows: str, base: str) -> bool:
    """Keep the newer commit the hub wrote for the open pull request of an ended run, before the branch moves to it: by
    it the pull request stays the hub's own (`agent_hub.prflow.measured`). `follows` is the head of the branch it
    follows and `base` the head of develop it is written on; `text`, what the pull request has to say of exactly this
    commit, is open until `told`. False, and nothing kept, when the run no longer has `follows` as its commit: another
    pass kept one meanwhile, and the branch may be there already."""
    done = connection.execute(
        "UPDATE hub.measuring_run SET commit_sha = %s, follows_sha = %s, text_base = %s, text_sha = %s, open_text = %s,"
        " text_again_at = NULL WHERE id = %s AND state = 'done' AND commit_sha = %s",
        (commit_sha, follows, base, commit_sha, text, run_id, follows),
    )
    return done.rowcount == 1


def told(connection: Connection, run_id: UUID, commit_sha: str, now: datetime, again: datetime) -> None:
    """GitHub took the text of this commit of the run. The first time it is kept, to be sent once more from `again` on:
    a pass that was overtaken may have an older text under way, which GitHub would keep when it arrives last. Once that
    time came and it was sent again, nothing is open any more; before that, a second pass with the same text changes
    nothing. It is the first time while `text_base` is kept, also beside a time an earlier commit left
    (`dfx_app.pending.OPEN`)."""
    connection.execute(
        "UPDATE hub.measuring_run SET text_base = NULL,"
        f" text_sha = CASE WHEN {_FIRST} THEN text_sha END,"
        f" open_text = CASE WHEN {_FIRST} THEN open_text END,"
        f" text_again_at = CASE WHEN {_FIRST} THEN %s::timestamptz END"
        " WHERE id = %s AND commit_sha = %s AND text_sha = commit_sha"
        f" AND ({_FIRST} OR text_again_at <= %s)",
        (again, run_id, commit_sha, now),
    )


def unpublished(connection: Connection, run_id: UUID, reason: str, now: datetime) -> bool:
    """The hub gave up writing the pull request of the run, which fails and so holds no later start; its results stay.
    False when the run does not wait for it."""
    failed = connection.execute(
        "UPDATE hub.measuring_run SET state = %s, reason = %s, ended_at = %s WHERE id = %s AND state = 'publishing'"
        f" {_STOOD}",
        (rules.FAILED, reason, now, run_id),
    )
    _ended_still(connection, failed, run_id, now)
    return failed.rowcount == 1


Run = tuple[UUID, UUID, str]
"""A run that has not ended: its ID, its organization and its state."""


@dataclass(frozen=True)
class _Held:
    """A placed job whose row this transaction holds."""

    losses: int
    claim: UUID | None


def _run(connection: Connection, run_id: UUID) -> Run | None:
    """The run, its row locked; None for an unknown or ended one."""
    found = connection.execute(
        "SELECT id, org_id, state FROM hub.measuring_run WHERE id = %s AND ended_at IS NULL FOR UPDATE", (run_id,)
    ).fetchone()
    return None if found is None else (found[0], found[1], found[2])


def _held(connection: Connection, placement: Placement) -> _Held | None:
    """The job when it is placed right now as `placement` says, its row locked. A stopped run has no placed job."""
    found = connection.execute(
        "SELECT losses, claim FROM hub.measuring_job"
        " WHERE id = %s AND device_id = %s AND attempts = %s AND state = 'placed' FOR UPDATE",
        (placement.job_id, placement.device_id, placement.number),
    ).fetchone()
    return None if found is None else _Held(*found)


def _keep(connection: Connection, job_id: UUID, rows: Sequence[Report], now: datetime) -> None:
    """Keep the finished rows of a job, each once: a row that has its report, one of another job and one the hub cannot
    keep (`rules.fits`) change nothing."""
    first: dict[tuple[str, str], Report] = {}
    for row in rows:
        if storable(row.entry) and rules.fits(row.line, row.verdict):
            first.setdefault((row.list, row.entry), row)
    if not first:
        return
    kept = list(first.values())
    connection.execute(
        "UPDATE hub.measuring_row AS r SET report = n.report, verdict = n.verdict, at = %s,"
        " milliseconds = n.milliseconds FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::float8[])"
        " AS n(list, entry, report, verdict, milliseconds)"
        " WHERE r.job_id = %s AND r.list = n.list AND r.entry = n.entry AND r.report IS NULL",
        (
            now,
            [row.list for row in kept],
            [row.entry for row in kept],
            [row.line for row in kept],
            [row.verdict for row in kept],
            [rules.duration(row.milliseconds) for row in kept],
            job_id,
        ),
    )


def _change(connection: Connection, job_id: UUID, changes: Sequence[Change]) -> None:
    """Keep the lines the VM of a job changed, of the rows that job enters. A row without one was left as it was by the
    repository's script."""
    kept = [one for one in changes if storable(one.entry) and rules.replaces(one.was, one.becomes)]
    if kept:
        connection.execute(
            "UPDATE hub.measuring_row AS r SET was = n.was, becomes = n.becomes"
            " FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[]) AS n(list, entry, was, becomes)"
            " WHERE r.enter_job_id = %s AND r.list = n.list AND r.entry = n.entry AND r.was IS NULL",
            (
                [one.list for one in kept],
                [one.entry for one in kept],
                [one.was for one in kept],
                [one.becomes for one in kept],
                job_id,
            ),
        )


def _lose(connection: Connection, placement: Placement, losses: int, reason: str, now: datetime) -> None:
    """One more loss of a job this transaction holds. When its VM started is kept for the repetition as well
    (`lost_started_at`): it was a turn of its organization (`give_up`)."""
    rows = connection.execute(
        "SELECT count(*), count(report) FROM hub.measuring_row WHERE job_id = %s", (placement.job_id,)
    ).fetchone()
    assert rows is not None
    # the job that enters the results has no rows, so its loss is never complete
    state = rules.after_loss(losses + 1, complete=rows[0] > 0 and rows[0] == rows[1])
    if state == rules.WAITING:
        connection.execute(
            "UPDATE hub.measuring_job SET state = %s, device_id = NULL, placed_at = NULL, claim = NULL,"
            " lost_started_at = started_at, started_at = NULL, reason = %s, losses = losses + 1, waits_since = %s"
            " WHERE id = %s",
            (state, reason, now, placement.job_id),
        )
        return
    connection.execute("UPDATE hub.measuring_job SET losses = losses + 1 WHERE id = %s", (placement.job_id,))
    _end(connection, placement.job_id, state, reason, now)


def _end(connection: Connection, job_id: UUID, state: str, reason: str | None, now: datetime) -> None:
    connection.execute(
        "UPDATE hub.measuring_job SET state = %s, reason = %s, ended_at = %s WHERE id = %s",
        (state, reason, now, job_id),
    )


def _set(connection: Connection, run_id: UUID, state: str, reason: str | None, now: datetime) -> None:
    """Move a run to its next state; `failed` ends it."""
    done = connection.execute(
        f"UPDATE hub.measuring_run SET state = %s, reason = %s, ended_at = %s WHERE id = %s {_STOOD}",
        (state, reason, now if state == rules.FAILED else None, run_id),
    )
    _ended_still(connection, done, run_id, now)


def page_changed(connection: Connection, org_id: UUID) -> None:
    """The organization's browsers read the page of the runs again once this transaction is committed, at every hub
    process (`agent_hub.stream.bus.tell`); for the few changes of a standstill and a missing source alone."""
    tell(connection, Published(Audience("org", org_id), FRAME, {"org_id": str(org_id), "measuring": True}))


def _ended_still(connection: Connection, done: psycopg.Cursor[Any], run_id: UUID, now: datetime) -> None:
    """Tell the page of a run that ended while it stood still (`_STOOD`), and whoever was told of its standstill, which
    ended with it."""
    found = done.fetchone()
    if found is not None and found[1]:
        page_changed(connection, found[0])
        tell_rows(connection, standstill_over_rule(connection, run_id, now))


def _insert_jobs(connection: Connection, org_id: UUID, run_id: UUID, jobs: Sequence[Planned], now: datetime) -> None:
    """The VMs of a run and their rows, `rules.MAX_ROWS` per statement."""
    placed = [(uuid7(), job) for job in jobs]
    for some in batched(placed, rules.MAX_ROWS):
        connection.execute(
            "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, cores, seconds, waits_since)"
            " SELECT n.id, %s, %s, n.kind, 'waiting', n.cores, n.seconds, %s"
            " FROM unnest(%s::uuid[], %s::text[], %s::int[], %s::float8[]) AS n(id, kind, cores, seconds)",
            (
                org_id,
                run_id,
                now,
                [ident for ident, _job in some],
                [job.kind for _ident, job in some],
                [job.cores for _ident, job in some],
                [job.seconds for _ident, job in some],
            ),
        )
    for rows in batched(((ident, *row) for ident, job in placed for row in job.rows), rules.MAX_ROWS):
        connection.execute(
            "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id)"
            " SELECT %s, %s, n.list, n.entry, n.job_id FROM unnest(%s::uuid[], %s::text[], %s::text[])"
            " AS n(job_id, list, entry)",
            (org_id, run_id, [row[0] for row in rows], [row[1] for row in rows], [row[2] for row in rows]),
        )


def _advance(connection: Connection, run: Run, now: datetime) -> None:
    """Move a run on whose jobs have all ended (`rules.following`); `entering` gets its jobs here. One that fails after
    the hub ended jobs of its present state for a missing source fails for that (`unsourced`)."""
    run_id, org_id, state = run
    found = connection.execute("SELECT kind, state, reason FROM hub.measuring_job WHERE run_id = %s", (run_id,))
    jobs, lacking = [], False
    for kind, ended_as, why in found.fetchall():
        jobs.append((kind, ended_as))
        lacking |= why == rules.SOURCE_MISSING and (kind == rules.ENTER) == (state == rules.ENTERING)
    measured = connection.execute(
        "SELECT EXISTS (SELECT FROM hub.measuring_row WHERE run_id = %s AND report IS NOT NULL)", (run_id,)
    ).fetchone()
    assert measured is not None
    following, reason = rules.following(state, jobs, measured=measured[0])
    if following == rules.FAILED and lacking:
        reason = rules.SOURCE_MISSING
    _set(connection, run_id, following, reason, now)
    if following == rules.ENTERING:
        _enter(connection, org_id, run_id, now)


def _enter(connection: Connection, org_id: UUID, run_id: UUID, now: datetime) -> None:
    """The VMs that enter the results of a run, each at most `rules.MAX_ROWS` of them (ADR-1191): the lines of a list do
    not depend on each other, so each VM enters its own into the list of the measured commit."""
    rows = connection.execute(
        "SELECT list, entry FROM hub.measuring_row WHERE run_id = %s AND report IS NOT NULL ORDER BY list, entry",
        (run_id,),
    ).fetchall()
    for some in batched(rows, rules.MAX_ROWS):
        ident = uuid7()
        connection.execute(
            "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, cores, seconds, waits_since)"
            " VALUES (%s, %s, %s, %s, 'waiting', %s, 0, %s)",
            (ident, org_id, run_id, rules.ENTER, SMALL_CORES, now),
        )
        connection.execute(
            "UPDATE hub.measuring_row AS r SET enter_job_id = %s FROM unnest(%s::text[], %s::text[]) AS n(list, entry)"
            " WHERE r.run_id = %s AND r.list = n.list AND r.entry = n.entry",
            (ident, [row[0] for row in some], [row[1] for row in some], run_id),
        )
