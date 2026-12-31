"""The hub's record of placed runs (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776 section 2).

A work start of kind `run` (a `test.run`, `agent_hub.capacity.starts`) is placed by itself: the hub judges every
eligible device of the task's workgroup - the session's own device among them, never first because it is the
session's - and takes the least loaded one that has room (ADR-1452's order). On that device, the session's own as
well as any other, `place` records one **attempt** in `hub.run_placement` and the ticket's grant names that device: its
RAM is booked there like every grant (`agent_hub.capacity.room.booked_mib`), and the device holds no second grant
until it accepts the attempt (`agent_hub.capacity.starts._offering`): with `accepted` it holds the VM and the grant goes
back (`ACCEPTED`), so the transfer of the workspace never holds the device's other starts. The session does not move,
and no other VM is touched.

**The life of an attempt** (each step one guarded `UPDATE`, so a repetition or a race changes nothing twice):

- `placed`: the target lists it in `run_placements` of its desired state (`announced_orders`) and gets the hint
  `reconcile`. It has `ATTEMPT_LEASE` to accept it; every report renews the lease.
- `accepted`: the target's physical check obtained the VM (`report` `accepted`). A refusal (`refused`, with the
  device's reason) or a lease that ran out before the start (`lost`, `device_lost`) ends **only this attempt**: the
  ticket's grant goes back, and the next poll of the source places the start again with the refused device left out
  (`refused_targets`). The ticket keeps its place and its age, so a waiting or accepted run never holds a
  reassignment back. An attempt that stays `accepted` for `TRANSFER_WINDOW` without starting (its workspace did not
  arrive) ends `lost` with the reason `transfer_timeout` the same way (`settle`); after `RUN_ATTEMPTS` attempts that
  ended before their start the ticket ends (`failed_attempts`): the hub, never a device, decides how often a run is
  tried (rule E-76).
- `running`: the target asks to start the command once the whole workspace opened (`report` `started` with a fresh
  `start_nonce`). The hub answers `go: true` exactly once per attempt: to the first token, and again to the same token
  (an answer that was lost); every other token gets `go: false`. The ticket closes then - the VM runs and its device's
  samples count it from here. A lease that runs out while running ends the attempt `lost` and never places the start
  again: the command may have run, and a run never runs twice (the source fails the operation `vm_lost`, like a run
  whose VM went silent on its own device).
- `ended` (`report` `ended` with the run's state), or `cancelled` by the source (`cancel`: its operation ended, its
  session ended or its task closed). An ended attempt's result can be taken for `RESULT_KEEP`; after that the source's
  poll answers the reason `result_expired` (`ended_outcome`), and the source ends the run `result_lost`, or
  with the result it already checked when only the run's files were still on their way (ADR-2488).

**One authorization per operation**: at most one live attempt of a test operation and at most one that ever started,
whatever ticket carries it (`of_operation`, the `started` guard of `report`, and the unique indexes
`run_placement_operation_live` and `run_placement_operation_started`): a duplicate delivery under a second ticket, a
retry, a lost lease or a restart never authorizes a second execution, while an attempt that ended before its start
leaves the operation free for the next device.

Only metadata is written: IDs, devices, size, states, reasons and times. The order, the parts and the result pass
between the devices as frames on their device sockets (`agent_hub.runplace.stream`), handed on in flight against the
receiver's credit, and are never kept (rule E-67).

ADR-1191: every function issues a fixed, small number of statements over the primary key or the partial indexes of
the live attempts (`run_placement_live`, `run_placement_target`, `run_placement_source`); nothing loops over a
stream, a fleet or the history.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto import ids
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.device.features import RUN_PLACED, announced
from agent_hub.errors import HubError

Connection = Any

REFUSAL_HOLD = timedelta(seconds=60)
"""How long a device that refused or lost a ticket's attempt is left out of that ticket's placement
(`eligible_targets`): long enough for the next device to be asked first, never for good."""
TRANSFER_WINDOW = timedelta(hours=1)
"""How long an accepted attempt may wait for its whole workspace before the hub ends it `lost` (`transfer_timeout`)
and places the run again: the longest one stream stays open (`agent_hub.runplace.stream.STREAM_SECONDS`)."""
RUN_ATTEMPTS = 5
"""How many attempts of one ticket may end before their start (refused, lost, not transferred in time, or ended because
the source let its ticket's time lapse) before the ticket ends with the reason `wait`
(`agent_hub.capacity.starts._dispatch_run`, `failed_attempts`)."""
REASON_TRANSFER = "transfer_timeout"
REASON_EXPIRED = "result_expired"
SERVING_GAP = 20.0
"""Real seconds without any sign of a device after which the hub counts itself as having been away (`served`): every
connected runner sends a heartbeat on its device socket every 15 s (`agent_hub.stream.service`), and the frames of
placed runs, their polls and reports count as well, so a longer silence means the devices could not reach the hub -
it was restarting, its ingress was down or it did not answer. A source that waits in its stream (pairing, `S`,
credit) still has its socket's heartbeats, so its target's silence is judged after one lease as before."""
SERVING_SINCE: datetime | None = None
"""Since when the hub has had signs of its devices without such a gap (`served`): a lease counts only one
whole lease after that (`lapsed`), so a time in which the hub was away - restarted or only unreachable - never ends a
target's attempt; the target reports again within its interval once the hub is back (E-78: a started run goes on
while the hub is away). None until the first such request of this hub app."""
_SERVED_AT: float | None = None
"""The monotonic time of the last sign of a device (`served`)."""
ATTEMPT_LEASE = timedelta(seconds=90)
"""How long a target has between two reports of an attempt before the hub counts it `lost`: three of the target's
report intervals (`agent_runner.runplace.target.REPORT_SECONDS`, 30 s)."""
NO_LEASE = datetime.min.replace(tzinfo=UTC)
"""A time before the end of every lease (`lease_floor`)."""
LIVE = ("placed", "accepted", "running")
ENDED = ("ended", "refused", "lost", "cancelled")
MOVED = "run.moved"
"""The internal signal (`session_id`) after the commit in which a session's test began to queue (its ticket opened), its
attempt began to run or ended: the record of its task follows (`agent_hub.attention.signals`)."""
OUTCOMES = frozenset({"passed", "failed", "error", "timed_out", "cancelled"})
EVENTS = frozenset({"accepted", "refused", "alive", "started", "ended"})
REASON_LOST = "device_lost"
REASON_CANCEL = frozenset({"operation_ended", "session_ended", "task_closed", "credit_exhausted", "restart"})
TOKEN_HEX = 32


@dataclass(frozen=True)
class Attempt:
    id: UUID
    work_start: int
    operation_id: UUID
    session_id: UUID
    task_id: UUID
    source: UUID
    target: UUID
    cpus: int
    state: str
    expires_at: datetime
    start_nonce: str | None
    accepted_at: datetime | None = None


_FIELDS = ("id", "work_start", "operation_id", "session_id", "task_id", "source", "target", "cpus", "state")
_COLUMNS = ", ".join((*_FIELDS, "expires_at", "start_nonce", "accepted_at"))


def _attempt(row: Iterable[Any]) -> Attempt:
    return Attempt(*row)


def started() -> None:
    """A new hub app begins (`agent_hub.app.create_app`): it has served nothing yet (`SERVING_SINCE`)."""
    global SERVING_SINCE, _SERVED_AT  # noqa: PLW0603 - one value per hub process, reset at the start of its app
    SERVING_SINCE = _SERVED_AT = None


def served(now: datetime, *, tick: float | None = None) -> datetime:
    """Record a sign of a device at `now` (a heartbeat or a frame on its socket, a source's poll, a target's report, a
    stream end's check, a central executor's device state or push of grants) and answer `SERVING_SINCE`: the first sign
    of the app, or the first after a silence of more than `SERVING_GAP` real seconds, begins a new time of serving. Real
    time decides the silence, the hub's clock the times; in memory, no statement."""
    global SERVING_SINCE, _SERVED_AT  # noqa: PLW0603 - one value per hub process
    tick = time.monotonic() if tick is None else tick
    if SERVING_SINCE is None or _SERVED_AT is None or tick - _SERVED_AT > SERVING_GAP:
        SERVING_SINCE = now
    _SERVED_AT = tick
    return SERVING_SINCE


def lapsed(expires_at: datetime, now: datetime) -> bool:
    """The lease ran out at `now` - and the hub has served without a gap for at least one whole lease, so a hub that was
    away (restarted or only unreachable) judges no target before it could report again (`SERVING_SINCE`). Every call
    counts as a sign of a device (`lease_floor`), so call it only while one is served."""
    return expires_at <= lease_floor(now)


def lease_floor(now: datetime) -> datetime:
    """The time after which a lease has to end to count as held at `now`: `now` itself, and before every lease while the
    hub has not served one whole lease without a gap yet (`lapsed`). A statement that reads many attempts compares
    their `expires_at` with it: the device state of a central executor and its push of grants
    (`agent_hub.central.runs`), whose requests are no requests of placed runs but record a sign of a device like one
    (`served`)."""
    return now if now >= served(now) + ATTEMPT_LEASE else NO_LEASE


def new_id() -> UUID:
    """A UUIDv7 for an attempt (the platform's ID form, `agent_hub.crypto.ids`)."""
    return UUID(ids.uuid7())


# -- the source's ticket ---------------------------------------------------------------------------------------------


PARTICIPANT_SQL = "d.state = 'active' AND (d.kind = 'platform' OR (d.kind = 'org' AND d.owner_org = %s))"
"""The devices that may take part in a placed run of an organization's task: active certified platform devices (their
keys are in every runner's verified platform log) and active own devices of that organization (their keys are in its
verified membership log, which every device of its workgroups holds) - each judged alike."""


def eligible_targets(
    connection: Connection,
    source: str,
    devices: Iterable[str],
    work_start: int,
    now: datetime,
    *,
    org: UUID,
    platform_only: bool = False,
    org_only: bool = False,
) -> tuple[dict[str, str], dict[str, str]]:
    """`device -> vm_class` of the devices of `devices` and the source a run of the ticket `work_start` may be placed
    on - the source among them, judged like every other (rule E-92: the same path on one device or two): devices that
    take part in placed runs of `org` (`PARTICIPANT_SQL`), of a known class, that announced `run.placed`, without an
    attempt of this ticket that ended `refused` or `lost` within `REFUSAL_HOLD` (a device that refused the start is not
    asked for it again at once; after the hold it is judged like every other, so no refusal bars a device for good).
    Empty while the source itself is no such device - its runner could neither seal to a target nor open a result; the
    ticket then waits `ineligible` and confers no local permission. With it, `device -> vm_class` of the devices left
    out only by that hold: while there are any the ticket waits `refused`, which the backstop does not bound, until the
    hold is over, and they still count for whether the run can ever fit (`starts._admit_run`, `impossible`).
    `platform_only`: a run with model access goes to platform devices only (`agent_hub.runplace.relay`). `org_only`: a
    run with vault items goes to own devices of the organization only, since a platform device never opens a credential
    (rule E-62, `opens_item`). One statement."""
    wanted = sorted({str(item) for item in devices} | {source})
    rows = connection.execute(
        "SELECT d.id::text, d.vm_class, EXISTS (SELECT 1 FROM hub.run_placement p WHERE p.work_start = %s"
        " AND p.target = d.id AND p.state IN ('refused', 'lost') AND p.ended_at > %s) FROM hub.device d"
        f" WHERE d.id = ANY(%s::uuid[]) AND {PARTICIPANT_SQL} AND %s = ANY(d.features)"
        " AND (d.kind = 'platform' OR NOT %s) AND (d.kind = 'org' OR NOT %s)",
        (work_start, now - REFUSAL_HOLD, wanted, org, RUN_PLACED, platform_only, org_only),
    ).fetchall()
    if source not in {str(row[0]) for row in rows}:
        return {}, {}
    held = {str(row[0]): str(row[1]) for row in rows if row[1] is not None and row[2]}
    return {str(row[0]): str(row[1]) for row in rows if row[1] is not None and not row[2]}, held


LIVE_OPERATION = ("accepted", "executing")
"""The states of a `test.run` operation whose run may be placed (`check_operation`)."""
Ask = tuple[tuple[str, ...], int]
"""The model access a run asked for: its models and its token limit (`agent_hub.runplace.relay`)."""
ASK_SQL = (
    "(SELECT pg_catalog.jsonb_build_object('models', a.models, 'max_tokens', a.max_tokens)"
    " FROM hub.run_relay_ask a WHERE a.operation_id = w.operation_id)"
)
"""The model access bound to the operation of the ticket `w`, as a column of the statement that reads the ticket
(`ask_of`): one probe of the primary key, null for a ticket without an operation."""


def ask_of(found: dict[str, Any] | None) -> Ask | None:
    """What a statement found with `ASK_SQL`; None while nothing is bound."""
    return None if found is None else (tuple(found["models"]), int(found["max_tokens"]))


def opens_item(
    connection: Connection, item_id: UUID, *, device: UUID, session_id: UUID, org: UUID, now: datetime
) -> bool:
    """Whether `device` runs a placed `test.run` of the session right now that names the vault item (ADR-1776 section
    5, `agent_hub.vault.store.session`): its attempt there got the hub's one `go` and has not ended, its lease holds,
    its operation is still open, the item is one of those its ticket named (`hub.work_start.vault_items`), and the
    device is an active own device of the session's organization `org` (rule E-62: a platform device opens none). One
    statement over the partial index of a target's live attempts."""
    row = connection.execute(
        "SELECT 1 FROM hub.run_placement p JOIN hub.work_start w ON w.seq = p.work_start"
        " JOIN hub.operation o ON o.id = p.operation_id JOIN hub.device d ON d.id = p.target"
        " WHERE p.target = %s AND p.session_id = %s AND p.state = 'running' AND p.expires_at > %s"
        " AND o.state = ANY(%s) AND %s = ANY(w.vault_items)"
        " AND d.state = 'active' AND d.kind = 'org' AND d.owner_org = %s LIMIT 1",
        (device, session_id, lease_floor(now), list(LIVE_OPERATION), item_id, org),
    ).fetchone()
    return row is not None


def check_operation(
    connection: Connection,
    operation_id: UUID,
    *,
    session_id: UUID,
    task_id: UUID,
    device: UUID,
    cpus: int,
    key: tuple[Any, ...],
    ask: Ask | None,
    items: list[UUID] | None,
) -> None:
    """The operation a run ticket names, before anything is placed or a duplicate is answered: a `test.run` of the
    authenticated session and its task, registered by the asking device, accepted or executing; else `404 not_found`
    (nothing about another session's operation is told). Its cores are bound for good to the first ticket that named
    it: a ticket of the same operation with other cores, or of another session, is `409 id_conflict`. The hub cannot
    read the operation's parameters (they are sealed for the task, rule E-62), so the cores the first ticket names are
    the size every later ticket must repeat. The model access is bound the same way (ADR-2970,
    `agent_hub.runplace.relay.bind`): `ask` is what the request names, and it must be the bound one; once another ticket
    named the operation, that also holds for none, so no later ticket brings model access to a run that asked for none
    (`check_bound`). So are the vault items the run names (`items`, sorted; None: none). Two statements over primary
    and partial indexes."""
    row = connection.execute(
        "SELECT o.session_id, o.task_id, o.device_id, o.type, o.state, a.models, a.max_tokens FROM hub.operation o"
        " LEFT JOIN hub.run_relay_ask a ON a.operation_id = o.id WHERE o.id = %s",
        (operation_id,),
    ).fetchone()
    if (
        row is None
        or row[3] != "test.run"
        or row[0] != session_id
        or row[1] != task_id
        or row[2] != device
        or row[4] not in LIVE_OPERATION
    ):
        raise HubError("not_found")
    if row[5] is not None and (tuple(row[5]), int(row[6])) != ask:
        raise HubError("id_conflict")
    check_bound(connection, operation_id, session_id=session_id, cpus=cpus, key=key, ask=ask, items=items)


def check_bound(
    connection: Connection,
    operation_id: UUID,
    *,
    session_id: UUID,
    cpus: int,
    key: tuple[Any, ...],
    ask: Ask | None,
    items: list[UUID] | None,
) -> None:
    """`409 id_conflict` when another ticket than `key` bound the operation to other cores, another session, another
    model access than `ask` or other vault items than `items`, none included (`check_operation`). A new ticket is
    checked again right before its row is written, once no other request can write the operation's first ticket
    (`agent_hub.capacity.starts.opened`). One statement over the index of the tickets' operations."""
    other = connection.execute(
        f"SELECT w.cpus, w.session_id, w.vault_items, {ASK_SQL} FROM hub.work_start w WHERE w.operation_id = %s"
        " AND NOT (w.session_id = %s AND w.ticket = %s AND w.caller = %s AND w.kind = %s) ORDER BY w.seq LIMIT 1",
        (operation_id, *key),
    ).fetchone()
    if other is not None and (tuple(other[:3]) != (cpus, session_id, items) or ask_of(other[3]) != ask):
        raise HubError("id_conflict")


CARRIED_SQL = (
    "EXISTS (SELECT 1 FROM hub.run_placement o WHERE o.operation_id = w.operation_id AND o.work_start <> w.seq"
    " AND (o.state IN ('placed', 'accepted', 'running') OR o.started_at IS NOT NULL))"
)
"""Whether another ticket carries the operation of the run ticket `w` (`of_operation`): two probes of the unique
indexes of the operation's attempts, as a column of the statement that reads the ticket."""


def of_operation(connection: Connection, operation_id: UUID, work_start: int) -> dict[str, Any] | None:
    """The answer for a ticket whose operation another ticket already carries (module docstring, "one authorization per
    operation"): that ticket's live attempt, or its attempt that started, with `duplicate`; None when the operation has
    neither (an attempt that ended before its start leaves the operation free to be placed again). One statement over
    the unique indexes of the operation."""
    row = connection.execute(
        "SELECT id, target, state, reason, outcome FROM hub.run_placement WHERE operation_id = %s AND work_start <> %s"
        " AND (state = ANY(%s) OR started_at IS NOT NULL) ORDER BY created_at DESC LIMIT 1",
        (operation_id, work_start, list(LIVE)),
    ).fetchone()
    if row is None:
        return None
    return {
        "state": "placed",
        "duplicate": True,
        "placement_id": str(row[0]),
        "device_id": str(row[1]),
        "placement_state": row[2],
        "reason": row[3],
        "outcome": row[4],
    }


def live(connection: Connection, work_start: int, *, locked: bool = True) -> Attempt | None:
    """The ticket's live attempt, locked (`FOR UPDATE`) unless `locked` is false, None without one."""
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.run_placement WHERE work_start = %s AND state = ANY(%s)"
        f"{' FOR UPDATE' if locked else ''}",
        (work_start, list(LIVE)),
    ).fetchone()
    return None if row is None else _attempt(row)


def place(
    connection: Connection,
    *,
    work_start: int,
    operation_id: UUID,
    session_id: UUID,
    task_id: UUID,
    source: str,
    target: str,
    cpus: int,
    memory_mib: int,
    disk_mib: int,
    now: datetime,
) -> Attempt:
    """Record a new attempt of the ticket on `target` and grant the ticket there (module docstring). The caller holds
    the placement lock and the ticket's row (`agent_hub.capacity.starts.dispatch`)."""
    attempt_id = new_id()
    expires = now + ATTEMPT_LEASE
    connection.execute(
        "INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus,"
        " memory_mib, disk_mib, state, created_at, expires_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'placed', %s, %s)",
        (
            attempt_id,
            work_start,
            operation_id,
            session_id,
            task_id,
            source,
            target,
            cpus,
            memory_mib,
            disk_mib,
            now,
            expires,
        ),
    )
    # the ticket's time lives one attempt lease (`source_gone`), its grant until `accepted`; the grant clears the wait
    # reason as every grant does, and `work_start_history` keeps the old grant, reason and size it overwrites
    # (migration 20261222151509_work_start_history_reason)
    connection.execute(
        "UPDATE hub.work_start SET target = %s, memory_mib = %s, reason = NULL, held = NULL, expires_at = %s"
        " WHERE seq = %s",
        (target, memory_mib, expires, work_start),
    )
    return Attempt(
        attempt_id,
        work_start,
        operation_id,
        session_id,
        task_id,
        UUID(source),
        UUID(target),
        cpus,
        "placed",
        expires,
        None,
    )


def answer(attempt: Attempt) -> dict[str, Any]:
    """The source's answer for a ticket whose start is placed (on any device, the session's own included): the
    attempt, its target and its state (`placed`, `accepted`, `running`). The source checks the target's keys in its own
    verified logs (the platform log, or the organization's membership log for an own device)."""
    return {
        "state": "placed",
        "placement_id": str(attempt.id),
        "device_id": str(attempt.target),
        "placement_state": attempt.state,
        "duplicate": False,
        "reason": None,
        "outcome": None,
    }


def of_id(connection: Connection, attempt_id: UUID) -> Attempt:
    """The attempt `attempt_id`, which the caller found already, read without a lock (one statement by primary key)."""
    row = connection.execute(f"SELECT {_COLUMNS} FROM hub.run_placement WHERE id = %s", (attempt_id,)).fetchone()
    assert row is not None  # an attempt's row stays
    return _attempt(row)


def overdue(attempt: Attempt, now: datetime) -> str | None:
    """Why the live attempt is over at `now` and only waits to be settled (`settle`): its workspace did not arrive in
    `TRANSFER_WINDOW`, or its lease ran out. None while it stands. No statement."""
    if attempt.state == "accepted" and attempt.accepted_at is not None and attempt.accepted_at <= now - TRANSFER_WINDOW:
        return REASON_TRANSFER
    return REASON_LOST if lapsed(attempt.expires_at, now) else None


def settle(connection: Connection, attempt: Attempt, now: datetime) -> Attempt | None:
    """The ticket's live attempt as it stands at `now`: one whose lease ran out before its start ends `lost` and its
    grant goes back (None: place it again); one that ran out while running ends `lost` and the ticket closes (the
    command may have run: never again). Returns the attempt while it lives."""
    reason = overdue(attempt, now)
    if reason is None:
        return attempt
    _end(connection, attempt.id, "lost", reason, now=now)
    if attempt.state == "running":
        connection.execute(
            "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
            (now, attempt.work_start),
        )
    else:
        _give_back(connection, attempt.work_start, now)
    return None


def _give_back(connection: Connection, work_start: int, now: datetime) -> None:
    """The ticket's grant goes back after an attempt ended before its start: judged again at the next poll."""
    connection.execute(
        "UPDATE hub.work_start SET target = NULL, retry_at = %s, reason = 'refused', held = NULL"
        " WHERE seq = %s AND closed_at IS NULL",
        (now, work_start),
    )


def _end(
    connection: Connection,
    attempt_id: UUID,
    state: str,
    reason: str | None,
    *,
    now: datetime,
    outcome: str | None = None,
) -> bool:
    row = connection.execute(
        "UPDATE hub.run_placement SET state = %s, reason = %s, outcome = %s, ended_at = %s"
        " WHERE id = %s AND state = ANY(%s) RETURNING id",
        (state, reason, outcome, now, attempt_id, list(LIVE)),
    ).fetchone()
    return row is not None


def settle_started(connection: Connection, work_start: int, now: datetime) -> None:
    """A started attempt of the ticket whose lease ran out ends `lost` (`device_lost`); it is never placed again (module
    docstring). The ticket closed at the start, so this runs when the source asks after it (`ended_outcome`). Within
    one lease after the hub began to serve again nothing lapses (`lapsed`)."""
    if now < served(now) + ATTEMPT_LEASE:
        return
    connection.execute(
        "UPDATE hub.run_placement SET state = 'lost', reason = %s, ended_at = %s"
        " WHERE work_start = %s AND state = 'running' AND expires_at <= %s",
        (REASON_LOST, now, work_start, now),
    )


def ended_outcome(connection: Connection, work_start: int, now: datetime) -> dict[str, Any] | None:
    """The newest attempt of the ticket once it ended while running (`lost` after its start, or `ended`): the source
    then takes the result over the stream, or fails the run `vm_lost` (`lost`). An `ended` attempt whose result is
    older than `RESULT_KEEP` answers the reason `result_expired`: the result stream is closed, and the source ends the
    run `result_lost` (the hub decides it, rule E-76), or with a result that only waited for its files (ADR-2488).
    None otherwise."""
    row = connection.execute(
        "SELECT id, target, state, reason, outcome, ended_at FROM hub.run_placement WHERE work_start = %s"
        " AND started_at IS NOT NULL ORDER BY created_at DESC LIMIT 1",
        (work_start,),
    ).fetchone()
    if row is None:
        return None
    expired = row[2] == "ended" and row[5] is not None and row[5] <= now - RESULT_KEEP
    return {
        "state": "placed",
        "placement_id": str(row[0]),
        "device_id": str(row[1]),
        "placement_state": row[2],
        "duplicate": False,
        "reason": REASON_EXPIRED if expired else row[3],
        "outcome": row[4],
    }


def failed_attempts(connection: Connection, work_start: int) -> tuple[int, datetime | None]:
    """How many attempts of the ticket ended before their start (refused, lost, not transferred in time, or ended
    because the source let its ticket's time lapse, `SOURCE_GONE`) - at `RUN_ATTEMPTS` the ticket ends (module
    docstring), so a source whose asks keep failing is not placed again without end - and when its newest attempt
    ended, None without one: the backstop of a waiting ticket counts from there, as the source's own queue bound
    does. One statement over the ticket's attempts (`run_placement_ticket`)."""
    row = connection.execute(
        "SELECT count(*) FILTER (WHERE started_at IS NULL AND (state IN ('refused', 'lost')"
        " OR (state = 'cancelled' AND reason = %s))), max(ended_at)"
        " FROM hub.run_placement WHERE work_start = %s",
        (SOURCE_GONE, work_start),
    ).fetchone()
    assert row is not None  # an aggregate answers one row
    return int(row[0]), row[1]


# -- the attempt's devices -------------------------------------------------------------------------------------------


def _locked(connection: Connection, attempt_id: UUID) -> Attempt | None:
    """The attempt, locked after its ticket's row: the same order as the source's poll, which locks the ticket and then
    its live attempt (`agent_hub.capacity.starts._dispatch_run`), so a report or a cancel that meets a poll of the same
    ticket waits for it and never deadlocks with it."""
    connection.execute(
        "SELECT 1 FROM hub.work_start WHERE seq = (SELECT work_start FROM hub.run_placement WHERE id = %s) FOR UPDATE",
        (attempt_id,),
    )
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.run_placement WHERE id = %s FOR UPDATE", (attempt_id,)
    ).fetchone()
    return None if row is None else _attempt(row)


def of_target(connection: Connection, device: UUID, attempt_id: UUID) -> Attempt:
    """The attempt placed on the asking device; `404 not_found` for every other device (no hint that it exists)."""
    found = _locked(connection, attempt_id)
    if found is None or found.target != device:
        raise HubError("not_found")
    return found


def of_target_or_source(connection: Connection, device: UUID, attempt_id: UUID) -> Attempt:
    """The attempt of which the asking device is the source or the target (unlocked, one statement); `404 not_found`
    for every other device."""
    row = connection.execute(f"SELECT {_COLUMNS} FROM hub.run_placement WHERE id = %s", (attempt_id,)).fetchone()
    found = None if row is None else _attempt(row)
    if found is None or device not in (found.source, found.target):
        raise HubError("not_found")
    return found


RESULT_KEEP = timedelta(minutes=30)
"""How long after its end a started attempt's result may still be streamed to its source (the target keeps its sealed
copy as long, `agent_runner.runplace.target`)."""


def ended_within(connection: Connection, attempt_id: UUID, now: datetime) -> bool:
    """The attempt ended after its start within `RESULT_KEEP` (its result stream is open)."""
    row = connection.execute(
        "SELECT 1 FROM hub.run_placement WHERE id = %s AND started_at IS NOT NULL AND ended_at > %s",
        (attempt_id, now - RESULT_KEEP),
    ).fetchone()
    return row is not None


def of_source(connection: Connection, device: UUID, attempt_id: UUID) -> Attempt:
    """The attempt whose session's device asks; `404 not_found` for every other device."""
    found = _locked(connection, attempt_id)
    if found is None or found.source != device:
        raise HubError("not_found")
    return found


def report(  # noqa: PLR0911 - each event, and an attempt past its transfer window, answers apart
    connection: Connection,
    device: UUID,
    *,
    attempt_id: UUID,
    event: str,
    now: datetime,
    reason: str | None = None,
    token: str | None = None,
    outcome: str | None = None,
) -> dict[str, Any]:
    """The target's report of an attempt (module docstring). Answers `{state}` with the attempt's state after the
    report, `go` for `started`, and for an ended attempt `keep_until`, until when its result stays open. A report of an
    attempt that already ended changes nothing and answers its state, so the target stops (a cancelled or lost
    attempt); an accepted attempt past `TRANSFER_WINDOW` ends `lost` (`transfer_timeout`) on this report as on the
    source's poll."""
    if event not in EVENTS:
        raise HubError("request_invalid")
    served(now)
    found = of_target(connection, device, attempt_id)
    if found.state in ENDED:
        if found.state == "ended":  # a repeated `ended` (a target that restarted): the time its result stays open
            return {"state": "ended", "go": False, "keep_until": _keep_until(connection, found.id)}
        return {"state": found.state, "go": False}
    gone = source_gone(connection, found, now)
    if gone is not None and not (event == "started" and _started_elsewhere(connection, found)):
        return _gone(connection, found, now, gone)  # a start of an operation that started elsewhere answers `duplicate`
    if found.state == "accepted" and found.accepted_at is not None and found.accepted_at <= now - TRANSFER_WINDOW:
        # the workspace did not arrive in the window: the hub ends the attempt whoever asks first - the target's report
        # as well as the source's poll (`settle`), so a silent source never leaves the wait to a device (rule E-76)
        _end(connection, found.id, "lost", REASON_TRANSFER, now=now)
        _give_back(connection, found.work_start, now)
        return {"state": "lost", "go": False}
    lease = now + ATTEMPT_LEASE
    if event == "accepted":
        return _accepted(connection, found, now, lease)
    if event == "refused":
        return _refused(connection, found, now, reason)
    if event == "alive":
        _renew(connection, found.id, lease)
        return {"state": found.state, "go": False}
    if event == "started":
        return _started(connection, found, now, lease, token)
    if outcome not in OUTCOMES or found.state != "running":  # ended
        raise HubError("request_invalid")
    _end(connection, found.id, "ended", None, now=now, outcome=outcome)
    return {"state": "ended", "go": False, "keep_until": format_time(now + RESULT_KEEP)}


SESSION_ENDED = ("stopping", "stopped", "failed")
"""The session states in which its placed run ends (`source_gone`, and the run tickets of
`agent_hub.capacity.starts.dispatch`): only a session that ends. A session that is suspended for being idle, resumes or
gets a new sandbox keeps its run, as a run on its own device went on before placed runs."""
SOURCE_GONE = "source_gone"
"""The reason of an attempt ended before its start because its source no longer holds its ticket."""


def source_gone(connection: Connection, found: Attempt, now: datetime) -> str | None:
    """Why the source no longer holds the live attempt `found`, None while it does: the hub, not a device, ends an
    attempt whose source is gone (rule E-76). Its task `closed` (`task_closed`), its session ending
    or ended (`SESSION_ENDED`, `session_ended`), its operation no longer accepted or executing (`operation_ended`);
    before the start also its ticket's time lapsed (`source_gone`: the source renews the ticket's `expires_at` for one
    attempt lease with every ask, also while it streams the workspace and after the grant went back at `accepted`,
    `agent_hub.capacity.starts._placed_run` and `agent_runner.runplace.source`, so a source has the same time as a
    target before it counts as silent, and `lapsed` grants the hub's own time away). One statement over primary
    keys; the ticket, its session and its task are there by foreign keys, an operation that is not (no foreign key)
    counts as ended."""
    row = connection.execute(
        "SELECT w.expires_at, s.state, t.state, o.state FROM hub.work_start w"
        " JOIN hub.session s ON s.id = w.session_id JOIN hub.task t ON t.id = s.task_id"
        " LEFT JOIN hub.operation o ON o.id = %s WHERE w.seq = %s",
        (found.operation_id, found.work_start),
    ).fetchone()
    assert row is not None  # the attempt's ticket by its foreign key, the ticket's session and task by theirs
    expires, session_state, task_state, operation_state = row
    if task_state == "closed":
        return "task_closed"
    if session_state in SESSION_ENDED:
        return "session_ended"
    if operation_state not in LIVE_OPERATION:
        return "operation_ended"
    if found.state != "running" and lapsed(expires, now):
        return SOURCE_GONE
    return None


def _gone(connection: Connection, found: Attempt, now: datetime, reason: str) -> dict[str, Any]:
    """End the attempt `cancelled` with `reason` (`source_gone`), answered to its target, which stops and frees its VM.
    Before the start and only for a lapsed ticket time the ticket stays open without a target: nothing ran, so a
    source that asks again is judged anew; every other reason closes it."""
    _end(connection, found.id, "cancelled", reason, now=now)
    if reason == SOURCE_GONE:
        connection.execute(
            "UPDATE hub.work_start SET target = NULL, retry_at = %s WHERE seq = %s AND closed_at IS NULL",
            (now, found.work_start),
        )
    else:
        connection.execute(
            "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
            (now, found.work_start),
        )
    return {"state": "cancelled", "go": False}


def _keep_until(connection: Connection, attempt_id: UUID) -> str:
    """Until when the hub keeps the result of an ended attempt open (`RESULT_KEEP` after its end): the target keeps its
    sealed copy that long and no longer (rule E-76: the hub's time, not the device's)."""
    row = connection.execute("SELECT ended_at FROM hub.run_placement WHERE id = %s", (attempt_id,)).fetchone()
    assert row is not None
    assert row[0] is not None
    return format_time(row[0] + RESULT_KEEP)


ACCEPTED = (
    "WITH a AS (UPDATE hub.run_placement SET state = 'accepted', accepted_at = %(now)s, expires_at = %(lease)s"
    " WHERE id = %(id)s RETURNING work_start)"
    " UPDATE hub.work_start w SET target = NULL FROM a WHERE w.seq = a.work_start AND w.closed_at IS NULL"
)
"""The attempt becomes `accepted` and its ticket gives its grant back, in one statement by primary keys
(`_accepted`)."""


def _accepted(connection: Connection, found: Attempt, now: datetime, lease: datetime) -> dict[str, Any]:
    """`placed` becomes `accepted`; a repeated `accepted` renews the lease. A `running` attempt is never accepted
    again and its lease is not renewed: a target that lost its run (a restart of its daemon) answers it that way, and
    the lease then ends the attempt `lost` (module docstring; the run is never started twice).

    With `accepted` the target holds the run's VM, so the ticket gives its grant on the target back in the same
    statement (`ACCEPTED`): the target's one start at a time is free for its own work and CI VMs and other placed runs
    while the workspace streams (up to `TRANSFER_WINDOW`), and its RAM is no longer booked beside the VM it reports, as
    a work VM's grant ends after its boot. The ticket stays open and its source keeps renewing its time
    (`source_gone`); the attempt counts on the target from now on by its own row and lease (`occupancy.COUNTS`)."""
    if found.state == "placed":
        connection.execute(ACCEPTED, {"now": now, "lease": lease, "id": found.id})
        return {"state": "accepted", "go": False}
    if found.state == "accepted":
        _renew(connection, found.id, lease)
    return {"state": found.state, "go": False}


def _refused(connection: Connection, found: Attempt, now: datetime, reason: str | None) -> dict[str, Any]:
    if found.state == "running":
        raise HubError("request_invalid")  # a started run ends with `ended`, never by a refusal
    _end(connection, found.id, "refused", reason or "refused", now=now)
    _give_back(connection, found.work_start, now)
    return {"state": "refused", "go": False}


def _started(
    connection: Connection, found: Attempt, now: datetime, lease: datetime, token: str | None
) -> dict[str, Any]:
    """`go: true` exactly once per operation (module docstring): to the first token of its one live attempt, again to
    the same token; never while another attempt of the operation started."""
    if token is None or len(token) != TOKEN_HEX:
        raise HubError("request_invalid")
    if _started_elsewhere(connection, found):  # the operation started under another attempt: never a second start
        _end(connection, found.id, "cancelled", "duplicate", now=now)
        return {"state": "cancelled", "go": False}
    if found.state == "accepted":
        connection.execute(
            "UPDATE hub.run_placement SET state = 'running', started_at = %s, start_nonce = %s, expires_at = %s"
            " WHERE id = %s AND state = 'accepted'",
            (now, token, lease, found.id),
        )
        connection.execute(
            "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
            (now, found.work_start),
        )
        return {"state": "running", "go": True}
    if found.state == "running" and found.start_nonce == token:
        _renew(connection, found.id, lease)
        return {"state": "running", "go": True}  # the first answer was lost: the same start, not a second one
    return {"state": found.state, "go": False}


def _started_elsewhere(connection: Connection, found: Attempt) -> bool:
    """Another attempt of the attempt's operation started (one statement over the operation's unique index)."""
    row = connection.execute(
        "SELECT 1 FROM hub.run_placement WHERE operation_id = %s AND id <> %s AND started_at IS NOT NULL",
        (found.operation_id, found.id),
    ).fetchone()
    return row is not None


def _renew(connection: Connection, attempt_id: UUID, lease: datetime) -> None:
    connection.execute("UPDATE hub.run_placement SET expires_at = %s WHERE id = %s", (lease, attempt_id))


def cancel(connection: Connection, device: UUID, *, attempt_id: UUID, reason: str, now: datetime) -> dict[str, Any]:
    """The source ends its attempt (module docstring): `cancelled` while it lives, the ticket closed; an attempt that
    ended keeps its state. The target stops once its desired state no longer lists it. `target` and `session` of the
    answer are the route's own, to tell them (`agent_hub.runplace.routes`)."""
    if reason not in REASON_CANCEL:
        raise HubError("request_invalid")
    found = of_source(connection, device, attempt_id)
    if found.state in LIVE:
        _end(connection, found.id, "cancelled", reason, now=now)
        connection.execute(
            "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
            (now, found.work_start),
        )
        return {"state": "cancelled", "target": str(found.target), "session": str(found.session_id)}
    return {"state": found.state, "target": str(found.target), "session": str(found.session_id)}


def orders_read(device: UUID) -> Read:
    """The read of `announced_orders`."""
    return Read(
        "SELECT p.id, p.operation_id, p.session_id, p.task_id, t.org_id, t.wg_id, p.source, p.cpus, p.state,"
        " p.expires_at FROM hub.run_placement p JOIN hub.task t ON t.id = p.task_id"
        " WHERE p.target = %s AND p.state IN ('placed', 'accepted', 'running')"  # the predicate of the partial index
        " ORDER BY p.created_at, p.id",
        (device,),
    )


def announced_orders(connection: Connection, device: UUID) -> list[dict[str, Any]] | None:
    """`run_placements` of the device's desired state, None for a device that did not announce `run.placed`: its live
    attempts with what it needs to carry one out - the source to fetch from and seal to, the session and task the VM is
    billed to, the cores; never the command, the workspace or a credential (those come sealed from the source). The
    feature comes from the row the device state keeps, the live attempts by `run_placement_target`
    (`agent_hub.runplace.device_state`)."""
    if not announced(connection, device, RUN_PLACED):
        return None
    return [_order(row) for row in kept.rows(connection, orders_read(device))]


def _order(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "placement_id": str(row[0]),
        "operation_id": str(row[1]),
        "session_id": str(row[2]),
        "task_id": str(row[3]),
        "org_id": str(row[4]),
        "wg_id": str(row[5]),
        "source": str(row[6]),
        "cpus": int(row[7]),
        "state": str(row[8]),
        "expires_at": format_time(row[9]),
    }
