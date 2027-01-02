"""A measuring run that stands still is noticed (ADR-2852 point 20): once a minute by the job `measuring.night`
(`agent_hub.measuring.jobs`), and its end right after the event that moved the run (`agent_hub.measuring.signals`).

A run under way stands still once nothing moved it for `rules.STANDS`. What moved it, all from the hub's own rows:

- its start, its plan and the VMs it got to enter its results (`created_at`, `waits_since`);
- a VM of it that is there, that ended after its start or that the platform lost;
- the end of its last VM, also of one the hub gave up without a start, once it waits for its pull request
  (`publishing`): that end moved it on, so the time before it says nothing about the pull request;
- while it measures or enters, the same of **any** VM of its organization: such a run waits for its turn within the
  bounds (`agent_hub.measuring.place`), however long that takes.

A VM is there once its device asked for its source (`hub.measuring_source`, `asked_at`): the device does so only from
the VM it obtained. The claim before it (`started_at`) moves nothing, since the device can still refuse the VM for lack
of room. Neither does a placement a device refused or never started, nor one that a stop of its run ended between the
claim and the VM, nor, while the run still has VMs to wait for, one the hub gave up without a start. Each event counts
by its own time, however long ago the VM started: after a loss the job waits again since then (`waits_since`), or it
ended.

The hub writes the standstill once into the row of the run: since when nothing moved it (`stands_since`), when the hub
noticed (`stands_at`) and why, as far as it knew then (`stands_why`). It empties the three once the run moved again;
`hub.row_history` keeps them (E-66) and both steps are in the audit. A run that ends stands still no more: its row keeps
the three beside `ended_at`, and no reader shows them. The person responsible for the task of the organization's runs is
told once per standstill (`agent_hub.notifications.rules.standstill_rule`), and whoever was told hears once that it is
over, because the run moved again or ended (`standstill_over_rule`; the end of a run in `store._ended_still`). Every one
of these changes goes to the organization's browsers as the frame `pulls` with `measuring` true, and the page of the
runs reads them again.

The transaction of the change sends that frame and the frame of the notice itself (`agent_hub.stream.bus.tell`): with
its commit they reach every hub process, and without it none. So a process that stops right after the commit has nothing
left to send, and a change is never kept untold: what fails is rolled back whole and done by the next look.

A begin is that time passed, so only the job finds it (`watch`). An end is an event the hub stores itself, so the hub
judges the runs of the organization after the commit of each such event (`moved`), on the notification worker and never
in a device's request; without a standstill or a kept error that is one statement. The job does the same after the
commit of a begin, for an event that committed while the begin was written. The job leaves a movement younger than
`SETTLES` to that look; an older one it missed the job ends, and logs each as a defect of the event path
(`MISSED_METRIC`, E-105).

A pass is one statement over the runs under way. It takes no lock and writes nothing; only for a run whose standstill
begins or is over a transaction of its own follows, which waits for no lock: a run or an audit chain another transaction
holds is left to the next pass. An error while it looks for the reason costs the reason alone. An error while it writes
is logged and kept at the run with its code and since when (`stands_failed`, `stands_failed_at`), for the page and the
tool; the next write that works empties both, as does a look that finds nothing to write, also the one after an event.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditHeld, AuditRow, try_append_audits
from agent_hub.centralbuilds.store import owners
from agent_hub.db.pool import transaction
from agent_hub.measuring import place, rules, settings, store
from agent_hub.notifications.rules import standstill_over_rule, standstill_rule, tell_rows
from agent_hub.scheduler import load

LOG = logging.getLogger("agent_hub.measuring")
MISSED_METRIC = "agent_measuring_standstill_missed_total"
"""One per end of a standstill the job wrote instead of the event path (`watch`)."""
SETTLES = timedelta(seconds=15)
"""How long the job leaves a movement to the event path, whose work follows the commit on the notification worker: well
above a pass of `measuring.place`, which may move a run on only then (`place.PASS_SECONDS`), and `place.RETRY_SECONDS`
together."""
NO_TASK, NO_DEVICE = "no_task", "no_device"
NOT_STARTED, NOT_PLACED, VM_SILENT = "not_started", rules.NOT_PLACED, "vm_silent"
NO_ORDER, UNKNOWN = rules.NO_ORDER, "unknown"
WITHOUT_VMS = {rules.LISTING: "not_planned", rules.PUBLISHING: "not_published"}
"""The reasons of the states in which a run waits for no VM."""
_ASKED = "v.job_id = j.id AND v.placement = j.attempts"
_THERE = f"hub.measuring_source v ON {_ASKED}"
"""The proof that the VM of the job `j` is there: its device asked for its source (`measuring.sources.ask`)."""
_ORG_MOVED = (
    "greatest("
    "(SELECT max(j.waits_since) FROM hub.measuring_job j WHERE j.org_id = r.org_id AND j.lost_started_at IS NOT NULL),"
    " (SELECT j.ended_at FROM hub.measuring_job j WHERE j.org_id = r.org_id AND j.started_at IS NOT NULL"
    f" AND j.ended_at IS NOT NULL AND (j.reason IS NULL OR j.reason NOT IN ('{rules.STOPPED}', '{rules.NIGHT_BEGAN}')"
    f" OR EXISTS (SELECT FROM hub.measuring_source v WHERE {_ASKED})) ORDER BY j.ended_at DESC LIMIT 1),"
    " (SELECT max(v.asked_at) FROM hub.measuring_source v WHERE v.org_id = r.org_id))"
)
"""When a VM of the organization of the run `r` was lost for its repetition, ended or was there last: one entry of an
index each (`measuring_job_lost_at`, `measuring_job_vm_ended`, `measuring_source_there`), at any number of runs. A stop
and a night that takes over end every open job of their run (`store._end_jobs`), also one whose device claimed it and
had no VM yet. Such an end is passed over: of one run at most as many as it may have placed at the same time, of several
runs stopped one after the other those of each, until the last end of a VM that was there (F-PR5183: 2,000 of them)."""
_MOVED = (
    "SELECT r.id, r.org_id, r.state, r.stands_since, r.stands_failed, r.stands_failed_at,"
    " CASE WHEN r.created_at > %(since)s THEN r.created_at WHEN org.at > %(since)s THEN org.at"
    " ELSE greatest(r.created_at, org.at, (SELECT greatest(max(j.waits_since),"
    " max(j.ended_at) FILTER (WHERE j.started_at IS NOT NULL OR r.state = 'publishing'))"
    " FROM hub.measuring_job j WHERE j.run_id = r.id)) END, r.xmin::text"
    f" FROM hub.measuring_run r, LATERAL (SELECT CASE WHEN r.state IN ('measuring', 'entering') THEN {_ORG_MOVED} END"
    " AS at) org WHERE r.ended_at IS NULL"
)
"""The runs under way, at most one per repository (`measuring_run_active`), when something moved each last and the
version of its row. Only where nothing of the organization did within `rules.STANDS` are the VMs of the run read."""
_UNDER_WAY = _MOVED + " ORDER BY r.created_at, r.id"
_STANDING = (
    _MOVED + " AND r.org_id = %(org)s AND (r.stands_since IS NOT NULL OR r.stands_failed IS NOT NULL)"
    " ORDER BY r.created_at, r.id"
)
_HELD = _MOVED + " AND r.id = %(run)s FOR NO KEY UPDATE OF r SKIP LOCKED"
"""One of them, held for the write unless another transaction holds it."""
_STANDS = (
    "SELECT r.org_id, EXISTS (SELECT FROM hub.measuring_run s"
    " WHERE s.org_id = r.org_id AND s.ended_at IS NULL"
    " AND (s.stands_since IS NOT NULL OR s.stands_failed IS NOT NULL))"
    " FROM hub.measuring_run r WHERE r.id = coalesce(%(run)s::uuid,"
    " (SELECT j.run_id FROM hub.measuring_job j WHERE j.id = %(job)s::uuid))"
)
"""The organization of a run or of a job's run, and whether any run under way of the organization stands still or has
an error kept."""
_PLACED = (
    f"SELECT j.run_id, j.device_id::text, v.job_id IS NOT NULL FROM hub.measuring_job j LEFT JOIN {_THERE}"
    " WHERE j.org_id = %s AND j.state = 'placed' AND (v.job_id IS NOT NULL OR j.placed_at <= %s)"
)
"""The placed VMs of the organization that are there, and those their devices had long enough to start: one placed just
before the look kept nothing from moving."""
_REFUSED = (
    "SELECT coalesce(j.refused_why, j.reason), j.run_id = %(run)s FROM hub.measuring_job j"
    " JOIN hub.measuring_run r ON r.id = j.run_id WHERE r.org_id = %(org)s AND r.ended_at IS NULL"
    " AND j.ended_at IS NULL AND j.refused_at > %(moved)s"
    f" AND (j.run_id = %(run)s OR coalesce(j.refused_why, j.reason) <> '{rules.NO_ORDER}')"
    " ORDER BY j.run_id <> %(run)s, j.refused_at DESC, j.id LIMIT 1"
)
"""Why a VM of the run was given back last since something moved the run, and True; else why a device gave back one of
another run of the organization, and False: that the hub has no order for another repository says nothing about this
run. A refusal from before the column `refused_why` has its code in `reason` alone, until the next placement empties
it; then nobody knows who gave the VM back, and it says nothing about another run."""
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


@dataclass(frozen=True)
class Untold:
    """An error this process kept without its frame, by its code and since when; `sender` is the transaction that was to
    send the frame, while its answer is not there."""

    code: str | None
    since: datetime | None
    sender: str | None = None


_SENT = (
    "SELECT CASE WHEN %(sender)s::xid8 < pg_catalog.pg_snapshot_xmax(pg_catalog.pg_current_snapshot())"
    " THEN pg_catalog.pg_xact_status(%(sender)s::xid8) END"
)
"""Whether a transaction that is over was committed; null for one the database does not know (any more)."""
UNMARKED: tuple[int, tuple[Untold, ...]] = (0, ())
_UNTOLD: dict[UUID, tuple[int, tuple[Untold, ...]]] = {}
"""The errors of each run under way whose frame is missing (`_failing`): the one in its row, and one whose commit gave
no answer. It is read and set while the run is held (`_keep_code`); without that lock a look only takes away the marks
it sent the frame of, after its commit, and `watch` those of a run that ended. A look whose connection ended holds the
run no more and does not know it, so each look that sets the marks gives them a new generation and replaces only the
one it read (`_mark`); the generation stays also when no mark is left. So no two looks send the frame of the same
error, and none loses it. An error another hub replaced and put back reads as the one kept here, so the page may hear
of that one twice. A restart ends the open connections of its browsers, which then read the page anew, so nothing of it
is stored."""
_GENERATIONS = itertools.count(1)
_MARKS = threading.Lock()
"""Held for every read and every change of `_UNTOLD`."""


class Overtaken(Exception):
    """Another look set the marks of the run since this one read them: one of the two holds the run no more. This one
    is rolled back and left to a later look."""


@dataclass(frozen=True)
class Run:
    """A run under way as a pass read it; `failed` is the error that keeps the hub from writing its standstill, since
    `failed_at`. `version` is the one of its row (`xmin`): another look may have replaced the error and put it back,
    with the same time, and then only the version tells that it is newer."""

    id: UUID
    org_id: UUID
    state: str
    stands_since: datetime | None
    failed: str | None
    failed_at: datetime | None
    moved_at: datetime
    version: str


def _why(connection: store.Connection, run: Run, setting: settings.Setting | None, now: datetime, online: int) -> str:
    """Why nothing moved the run, by the first of these the hub's rows show: what its own VMs say comes before the VMs
    of other runs, which are the reason only where they take its turn, or where the devices give them back."""
    if run.state in WITHOUT_VMS:
        return WITHOUT_VMS[run.state]
    placed = connection.execute(_PLACED, (run.org_id, now - rules.NOT_STARTED)).fetchall()
    own = [there for run_id, _device, there in placed if run_id == run.id]
    if any(own):
        return VM_SILENT
    owner = None if setting is None else owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if setting is None or owner is None:
        return NO_TASK
    found = load.candidates(connection, owner["wg_id"], now, online, reserved_now=False)
    serving = place.serving(connection, found, (place.FEATURE,))
    if not serving:
        return NO_DEVICE
    # waiting checks alone are never the reason: a device without a measuring VM takes one of the guaranteed share all
    # the same (`measuring.place`), so only VMs that fill that share or are on every device keep the run from its turn
    turn = len(placed) < setting.bounds.guaranteed and not serving <= {device for _run, device, _there in placed}
    asked = {"run": run.id, "org": run.org_id, "moved": run.moved_at}
    refused = None if own else connection.execute(_REFUSED, asked).fetchone()
    if own or (refused is not None and (refused[1] or turn)):
        return NO_ORDER if refused is not None and refused[0] == NO_ORDER else NOT_STARTED
    others = VM_SILENT if any(there for _run, _device, there in placed) else NOT_STARTED
    return NOT_PLACED if turn else others


def _reason(
    connection: store.Connection, run: Run, setting: settings.Setting | None, now: datetime, online: int
) -> str:
    """`_why`, or `UNKNOWN` when it fails: what keeps the placement from working may fail here as well."""
    try:
        with connection.transaction():
            return _why(connection, run, setting, now, online)
    except Exception:
        LOG.exception("measuring: why run %s stands still could not be read", run.id)
        return UNKNOWN


def _audit(connection: store.Connection, action: str, run: Run, now: datetime, detail: dict[str, Any]) -> None:
    """The audit row of a step, its last statement; `AuditHeld`, which rolls the step back, while another transaction
    holds the chain."""
    row = AuditRow(
        at=now,
        actor_kind="hub",
        action=action,
        result="ok",
        org_id=run.org_id,
        target_kind="measuring_run",
        target_id=str(run.id),
        detail=detail,
    )
    if try_append_audits(connection, [row]) is None:
        raise AuditHeld


def _keep(connection: store.Connection, run: Run, stands: tuple[datetime, datetime, str] | tuple[None, ...]) -> None:
    """Write the standstill of a run, or that it has none, and with it that the hub can write it (`_failing`)."""
    connection.execute(
        "UPDATE hub.measuring_run SET stands_since = %s, stands_at = %s, stands_why = %s, stands_failed = NULL,"
        " stands_failed_at = NULL WHERE id = %s",
        (*stands, run.id),
    )
    store.page_changed(connection, run.org_id)


def _change(connection: store.Connection, run: Run, times: dict[str, Any], online: int) -> bool:
    """Write that the standstill of a run begins or is over, with its notice, and send the frames of both; False when
    nothing was written because the run changed since it was read or another transaction holds it. The reason is read
    before the run is held."""
    now: datetime = times["now"]
    begins = run.stands_since is None
    setting = settings.read(connection, run.org_id) if begins else None
    reason = _reason(connection, run, setting, now, online) if begins else UNKNOWN
    held = connection.execute(_HELD, {**times, "run": run.id}).fetchone()
    if held is None or Run(*held) != run:
        return False
    if not begins:
        tell_rows(connection, standstill_over_rule(connection, run.id, now))
        _keep(connection, run, (None, None, None))
        _audit(connection, "measuring_run.standstill_over", run, now, {})
        return True
    _keep(connection, run, (run.moved_at, now, reason))
    told = [] if setting is None else standstill_rule(connection, setting.task_id, run.id, now)
    tell_rows(connection, told)
    _audit(connection, "measuring_run.standstill", run, now, {"reason": reason, "told": bool(told)})
    return True


def _times(now: datetime) -> dict[str, Any]:
    return {"now": now, "since": now - rules.STANDS}


def _code(error: Exception) -> str:
    """The kind of an error as a code: its text may hold values of a row, so it stays in the log."""
    return _CAMEL.sub("_", type(error).__name__.strip("_")).lower()[:64]


def _keep_code(context: Any, run: Run, code: str | None, times: dict[str, Any], *, tells: bool) -> bool:
    """Write the code of `_failing`, and with `tells` the frame of the page in the same transaction, also for the same
    code while its frame is missing (`_UNTOLD`). Nothing is written, and False returned, while another transaction holds
    the run or once anything of it changed since this look read it: what another look kept is newer, and a movement may
    have ended what this one could not write. The marks of the missing frames name the transaction that sends this one
    before its commit and stay until its answer: whether that commit held, the next look that holds the run asks
    (`_marks`). `Overtaken`, which rolls the write back, where another look set the marks meanwhile."""
    with transaction(context.pool) as connection:
        held = connection.execute(_HELD, {**times, "run": run.id}).fetchone()
        if held is None or Run(*held) != run:
            return False
        generation, marks = _marks(connection, run.id)
        missing = tuple(mark for mark in marks if (mark.code, mark.since) == (run.failed, run.failed_at))
        if run.failed == code and not (tells and missing):
            return True
        [(since, sender)] = connection.execute(
            "UPDATE hub.measuring_run SET stands_failed = %(code)s, stands_failed_at = CASE WHEN %(code)s::text IS"
            " NOT NULL THEN coalesce(stands_failed_at, %(now)s::timestamptz) END WHERE id = %(run)s"
            " RETURNING stands_failed_at, pg_catalog.pg_current_xact_id()::text",
            {"code": code, "now": times["now"], "run": run.id},
        ).fetchall()
        if tells:
            store.page_changed(connection, run.org_id)
            marks = tuple(replace(mark, sender=sender) for mark in marks)
        else:  # before the commit, which may fail or lose its answer: then the error of before is still in the row
            marks = (*missing, Untold(code, since))
        _mark(run.id, generation, marks)
    if tells and marks:
        # another look may have set its own since the commit, or have read these: it finds that this commit held and
        # takes the same marks away, so their generation stays and that look goes on
        with _MARKS:
            if run.id in _UNTOLD:
                generation, marks = _UNTOLD[run.id]
                _UNTOLD[run.id] = (generation, tuple(mark for mark in marks if mark.sender != sender))
    return True


def _mark(run: UUID, generation: int, marks: tuple[Untold, ...]) -> int:
    """Replace the marks of the run a look read as `generation`, and return the new one. `Overtaken` where another look
    set them since: what that one settled never comes back, and what it marked is not lost."""
    with _MARKS:
        if _UNTOLD.get(run, UNMARKED)[0] != generation:
            raise Overtaken
        new = next(_GENERATIONS)
        _UNTOLD[run] = (new, marks)
    return new


def _marks(connection: store.Connection, run: UUID) -> tuple[int, tuple[Untold, ...]]:
    """The errors of the run whose frame is missing, while it is held, and their generation. One whose frame a
    transaction was to send is missing unless that commit held, also where its answer was lost: the transaction held
    the run, so it is over."""
    with _MARKS:
        generation, marks = _UNTOLD.get(run, UNMARKED)
    senders = {mark.sender for mark in marks if mark.sender is not None}
    if not senders:
        return generation, marks
    sent = {sender for sender in senders if connection.execute(_SENT, {"sender": sender}).fetchone() == ("committed",)}
    marks = tuple(replace(mark, sender=None) for mark in marks if mark.sender not in sent)
    return _mark(run, generation, marks), marks


def _failing(context: Any, run: Run, code: str | None, times: dict[str, Any]) -> bool:
    """Keep at the run by which error the hub cannot write its standstill, since the first failure, or with None that it
    can again, and tell its page with the same commit. Nothing is written while the code stays the same, another
    transaction holds the run or it changed meanwhile: the next pass comes again. Where that transaction fails, None is
    left to the next pass, which finds the code still there. A code is then kept without the frame, since the frame may
    be what fails; the next look with the same code sends the frame, one alone. An error here is logged and no more.

    A movement that commits while the error of a begin is kept finds no error to take back, so the hub looks once more
    after that commit (`moved`), as it does after a begin. True when the run was left because it was held or changed, or
    because another look set its marks meanwhile (`Overtaken`)."""
    for tells in (True, False) if code is not None else (True,):
        try:
            kept = _keep_code(context, run, code, times, tells=tells)
            if code is not None and run.stands_since is None:
                moved(context, run=run.id)
            return not kept
        except Overtaken:
            LOG.info("measuring: another look overtook the error of the standstill of run %s", run.id)
            return True
        except Exception:
            LOG.exception("measuring: the error of the standstill of run %s could not be kept or told", run.id)
    return False


def _write(context: Any, runs: Iterable[Run], times: dict[str, Any], *, job: bool = False) -> tuple[int, bool]:
    """Write each standstill of `runs` that begins or is over, in a transaction of its own that also sends its frames;
    how many there were, and whether one was left to a later look. The `job` leaves an end to the event path for
    `SETTLES` after the movement. One it writes is one that path did not write in that time: a hub process that ended
    before its work ran, or a run or chain held for too long. It is logged as a defect of that path, by the ID of the
    run alone. An event that commits while a begin is written finds no standstill to end, so the hub looks once more
    right after the commit of a begin (`moved`). Only the job begins one, since a begin is that time passed; an event
    that leaves a run standing keeps the error that holds its begin up. An error of one run is logged, kept at that run
    (`_failing`) and holds no other: the job looks at that run again with its next pass."""
    count, left = 0, False
    for run in runs:
        stands = run.stands_since is None and run.moved_at <= times["since"]
        begins = job and stands
        settling = job and run.moved_at > times["now"] - SETTLES
        moved_on = run.stands_since is not None and run.moved_at > run.stands_since
        over = moved_on and not settling
        if not begins and not over:
            if run.failed is not None and not moved_on and not stands:
                left = _failing(context, run, None, times) or left  # nothing is left to write
            continue
        try:
            with transaction(context.pool) as connection:
                written = _change(connection, run, times, context.config.device_online_seconds)
            if written:
                count += 1
                if job and over:
                    LOG.warning("metric %s run=%s: the event path did not end the standstill", MISSED_METRIC, run.id)
                if begins:
                    moved(context, run=run.id)
                continue
        except AuditHeld:
            pass
        except Exception as error:  # one run's failure never holds the others
            LOG.exception("measuring: the standstill of run %s failed", run.id)
            left = _failing(context, run, _code(error), times) or left
            continue
        LOG.info("measuring: the standstill of run %s is left to a later look", run.id)
        left = True
    return count, left


def watch(context: Any) -> int:
    """One pass of the job (module docstring); how many standstills began or were over."""
    times = _times(context.clock())
    with transaction(context.pool) as connection:
        runs = [Run(*row) for row in connection.execute(_UNDER_WAY, times).fetchall()]
    with _MARKS:
        for ended in _UNTOLD.keys() - {run.id for run in runs}:
            del _UNTOLD[ended]
    return _write(context, runs, times, job=True)[0]


def moved(context: Any, *, run: UUID | None = None, job: UUID | None = None) -> None:
    """Something moved a run, or the run of a job, or ended it, and is committed: end every standstill of its
    organization that is over by it, and the error kept at a run that stands no more. The standstill of the run that
    ended is over with it: the transaction of its end told the page and the person (`store._ended_still`). It looks
    again for at most `place.RETRY_SECONDS` while another transaction holds the run or the audit chain; what is left
    then the job ends."""
    with transaction(context.pool) as connection:
        found = connection.execute(_STANDS, {"run": run, "job": job}).fetchone()
    if found is None:
        return
    org, stands = found
    until = time.monotonic() + place.RETRY_SECONDS
    while stands:
        times = _times(context.clock())
        with transaction(context.pool) as connection:
            runs = [Run(*row) for row in connection.execute(_STANDING, {**times, "org": org}).fetchall()]
        _count, left = _write(context, runs, times)
        if not left or time.monotonic() + place.PAUSE_SECONDS > until:
            return
        time.sleep(place.PAUSE_SECONDS)
