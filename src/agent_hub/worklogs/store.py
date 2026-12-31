"""The work logs of a task and its time estimates (ADR-906 section 9; `hub.work_log`, migration
`20261214072516_work_logs`).

The hub holds seconds (units are presentation): a log is who worked (`user_id`), from when (`started_at`) and how long
(`seconds`, `LOG_MIN` to `LOG_MAX`); a task has an original and a remaining estimate (`task.estimate_seconds`,
`task.remaining_seconds`, 0 to `ESTIMATE_MAX`, NULL without one). The note of a log is sealed for the task's workgroup
(`task.worklog`, `ref` the log's ID) and never reaches the hub in clear (ADR-046).

- **A log is never changed and never deleted** (E-66). A correction voids it (`voided_at`, `voided_by`); an edit is a
  new log that names the log it replaces (`replaces_id`), which the same transaction voids. A log is replaced at most
  once, and a voided log can be neither voided nor replaced again (`409 conflict`, `detail.reason` `voided`). The
  trigger `work_log_kept` refuses every other change for every writer.
- **The time spent** on a task is the sum of its live logs - those not voided -: a voided or replaced log counts
  nowhere, the log that replaced it counts once. The task row (`agent_hub.sessions.rows`, `time {original, remaining,
  spent}`), the query field `time_spent` and the sums `time_children` and `time_total` (`_sums`, `total_sums`) read the
  stored column `task.spent_seconds`, which the triggers `work_log_spent` and `work_log_spent_void` keep equal to that
  sum (migration `20261222131500_task_spent_seconds`); only `spent()` and `time_of` here sum the logs of one task when
  they are read.
- **The remaining estimate** follows a log by `adjust`: `auto` (the default) lowers it by the logged seconds, not below
  zero - from the remaining estimate, or from the original one while the task has no remaining estimate, and not at all
  while it has neither; for an edit by the difference between the new and the replaced log, so an edit that shortens a
  log raises it again, never above `ESTIMATE_MAX` -; `set` sets it to `remaining_seconds`; `leave` leaves it. A void
  leaves it unless the request names `remaining_seconds` (ADR-906 section 9; the draft's rule, built as written).
- **Who logs:** a person who may write the task logs their own work. A log for another person (`user_id`), a void and
  an edit of another person's log need an admin of the organization who may write the task (D-906-2: what is more than
  one's own is an admin's). The person of a log is an active member with access to the task's workgroup - a support
  person, who reads a released workgroup without being a member, logs nothing and is logged for by nobody (invariant
  16); anybody else named is `400 request_invalid` at `/user_id`. An edit that names no person keeps the person of
  the log it replaces, so an admin's correction of another person's log stays that person's work.
- **Bounds:** at most `LIVE_MAX` live logs per task (`413 quota_exceeded`, the existing scope `task`, in logs); an edit
  adds no live log. A repetition of a log with its ID and the same values changes nothing; the same ID with other
  values is `409 id_conflict`. The ID is unique over every task, and the insert takes no row conflict as a failure
  (`ON CONFLICT DO NOTHING`): an ID or a replacement a concurrent writer outside this task's row lock committed is read
  again and answered as a repetition, `409 id_conflict` or `409 conflict` `voided`, never a `5xx`.
- **Concurrency:** every write takes the task's row lock first (step 3 of `agent_hub.workitems.store.LOCK_ORDER`, after
  the right is checked without a lock) and the audit lock last, so the logs, voids and edits of a task and the fields
  route's write of its estimates run one after the other: no log is voided twice, no two edits replace one log, and no
  change of the remaining estimate is lost. No lock is added to the one order.

Every stored change is an audit row of the task (invariant 5): `task.worklog {worklog_id, user_id, started_at, seconds,
replaces_id?, remaining_before, remaining_after}` for a log (an edit voids the replaced log in the same row) and
`task.worklog_void {worklog_id, user_id, seconds, remaining_before, remaining_after}` for a void. A log, a void and an
edit tell the task's watchers `task.changed` with the field names `worklogs` (and `remaining_seconds` when the remaining
estimate changed), as a change of the task's ticket (ADR-906 section 9: watchers are notified of the task's changes;
WM-16a's kind and rules). The task's frame is sent, because its `time` changed; its `last_activity_at` is not moved.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.tasks import encode_cursor
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.notifications import work
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit
from agent_hub.watchers.notification_kinds import TASK_CHANGED, reference
from agent_hub.watchers.store import watching

Connection = psycopg.Connection[Any]
ESTIMATE_MAX = 999_999_999
"""The largest estimate in seconds (about 31 years), for every writer: the CHECKs of `task.estimate_seconds` and
`task.remaining_seconds` (migration `20261214072516_work_logs`), the fields route (`agent_hub.worklogs.task_fields`),
the routes of this area, the contract `estimate_seconds` of `contracts/common.json` and the agent tool
(`agent_platform.worklogs.ESTIMATE_MAX`) hold the same value (a test compares them). Within a 32-bit integer, so the
column, every client and the database agree."""
LOG_MIN, LOG_MAX = 60, 604_800
"""The shortest and the longest log in seconds: a minute - the smallest unit both clients write - and a week; the same
values in the CHECK `work_log_seconds`, the contract `work_seconds` and the agent tool."""
LIVE_MAX = 2000
"""The most live logs of one task (`413 quota_exceeded`, scope `task`, in logs). With `LOG_MAX` it bounds the time
spent on a task to 1 209 600 000 seconds, and with the 500 children of a parent every sum below 2^53."""
LIST_DEFAULT, LIST_MAX = 50, 200
LOGS_TOTAL_MAX = 10_000
"""The most logs the total of a task's list counts exactly: the live logs are bounded (`LIVE_MAX`), the voided ones the
list shows with them are not, so the count reads at most one log more and a total of `LOGS_TOTAL_MAX` + 1 says "more
than `LOGS_TOTAL_MAX`" (the contract's `maximum`; the rule of `agent_hub.automation.store.RUNS_TOTAL_MAX`)."""
LOGS_TOTAL = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.work_log WHERE task_id = %s ORDER BY created_at DESC, id DESC LIMIT %s) c"
)
"""The bounded number of a task's logs, live and voided: at most the second value's entries of the range of
`work_log_list` the list reads, in that index's order."""
AUTO, SET, LEAVE = "auto", "set", "leave"
ADJUSTS = (AUTO, SET, LEAVE)
EARLIEST, LATEST = datetime(1900, 1, 1, tzinfo=UTC), datetime(3000, 1, 1, tzinfo=UTC)
"""`started_at` lies in the years 1900 to 2999, as an instant of the query language (ADR-906 section 6)."""
VOIDED = "voided"
"""`detail.reason` of `409 conflict` for a log that was voided (or replaced) already."""
WORKLOGS = "worklogs"
"""The name a log, a void or an edit gives in the `task.changed` notification of the watchers."""
REMAINING = "remaining_seconds"
_LOG = "id, task_id, user_id, started_at, seconds, created_at, created_by, voided_at, voided_by, replaces_id"


@dataclass(frozen=True)
class Log:
    """One row of `hub.work_log`."""

    id: UUID
    task_id: UUID
    user_id: UUID
    started_at: datetime
    seconds: int
    created_at: datetime
    created_by: UUID
    voided_at: datetime | None
    voided_by: UUID | None
    replaces_id: UUID | None

    def json(self) -> dict[str, Any]:
        """The log in the API form (`work_log` of `contracts/api/objects.json`)."""
        return {
            "worklog_id": str(self.id),
            "user_id": str(self.user_id),
            "started_at": format_time(self.started_at),
            "seconds": self.seconds,
            "created_at": format_time(self.created_at),
            "created_by": str(self.created_by),
            "voided_at": None if self.voided_at is None else format_time(self.voided_at),
            "voided_by": None if self.voided_by is None else str(self.voided_by),
            "replaces_id": None if self.replaces_id is None else str(self.replaces_id),
        }


@dataclass(frozen=True)
class Entry:
    """What a request logs: the log's ID, its person (None when the request names none: the caller, for an edit the
    person of the replaced log), start and length, how the remaining estimate follows, and the log it replaces."""

    id: UUID
    user_id: UUID | None
    started_at: datetime
    seconds: int
    adjust: str = AUTO
    remaining: int | None = None
    replaces_id: UUID | None = None


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def started(text: str) -> datetime:
    """`started_at` of a request: an instant in the API's time form in the years 1900 to 2999 (`400 request_invalid`
    at `/started_at` otherwise)."""
    try:
        moment = parse_time(text)
    except CryptoError:
        raise _invalid("/started_at") from None
    if not EARLIEST <= moment < LATEST:
        raise _invalid("/started_at")
    return moment


def adjusted(adjust: str, remaining: int | None) -> None:
    """The pair `adjust` / `remaining_seconds` of a log: `set` needs the value, the other two take none (`400
    request_invalid` at `/remaining_seconds`)."""
    if (adjust == SET) != (remaining is not None):
        raise _invalid("/remaining_seconds")


def _log(row: Sequence[Any]) -> Log:
    return Log(*row)


def _find(connection: Connection, log_id: UUID) -> Log | None:
    found = connection.execute(f"SELECT {_LOG} FROM hub.work_log WHERE id = %s", (log_id,)).fetchone()
    return None if found is None else _log(found)


def spent(connection: Connection, task_id: UUID) -> int:
    """The time spent on a task: the sum of its live logs."""
    found = connection.execute(
        "SELECT COALESCE(sum(seconds), 0) FROM hub.work_log WHERE task_id = %s AND voided_at IS NULL", (task_id,)
    ).fetchone()
    return int(cast(tuple[int], found)[0])


def estimates(connection: Connection, task_id: UUID) -> tuple[int | None, int | None]:
    """`(estimate_seconds, remaining_seconds)` of a task."""
    found = connection.execute(
        "SELECT estimate_seconds, remaining_seconds FROM hub.task WHERE id = %s", (task_id,)
    ).fetchone()
    return cast(tuple[int | None, int | None], found)


def time_of(connection: Connection, task_id: UUID) -> dict[str, Any]:
    """`time {original, remaining, spent}` of a task."""
    original, remaining = estimates(connection, task_id)
    return {"original": original, "remaining": remaining, "spent": spent(connection, task_id)}


def _admin(connection: Connection, task: TaskRow, user: UUID) -> bool:
    return rights.org_role(connection, task.org_id, user) == "admin"


def _person(connection: Connection, task: TaskRow, user: UUID, pointer: str) -> None:
    """The person of a log is an active member with access to the task's workgroup (module docstring); the caller as
    that person without it is `403 forbidden`, another person `400 request_invalid` at the pointer."""
    if user not in work.readers(connection, task.wg_id, [user]):
        if pointer:
            raise _invalid(pointer)
        raise HubError("forbidden")


def _others(connection: Connection, task: TaskRow, caller: UUID, person: UUID) -> None:
    """Work of another person than the caller is an admin's (module docstring): `403 forbidden` otherwise."""
    if person != caller and not _admin(connection, task, caller):
        raise HubError("forbidden")


def _remaining(base: tuple[int | None, int | None], change: int) -> int | None:
    """The remaining estimate after `auto` (module docstring): lowered by `change` seconds (raised for a negative
    one), within 0 and `ESTIMATE_MAX`; None while the task has neither estimate."""
    original, remaining = base
    start = remaining if remaining is not None else original
    if start is None:
        return None
    return min(ESTIMATE_MAX, max(0, start - change))


def _set_remaining(connection: Connection, task: TaskRow, value: int | None, before: int | None) -> bool:
    """Write the remaining estimate when it changes; whether it did."""
    if value == before:
        return False
    connection.execute("UPDATE hub.task SET remaining_seconds = %s WHERE id = %s", (value, task.id))
    return True


def _same(found: Log, task: TaskRow, entry: Entry) -> bool:
    """Whether a stored log is the repetition of `entry` on `task`."""
    return (found.task_id, found.user_id, found.started_at, found.seconds, found.replaces_id) == (
        task.id,
        entry.user_id,
        entry.started_at,
        entry.seconds,
        entry.replaces_id,
    )


def _whose(connection: Connection, task: TaskRow, caller: UUID, entry: Entry) -> UUID:
    """The person of a log: the one the request names, else - for an edit of a log of this task - the person of the
    replaced log, so an admin's correction never moves another person's work to the admin; else the caller."""
    if entry.user_id is not None:
        return entry.user_id
    replaced = _find(connection, entry.replaces_id) if entry.replaces_id is not None else None
    return replaced.user_id if replaced is not None and replaced.task_id == task.id else caller


def _repeated(connection: Connection, task: TaskRow, entry: Entry, found: Log) -> dict[str, Any]:
    """The answer to a log whose ID is stored already: the same values are a repetition, which changes nothing; any
    other - also the same ID on another task, of this or another organization - is `409 id_conflict`."""
    if not _same(found, task, entry):
        raise HubError("id_conflict")
    unchanged()
    return {"worklog": found.json(), "time": time_of(connection, task.id)}


def _live(connection: Connection, task_id: UUID) -> int:
    found = connection.execute(
        "SELECT count(*) FROM hub.work_log WHERE task_id = %s AND voided_at IS NULL", (task_id,)
    ).fetchone()
    return int(cast(tuple[int], found)[0])


def _replaced(connection: Connection, task: TaskRow, caller: UUID, log_id: UUID) -> Log:
    """The live log of the task an edit replaces (`400 request_invalid` at `/replaces_id` for no log of this task,
    `409 conflict` `voided` for one voided already, `403 forbidden` for another person's log without the admin)."""
    found = _find(connection, log_id)
    if found is None or found.task_id != task.id:
        raise _invalid("/replaces_id")
    _others(connection, task, caller, found.user_id)
    if found.voided_at is not None:
        raise HubError("conflict", detail={"reason": VOIDED})
    return found


def _tell(
    connection: Connection,
    switches: Switches,
    task: TaskRow,
    *,
    user: UUID,
    now: datetime,
    effects: Effects,
    remaining: bool,
) -> None:
    """The watchers hear of a log, a void or an edit (module docstring), and every reader gets the task's frame."""
    names = f"{WORKLOGS},{REMAINING}" if remaining else WORKLOGS
    ref = reference(user, names)
    recipients = watching(connection, task.id)
    if work.notify(connection, switches, TASK_CHANGED, task, recipients, actor=user, now=now, ref=ref):
        work.announce(effects, task.id, now)
    effects.org_frame(task.org_id, "task", rows.task_json(connection, task.id) or {})


def log_work(
    connection: Connection,
    switches: Switches,
    task: TaskRow,
    caller: UUID,
    entry: Entry,
    *,
    now: datetime,
    effects: Effects,
) -> dict[str, Any]:
    """`POST /v1/tasks/{task}/worklogs` on the locked task the caller may write (module docstring): `{worklog,
    time}`."""
    entry = replace(entry, user_id=_whose(connection, task, caller, entry))
    person = cast(UUID, entry.user_id)
    _others(connection, task, caller, person)
    _person(connection, task, person, "" if person == caller else "/user_id")
    found = _find(connection, entry.id)
    if found is not None:
        return _repeated(connection, task, entry, found)
    old = _replaced(connection, task, caller, entry.replaces_id) if entry.replaces_id is not None else None
    if old is None:
        used = _live(connection, task.id)
        if used >= LIVE_MAX:
            raise HubError("quota_exceeded", detail={"quota": {"scope": "task", "limit": LIVE_MAX, "used": used}})
    base = estimates(connection, task.id)
    before = base[1]
    if entry.adjust == AUTO:
        after = _remaining(base, entry.seconds - (old.seconds if old is not None else 0))
    elif entry.adjust == SET:
        after = entry.remaining
    else:
        after = before
    values = (entry.id, task.org_id, task.id, person, entry.started_at, entry.seconds, now, caller)
    inserted = connection.execute(
        "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by,"
        " replaces_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
        (*values, entry.replaces_id),
    ).fetchone()
    if inserted is None:
        # a concurrent writer outside this task's row lock committed the ID (on this or another task) or a
        # replacement of the same log after the reads above: read what it stored, never a unique violation
        found = _find(connection, entry.id)
        if found is None:
            raise HubError("conflict", detail={"reason": VOIDED})
        return _repeated(connection, task, entry, found)
    if old is not None:
        connection.execute(
            "UPDATE hub.work_log SET voided_at = %s, voided_by = %s WHERE id = %s", (now, caller, old.id)
        )
    changed = _set_remaining(connection, task, after, before)
    detail: dict[str, Any] = {
        "worklog_id": str(entry.id),
        "user_id": str(person),
        "started_at": format_time(entry.started_at),
        "seconds": entry.seconds,
        "remaining_before": before,
        "remaining_after": after,
    }
    if old is not None:
        detail.update({"replaces_id": str(old.id), "replaced_seconds": old.seconds})
    audit(connection, Actor("user", caller), "task.worklog", task, now, detail=detail)
    _tell(connection, switches, task, user=caller, now=now, effects=effects, remaining=changed)
    stored = cast(Log, _find(connection, entry.id))
    return {"worklog": stored.json(), "time": time_of(connection, task.id)}


def void(
    connection: Connection,
    switches: Switches,
    task: TaskRow,
    caller: UUID,
    log_id: UUID,
    *,
    remaining: int | None,
    now: datetime,
    effects: Effects,
) -> dict[str, Any]:
    """`POST /v1/tasks/{task}/worklogs/{worklog}/void` on the locked task the caller may write (module docstring):
    `{worklog, time}`. A log of another task is `404 not_found` like an unknown one."""
    found = _find(connection, log_id)
    if found is None or found.task_id != task.id:
        raise HubError("not_found")
    _others(connection, task, caller, found.user_id)
    if found.voided_at is not None:
        raise HubError("conflict", detail={"reason": VOIDED})
    before = estimates(connection, task.id)[1]
    after = before if remaining is None else remaining
    connection.execute("UPDATE hub.work_log SET voided_at = %s, voided_by = %s WHERE id = %s", (now, caller, log_id))
    changed = _set_remaining(connection, task, after, before)
    detail = {
        "worklog_id": str(log_id),
        "user_id": str(found.user_id),
        "seconds": found.seconds,
        "remaining_before": before,
        "remaining_after": after,
    }
    audit(connection, Actor("user", caller), "task.worklog_void", task, now, detail=detail)
    _tell(connection, switches, task, user=caller, now=now, effects=effects, remaining=changed)
    stored = cast(Log, _find(connection, log_id))
    return {"worklog": stored.json(), "time": time_of(connection, task.id)}


def list_logs(
    connection: Connection,
    task: TaskRow,
    *,
    after: tuple[datetime, UUID] | None,
    limit: int,
    oldest: bool = False,
    mark: str = "",
) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/worklogs`: every log of the task, live and voided, newest first (`created_at`, then the
    log's ID, both descending) or with `oldest` the other way round (`work_log_list`, read forwards or backwards), at
    most `limit` after the log `after`, with the cursor of the next page - its ID behind the `mark` of the order
    (`agent_hub.events.views.View.mark`) -, the number of logs over all pages (`total`, bounded: `LOGS_TOTAL_MAX`) and
    the task's `time`."""
    values: dict[str, Any] = {"task": task.id, "limit": limit + 1}
    side, way = (">", "ASC") if oldest else ("<", "DESC")
    page = ""
    if after is not None:
        values["at"], values["last"] = after
        page = f" AND (created_at, id) {side} (%(at)s, %(last)s)"
    found = connection.execute(
        f"SELECT {_LOG} FROM hub.work_log WHERE task_id = %(task)s{page}"
        f" ORDER BY created_at {way}, id {way} LIMIT %(limit)s",
        values,
    ).fetchall()
    shown = [_log(row) for row in found[:limit]]
    counted = cast(tuple[int], connection.execute(LOGS_TOTAL, (task.id, LOGS_TOTAL_MAX + 1)).fetchone())
    return {
        "worklogs": [log.json() for log in shown],
        "next_before": encode_cursor(shown[-1].created_at, f"{mark}{shown[-1].id}") if len(found) > limit else None,
        "total": counted[0],
        "time": time_of(connection, task.id),
    }


def _sums(connection: Connection, tasks: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """The sums over the children of each task: `{original, remaining, spent}` - the two estimates summed over the
    children that hold one (null when none does), the time spent over their live logs (0 without any)."""
    found: dict[UUID, dict[str, Any]] = {task: {"original": None, "remaining": None, "spent": 0} for task in tasks}
    for parent, original, remaining, used in connection.execute(
        "SELECT c.parent_id, sum(c.estimate_seconds), sum(c.remaining_seconds), COALESCE(sum(c.spent_seconds), 0)"
        " FROM hub.task c JOIN hub.task p ON p.id = c.parent_id AND p.wg_id = c.wg_id"
        " WHERE c.parent_id = ANY(%s::uuid[]) GROUP BY c.parent_id",
        (list(tasks),),
    ).fetchall():
        found[parent] = {
            "original": None if original is None else int(original),
            "remaining": None if remaining is None else int(remaining),
            "spent": int(used),
        }
    return found


def _plus(own: int | None, children: int | None) -> int | None:
    return None if own is None and children is None else (own or 0) + (children or 0)


def children_sums(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, Any]:
    """`time_children` of the per-reader object (`agent_hub.worklogs.task_reader`)."""
    return _sums(connection, tasks)


def total_sums(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, Any]:
    """`time_total` of the per-reader object: each task's own figures plus those of its children."""
    children = _sums(connection, tasks)
    own = {
        row[0]: row[1:]
        for row in connection.execute(
            "SELECT t.id, t.estimate_seconds, t.remaining_seconds, t.spent_seconds FROM hub.task t"
            " WHERE t.id = ANY(%s::uuid[])",
            (list(tasks),),
        ).fetchall()
    }
    found: dict[UUID, Any] = {}
    for task in tasks:
        original, remaining, used = own[task]
        sums = children[task]
        found[task] = {
            "original": _plus(original, sums["original"]),
            "remaining": _plus(remaining, sums["remaining"]),
            "spent": int(used) + sums["spent"],
        }
    return found
