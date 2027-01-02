"""Children that run on another device than their parent (ADR-631 section 7, contracts/changes/ADR-631.md).

The hub places such a child (`agent_hub.operations.placement`) and from then on carries what passed between the
parent's and the child's device locally before:

- **Instructions** (`hub.child_prompt`, one row per instruction of a child on another device): the `subagent.request`
  is the first one (`record_start`, written with the child); every `subagent.instruct` and `subagent.stop` of the parent
  is **routed** by the parent's device with the outbox item `child_prompt` (step `routed`). The hub takes it only from
  the device the parent session (the operation's session) runs on now and only for a session whose
  `parent_session_id` is that session (else `403 forbidden`; an unknown operation or session `404 not_found`, another
  type, a child on the parent's device or an operation that is not `accepted` or `executing` - refused or ended -
  `request_invalid`). A routed stop moves the child to `stopping` (the stop of any session: the hint `session.control`
  and its device's reconcile end it); every other instruction is listed to the child's device with its
  `operation.params` event (`child_prompts` of the child in `sessions`, `placed`: at most `LIST_MAX` per child, oldest
  first, only while its operation is `accepted` or `executing`) until that device answers step `accepted`, or step
  `refused` with the code when it can never hand it over - only for a session that runs on it and an instruction
  routed to it; the first answer counts. Repeated items change nothing and send no hint: a device answers again with
  every reconcile while the hub still lists the instruction, so a hint for each repetition made the devices of parent
  and child reconcile, and answer, over and over while their outboxes were late.
- **What the parent's device sees** (`remote_children` of its device state, `listing`): every child of its sessions on
  another device that has not ended or ended within `RECENT`, with its state and the `subagent.instruct` operations
  the child's device accepted (`accepted`) or refused (`refused`, with the code) whose operation the parent's device
  has not completed yet, at most `LIST_MAX` each (`INSTRUCT`: never the request or a stop). A child that failed at
  its start because no model access serves the model it took from its owner's setting for subagents is listed with
  `setting_failure` `{model_id, reason}` (ADR-1032 section 3), so the parent's device fails the `subagent.request`
  with the sentence that names the setting, as for a child on its own device. To a device that announced
  `subagent.retry` a child is also listed with `retry_of` and `operation_id` when it is the hub's next attempt of a
  child a device refused for lack of capacity, or whose start did not come up (`agent_hub.sessions.child_retry`), and
  with `reason`: the failure reason of a failed child, or why a child without a device waits, as the scheduler judged it
  last (`state_reason` of the waiting child, ADR-2928) - left out while no pass has judged it -, or `access_pending`
  (`agent_hub.models.pending.UNDECIDED`): the child has its device, and the hub has not decided its model access yet.
  A child between two turns, and one whose end waits for a running job, is listed with `wait` when the hub's record
  names what it waits for (`agent_hub.sessions.child_wait`, ADR-4686).
- **What keeps the task** (`busy`, for the release decision of ADR-631 section 2): a child on another device that
  is not `idle`, `suspended` or ended, or one that has not ended with an instruction routed to it that its device has
  neither accepted nor refused while its operation is `accepted` or `executing` (a refused instruction, or one whose
  operation ended, keeps nothing) or with a job running in one of its work VMs or of a session below it on its device
  (since the addendum PR-5503 of ADR-093), which its device reports with `jobs`
  of the child's `session_transition` (`jobs`, `hub.child_jobs`: one row per run, kept with its `ended_at` after the
  run ended, E-66; section 5: such a job runs on after the child's turn and a move would end it). It answers
  `remote_child_reported_busy` of `agent_hub.capacity.marks` (ADR-631 step 3, #672), which returns
  `remote.busy(connection, task_id) is not None` for `marks.busy` and `marks.cut_prompt`, the release decision and the
  cut pre-filter of the job of ADR-631 and of the queue rule of ADR-953 (`agent_hub.capacity.stuck`). `busy`
  counts a child on another device than its parent (`ELSEWHERE`), while #672 compares with the device of the task's
  main session. A grandchild
  on device B whose parent is itself a child placed on B counts there by its state (#672's `remote_child_busy`), and
  its jobs count with that parent: its device reports `jobs` only for a child placed for a parent on another device
  (`parent_elsewhere`, the contract's `jobs`), for the sessions below it as well, and `jobs` keeps only such a child. A
  child there that worked and has
  not ended keeps the task as well while it rests: `remote_child_busy` counts it, not `busy` (05-runner.md section 6.7).
- **The end** (`agent_hub.sessions.transitions.record`): a session that ends lists every child of it on another device
  `stopping` (`stopping_children`); the parent's device ends only its local children.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.device.features import SUBAGENT_RETRY, announced
from agent_hub.errors import HubError
from agent_hub.models.pending import UNDECIDED
from agent_hub.outbox.base import ItemContext
from agent_hub.outbox.bodies import ChildPromptBody
from agent_hub.scheduler import load
from agent_hub.sessions import child_wait, job_end
from agent_hub.sessions.derive import FINAL, STOPPED, STOPPING
from agent_hub.sessions.rows import session_frame
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task
from agent_hub.sessions.transitions import SessionRow, hub_transition, lock_session

Connection = psycopg.Connection[Any]
RECENT = timedelta(hours=1)
"""An ended child stays in `remote_children` this long, so its parent's device learns its end and final state."""
SETTING_REASONS = frozenset({"model_access_unavailable", "model_quota_exhausted", "combination_unavailable"})
"""The failure reasons of a child no model access serves (`agent_hub.models.access.UNAVAILABLE`, `QUOTA`, and for a
task pinned to a combination whose access does not serve the model `combination_unavailable`, ADR-1027): for a child
that took the model of its owner's setting for subagents `listing` names the model and the reason
(`setting_failure`, ADR-1032 section 3)."""
INSTRUCT = "subagent.instruct"
"""The only type `listing` names in `accepted` and `refused` (the contract): never the `subagent.request` a child was
placed with, nor a `subagent.stop`, which the hub marks accepted itself when it stops the child (`_routed`)."""
STOP = "subagent.stop"
ROUTED = frozenset({INSTRUCT, STOP})
RESTING = ("idle", "suspended", "stopped", "failed")
"""States of a child on another device that do not keep its task (section 2)."""
CONTROL_HINT = "session.control"
RECONCILE_HINT = "reconcile"
ELSEWHERE = "c.device_id IS DISTINCT FROM p.device_id"
"""SQL over a child `c` and its parent `p`: the child runs on another device than its parent."""
LIVE = ("accepted", "executing")
"""States of an operation whose instruction may still be routed, listed or answered (not refused, not ended)."""
LIVE_SQL = "('accepted', 'executing')"
OPEN_SQL = "(r.accepted_at IS NULL AND r.refusal IS NULL)"
"""SQL over `hub.child_prompt r`: neither accepted nor refused by the child's device."""
LIST_MAX = 100
"""At most this many instructions per child in `child_prompts`, `accepted` and `refused` (the contract's maxItems)."""
MOVED_REQUEST_SQL = (
    "EXISTS (SELECT 1 FROM hub.session a WHERE a.id = r.session_id AND a.retry_of IS NOT NULL"
    " AND a.origin_operation_id = r.operation_id)"
)
"""SQL over `hub.child_prompt r`: the request of the hub's next attempt of a refused child, moved to it
(`agent_hub.sessions.child_retry`)."""


def elsewhere(connection: Connection, child_id: UUID | str) -> bool:
    """The child runs on another device than its parent."""
    row = connection.execute(
        f"SELECT {ELSEWHERE} FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id WHERE c.id = %s",
        (child_id,),
    ).fetchone()
    return row is not None and bool(row[0])


def record_start(connection: Connection, child_id: UUID, operation_id: UUID, now: datetime) -> None:
    """The `subagent.request` as the first instruction of a child placed on another device."""
    connection.execute(
        "INSERT INTO hub.child_prompt (operation_id, session_id, routed_at) VALUES (%s, %s, %s)",
        (operation_id, child_id, now),
    )


def placed(connection: Connection, session_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """`handed` for each of `session_ids` whose parent runs on another device."""
    found = handed(connection, session_ids)
    return {child: prompts for child, (elsewhere_, prompts) in found.items() if elsewhere_}


HANDED_SQL = (
    f"SELECT c.id, {ELSEWHERE} FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
    f" WHERE c.id = ANY(%s::uuid[]) AND ({ELSEWHERE}"
    " OR EXISTS (SELECT 1 FROM hub.child_prompt r WHERE r.session_id = c.id))"
)
"""The children of `handed` among some sessions, by their primary keys, and whether their parent runs on another
device; `hub.child_prompt` by its index on `session_id`."""


def handed(connection: Connection, session_ids: list[str]) -> dict[str, tuple[bool, list[dict[str, Any]]]]:
    """For each of `session_ids` that the hub placed itself: whether its parent runs on another device, and its
    instructions but stops that its device has
    neither accepted nor refused (`OPEN_SQL`) while their operation is `accepted` or `executing` (`LIVE_SQL`), at most
    `LIST_MAX`, oldest first (`child_prompts`, module docstring). The request of the hub's next attempt of a refused
    child (`agent_hub.sessions.child_retry`) is listed whatever its operation's state (`MOVED_REQUEST_SQL`): the
    parent's device completed that `subagent.request` when the refused child's start ran on it.

    A child on its parent's own device is one of them when the hub placed it there after its registration (ADR-2928,
    `agent_hub.sessions.child_retry`): only such a child has a request in `hub.child_prompt`. Its runner starts it by
    that request like a child of a parent elsewhere."""
    return kept.alone(connection, handing(session_ids))


_OPEN_PROMPTS = (
    "SELECT session_id, operation_id, params_event_id, triggered_by FROM (SELECT r.session_id, r.operation_id,"
    " r.routed_at, o.params_event_id, o.triggered_by, row_number() OVER (PARTITION BY r.session_id"
    " ORDER BY r.routed_at, r.operation_id) AS n FROM hub.child_prompt r JOIN hub.operation o"
    f" ON o.id = r.operation_id WHERE r.session_id = ANY(%s::uuid[]) AND {OPEN_SQL} AND o.type <> %s"
    f" AND (o.state IN {LIVE_SQL} OR {MOVED_REQUEST_SQL})) w WHERE n <= %s ORDER BY routed_at, operation_id"
)
"""The open instructions of `handed`, for the children its first statement found."""


def handing(session_ids: list[str]) -> kept.Asking[dict[str, tuple[bool, list[dict[str, Any]]]]]:
    """`handed` in rounds (`agent_hub.db.kept.rounds`): the children, then their open instructions."""
    (placed_here,) = yield [Read(HANDED_SQL, (session_ids,))]
    found: dict[str, tuple[bool, list[dict[str, Any]]]] = {str(row[0]): (bool(row[1]), []) for row in placed_here}
    if not found:
        return found
    (prompts,) = yield [Read(_OPEN_PROMPTS, (list(found), STOP, LIST_MAX))]
    for child, operation, event, triggered in prompts:
        found[str(child)][1].append(
            {
                "operation_id": str(operation),
                "params_event_id": str(event),
                "triggered_by": None if triggered is None else str(triggered),
            }
        )
    return found


_CHILD_COLUMNS = (
    "id, parent_session_id, state, subagent_setting_model, state_reason, retry_of, origin_operation_id, device_id,"
    " created_at, retry_wait_until, meaning"
)
_REMOTE_CHILD = (
    "parent_device_id = d.device AND parent_device_id IS NOT NULL AND parent_device_id IS DISTINCT FROM device_id"
)
"""SQL over a session: a child whose parent runs on the device `d.device` and that itself runs elsewhere, by its own
columns - with the literal predicate of the partial index `session_remote_child`, so every plan matches it."""
_LISTING_COLUMNS = (
    "SELECT c.id, c.parent_session_id, c.state, ARRAY(SELECT r.operation_id::text FROM hub.child_prompt r"
    " JOIN hub.operation o ON o.id = r.operation_id WHERE r.session_id = c.id AND r.accepted_at IS NOT NULL"
    f" AND o.type = %(instruct)s AND o.state IN {LIVE_SQL} ORDER BY r.routed_at, r.operation_id"
    " LIMIT %(max)s), ARRAY(SELECT ARRAY[r.operation_id::text, r.refusal] FROM hub.child_prompt r"
    " JOIN hub.operation o ON o.id = r.operation_id WHERE r.session_id = c.id AND r.refusal IS NOT NULL"
    f" AND o.type = %(instruct)s AND o.state IN {LIVE_SQL} ORDER BY r.routed_at, r.operation_id LIMIT %(max)s),"
    " c.subagent_setting_model, c.state_reason, c.retry_of, c.origin_operation_id, c.device_id IS NULL,"
    " EXISTS (SELECT 1 FROM hub.access_pending u WHERE u.occasion = 'session' AND u.subject = c.id::text"
    " AND u.trigger = 'child' AND u.decided_at IS NULL),"
    f" {child_wait.COLUMNS}"
)
_LISTING_FROM = (
    " FROM (SELECT %(device)s::uuid AS device OFFSET 0) d"
    f" CROSS JOIN LATERAL ((SELECT {_CHILD_COLUMNS} FROM hub.session WHERE {_REMOTE_CHILD} AND ended_at IS NULL)"
    f" UNION ALL (SELECT {_CHILD_COLUMNS} FROM hub.session WHERE {_REMOTE_CHILD}"
    " AND ended_at > %(since)s AND ended_at <= %(until)s::timestamptz)) c"
    " CROSS JOIN LATERAL (SELECT p.device_id FROM hub.session p WHERE p.id = c.parent_session_id LIMIT 1) p"
    f"{child_wait.JOINS}"
    f" WHERE p.device_id = d.device AND {ELSEWHERE}"
    " ORDER BY c.created_at, c.id"
)
LISTING_SQL = _LISTING_COLUMNS + _LISTING_FROM
"""`remote_children` of a device (`listing`): the children whose parent runs on the device and that run elsewhere
and have not ended or ended within `RECENT` (ADR-1191, V1 of `docs/platform/hub-call-inventory.md`). They come from
two ranges of the partial index `session_remote_child` (`parent_device_id`, `ended_at`) WHERE the child runs on
another device than its parent (hub migrations `20261224133000_session_parent_device_kept` and
`20261224133001_session_remote_child`): the device's children without an end and those that ended within the window.
`parent_device_id` (#2046) is the parent's `device_id`, kept by the triggers of the first migration; each child's
parent is still read by its primary key and held to the device and `ELSEWHERE`, so the answer never rests on the copy
alone. The cost follows the device's own remote children of the hour, never the sessions the device ran before (the
join over `p.device_id` read every one of them: two parallel sequential scans of `hub.session` and a hash join, 35.7
ms at 300,000 ended sessions of the device) and never the other devices' children (the index of 3be63086 over every
child's end read all of the hub's running and recent children, about 26 ms at 4,000).

The device comes from a subquery of one row that the planner keeps (`d`, `OFFSET 0`), and the children are a lateral
subquery over it: their index scans take the device as a parameter of a nested loop, which never runs in parallel.
With the device as a constant the planner multiplied the device's share of the column with the share of running
sessions, guessed about 2,000 rows for 1 and chose a Gather Merge of two workers, about 43 ms of worker start for
0.3 ms of work (the custom plans of the first ten calls of a connection). For the generic plan a prepared statement
keeps after its first runs: the window is a range with two parameters, the upper one `infinity` (`UNTIL`), which
excludes nothing - with a lower bound alone a generic plan takes a third of the index for it
(`agent_hub.central.device_state.ROUTED`); and the parent is a lateral subquery with `LIMIT 1`, one probe of
`session_pkey` per child, which the planner can neither pull up nor turn into a join that starts from the device's
sessions (`session_device`). The rows, their order and their fields are those of the join before; what a child between
two turns waits for comes with them by probes of two primary keys (`agent_hub.sessions.child_wait.JOINS`)."""
UNTIL = "infinity"
"""The upper bound of the window of ended children in `LISTING_SQL`: none (module docstring of `LISTING_SQL`)."""


def listing_read(device_id: UUID, now: datetime) -> Read:
    """The read of `listing`."""
    return Read(
        LISTING_SQL,
        {"instruct": INSTRUCT, "max": LIST_MAX, "since": now - RECENT, "until": UNTIL, "device": device_id},
    )


def listing(connection: Connection, device_id: UUID, now: datetime) -> list[dict[str, Any]]:
    """`remote_children` of the device (module docstring, `LISTING_SQL`), oldest first. While the hub switch
    `child_anywhere` is off, a first child left waiting from a time it was on is listed without `reason` until the
    sweep ends it (`agent_hub.scheduler.reschedule`): no pass judges it any more."""
    anywhere = load.child_anywhere()
    rows = kept.rows(connection, listing_read(device_id, now))
    retries = bool(rows) and announced(connection, device_id, SUBAGENT_RETRY)
    found = []
    for row in rows:
        child, parent, state, accepted, refused, from_setting, reason, first, request, waiting, undecided, *waits = row
        item: dict[str, Any] = {"session_id": str(child), "parent_session_id": str(parent), "state": state}
        if accepted:
            item["accepted"] = list(accepted)
        if refused:
            item["refused"] = [{"operation_id": operation, "code": code} for operation, code in refused]
        if state == "failed" and from_setting is not None and reason in SETTING_REASONS:
            # no access serves the model of the owner's setting for subagents: the parent's device says so
            item["setting_failure"] = {"model_id": from_setting, "reason": reason}
        if retries:
            judged = reason if state == "failed" or (waiting and (first is not None or anywhere)) else None
            if state == "requested" and undecided:
                judged = UNDECIDED
            item |= _retry_fields(first, request, state, judged)
        wait = child_wait.wait_of(state, waits, now)
        if wait is not None:
            item["wait"] = wait
        found.append(item)
    return found


REFUSED_SQL = (
    "SELECT c.id::text, (SELECT a.id::text FROM hub.session a WHERE a.retry_of = COALESCE(c.retry_of, c.id)"
    " AND a.id <> c.id AND a.created_at >= c.ended_at ORDER BY a.created_at, a.id LIMIT 1)"
    " FROM hub.session p JOIN hub.session c ON c.parent_session_id = p.id"
    # the literals of the index predicate, never parameters: a generic plan matches the partial index only so
    " WHERE p.device_id = %s AND p.state NOT IN ('stopped', 'failed')"
    " AND c.state = 'failed' AND c.state_reason IN ('capacity_exhausted', 'stalled') AND c.first_working_at IS NULL"
    " ORDER BY c.ended_at, c.id"
)
"""The refused children of a device's sessions (`refused`), driven by the device's sessions that have not ended: the
partial index `session_device_live` (`device_id`, predicate as above), their children by `session_parent`, the attempt
by `session_retry_of`. The cost follows the sessions running on the device now, never its history (ADR-1191 section
6).

The attempt of a refused child `c` is the first of its chain created at or after `c.ended_at`: the transaction that
stores the refusal sets `ended_at` and creates the attempt with the same time (`agent_hub.sessions.transitions.apply`,
`agent_hub.sessions.child_retry.start`), so the two never depend on two clocks. The child's `created_at` is no anchor:
it was taken in another transaction, possibly by another hub process, and an attempt created in the same millisecond
(or by a clock behind it) would sort before the child by its random ID bits and go unlisted - the parent's device would
learn that no attempt follows."""


def refused_read(device_id: UUID) -> Read:
    """The read of `refused`."""
    return Read(REFUSED_SQL, (device_id,))


def refused(connection: Connection, device_id: UUID) -> list[dict[str, Any]]:
    """`refused_children` of the device state, for a device that announced `subagent.retry`: every child of its
    sessions that have not ended that a device refused with `capacity_exhausted`, or whose start the hub ended
    `stalled` (ADR-2928), before it ever worked, with the hub's next attempt (`attempt_id`) or without one - then no
    attempt follows (`agent_hub.sessions.child_retry` decided so in the transaction that stored the end). Listed as
    long as the parent has not ended, whenever the device reads its state (no window: a device that reads it only hours
    later still learns the decision). The parent's device waits for nothing of its own: a refused child it does not
    find here yet is one the hub has not received."""
    rows = kept.rows(connection, refused_read(device_id))
    return [
        {"session_id": child} if attempt is None else {"session_id": child, "attempt_id": attempt}
        for child, attempt in rows
    ]


def _retry_fields(first: Any, operation: Any, state: str, reason: str | None) -> dict[str, Any]:
    """The fields of SUBAGENT-RETRY for a device that announced `subagent.retry` (`listing`): the chain and the request
    of the hub's next attempt of a child (`agent_hub.sessions.child_retry`), and why a child failed or waits for a
    device or for its model access (`reason`, None when neither or not judged)."""
    out: dict[str, Any] = {}
    if first is not None and operation is not None:
        out["retry_of"], out["operation_id"] = str(first), str(operation)
    if state in ("failed", "requested") and reason is not None:
        out["reason"] = reason
    return out


def busy(connection: Connection, task_id: UUID | str) -> str | None:
    """`remote_child` while a child of the task on another device works, or a child that has not ended holds an
    instruction its device has neither accepted nor refused and whose operation is live (`accepted` or `executing`:
    one the parent's device already completed or that failed keeps nothing) or - also when it is idle or suspended -
    has a job running in one of its work VMs (`jobs`; ADR-631 section 5: a move would end it), None otherwise: the
    task may move as far as its remote children go. It answers `remote_child_reported_busy` of
    `agent_hub.capacity.marks` (ADR-631 step 3, #672), which returns `remote.busy(connection, task_id) is not None`
    for `marks.busy` and `marks.cut_prompt` (module docstring, also for the jobs of a grandchild on its parent's
    device)."""
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
        f" WHERE c.task_id = %s AND {ELSEWHERE} AND (c.state <> ALL(%s) OR (c.state NOT IN ('stopped', 'failed')"
        " AND (EXISTS (SELECT 1 FROM hub.child_prompt r JOIN hub.operation o ON o.id = r.operation_id"
        f" WHERE r.session_id = c.id AND {OPEN_SQL} AND o.state IN {LIVE_SQL})"
        " OR EXISTS (SELECT 1 FROM hub.child_jobs j WHERE j.session_id = c.id AND j.ended_at IS NULL)))))",
        (task_id, list(RESTING)),
    ).fetchone()
    return "remote_child" if cast(tuple[bool], row)[0] else None


def with_jobs(connection: Connection, session_ids: list[str]) -> set[str]:
    """Those of `session_ids` with a job reported running (`jobs`, a run not ended), listed back to the child's device
    as `jobs: true`, so it reports again what the hub did not take."""
    return {str(row[0]) for row in kept.rows(connection, with_jobs_read(session_ids))}


def with_jobs_read(session_ids: list[str]) -> Read:
    """The read of `with_jobs`."""
    return Read(
        "SELECT session_id FROM hub.child_jobs WHERE session_id = ANY(%s::uuid[]) AND ended_at IS NULL",
        (session_ids,),
    )


KEPT_ABOVE_SQL = (
    "WITH RECURSIVE above (id) AS ("
    " SELECT s.parent_session_id FROM hub.session s WHERE s.id = %s AND s.parent_session_id IS NOT NULL"
    " UNION SELECT a.parent_session_id FROM above b CROSS JOIN LATERAL"
    " (SELECT s.parent_session_id FROM hub.session s WHERE s.id = b.id LIMIT 1) a"
    " WHERE a.parent_session_id IS NOT NULL)"
    " SELECT DISTINCT k.device_id FROM above b CROSS JOIN LATERAL (SELECT s.device_id FROM hub.session s"
    f" WHERE s.id = b.id AND s.state = '{STOPPING}' AND s.state_reason = '{job_end.REASON}' LIMIT 1) k"
    " WHERE k.device_id IS NOT NULL"
)
"""The devices of the sessions above a session whose ends wait for a job (`agent_hub.sessions.job_end`): one probe of
the primary key per session of the chain up, whose length is the depth of the session."""


def tell_kept_above(connection: Connection, session_id: UUID | str, effects: Any) -> None:
    """A job of the session, or the session itself, ended, which may be what the end of a session above it waits for:
    that session's device reads its state at once (ADR-088 amendment PR-5819), not with its next periodic reconcile."""
    for row in connection.execute(KEPT_ABOVE_SQL, (session_id,)).fetchall():
        effects.hint(row[0], RECONCILE_HINT, {})


def jobs(connection: Connection, session_id: UUID | str, running: bool, now: datetime) -> bool:
    """The device of a child on another device than its parent reports whether a job runs in one of the child's work
    VMs or of a session below it there (`jobs` of its `session_transition`; the handler checked that the child runs on
    the pushing device). The report of any other session is left out: only a child elsewhere keeps its parent's task by
    it (`busy`).
    The hub deletes and overwrites nothing (E-66): a run is one row from its first running report (`reported_at`, kept
    by every repeated one) to the report that none runs (`ended_at`); a running report after an end opens a new row.
    True when the report ended a run."""
    if not running:
        ended = connection.execute(
            "UPDATE hub.child_jobs SET ended_at = %s WHERE session_id = %s AND ended_at IS NULL", (now, session_id)
        )
        return ended.rowcount > 0
    connection.execute(
        "INSERT INTO hub.child_jobs (id, session_id, reported_at) SELECT %s, c.id, %s FROM hub.session c"
        f" JOIN hub.session p ON p.id = c.parent_session_id WHERE c.id = %s AND {ELSEWHERE}"
        " ON CONFLICT (session_id) WHERE ended_at IS NULL DO NOTHING",
        (uuid7(), now, session_id),
    )
    return False


def stopping_children(connection: Connection, task: TaskRow, session_id: UUID, now: datetime, *, effects: Any) -> None:
    """List every child of the ended session `session_id` that runs on another device `stopping` (module docstring);
    the caller holds the task and the session."""
    rows = connection.execute(
        "SELECT c.id, c.task_id, c.device_id, c.state FROM hub.session c"
        f" JOIN hub.session p ON p.id = c.parent_session_id WHERE p.id = %s AND {ELSEWHERE}"
        " AND c.state NOT IN ('stopping', 'stopped', 'failed') ORDER BY c.id FOR NO KEY UPDATE OF c",
        (session_id,),
    ).fetchall()
    for row in rows:
        _stop(connection, task, SessionRow(*row), now, effects)


def _stop(connection: Connection, task: TaskRow, child: SessionRow, now: datetime, effects: Any) -> None:
    """The stop of a session with a device (as `agent_hub.tasks.service.control`): `stopping` and the hint
    `session.control` for its device; a session already ending is left as it is, except that an end that kept the
    jobs keeps them no more."""
    if child.device_id is None:
        # the hub's next attempt of a refused child that waits for a device (`agent_hub.sessions.child_retry`): no
        # device ends it, so the hub does
        hub_transition(connection, task, child, STOPPED, now, actor=HUB, effects=effects)
        return
    stopped = hub_transition(connection, task, child, STOPPING, now, actor=HUB, effects=effects)
    if not stopped and job_end.at_once(connection, child.id):
        # also a child that was ending with its jobs kept (`job_end`): the parent's stop ends it at once
        stopped = True
        effects.org_frame(task.org_id, "session", session_frame(connection, child.id))
    if stopped:
        effects.hint(child.device_id, CONTROL_HINT, {"session_id": str(child.id), "action": "stop"})


def handle(item: ItemContext, body: ChildPromptBody) -> None:
    """The outbox item `child_prompt` (module docstring), after the base handler: it already checked the device time
    and the pushing device - for `routed` the device of the operation's session, for `accepted` and `refused` the
    device of the child (`agent_hub.outbox.handlers_child_prompt.handle`) - so this extension checks neither again."""
    if body.step == "routed":
        _routed(item, body)
    else:
        _answered(item, body)


def _routed(item: ItemContext, body: ChildPromptBody) -> None:
    connection = item.connection
    row = connection.execute(
        "SELECT o.type, o.task_id, c.parent_session_id = o.session_id, c.device_id = p.device_id, o.state"
        " FROM hub.operation o JOIN hub.session p ON p.id = o.session_id JOIN hub.session c ON c.id = %s"
        " WHERE o.id = %s",
        (body.session_id, body.operation_id),
    ).fetchone()
    op_type, task_id, own_child, same_device, op_state = cast(tuple[Any, ...], row)  # the base handler found both
    if not own_child:
        raise HubError("forbidden")  # the parent's device routes only for a child of the operation's session
    if op_type not in ROUTED or same_device or op_state not in LIVE:
        raise HubError("request_invalid")  # another type, a local child, or an operation refused or ended
    task = cast(TaskRow, lock_task(connection, task_id))
    child = cast(SessionRow, lock_session(connection, body.session_id))
    inserted = connection.execute(
        "INSERT INTO hub.child_prompt (operation_id, session_id, routed_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (operation_id) DO NOTHING RETURNING operation_id",
        (body.operation_id, body.session_id, item.now),
    ).fetchone()
    if inserted is None or child.state in FINAL:
        return
    if op_type == STOP:
        connection.execute(
            "UPDATE hub.child_prompt SET accepted_at = %s WHERE operation_id = %s", (item.now, body.operation_id)
        )
        _stop(connection, task, child, item.now, item.effects)
    elif child.device_id is not None:  # an attempt that waits for a device gets it listed once it is placed
        item.effects.hint(child.device_id, RECONCILE_HINT, {})


def _answered(item: ItemContext, body: ChildPromptBody) -> None:
    """Step `accepted` or `refused` of the child's device: the first answer of an instruction counts. Only that one
    writes and tells the parent's device; a repeated one changes nothing (module docstring)."""
    session_id = body.session_id
    refused = body.code if body.step == "refused" else None
    row = item.connection.execute(
        f"UPDATE hub.child_prompt r SET accepted_at = CASE WHEN %s::text IS NULL THEN %s::timestamptz END, refusal = %s"
        f" WHERE r.operation_id = %s AND r.session_id = %s AND {OPEN_SQL}"
        " RETURNING (SELECT p.device_id FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
        " WHERE c.id = %s)",
        (refused, item.now, refused, body.operation_id, session_id, session_id),
    ).fetchone()
    if row is None:
        answered = item.connection.execute(
            "SELECT 1 FROM hub.child_prompt WHERE operation_id = %s AND session_id = %s",
            (body.operation_id, session_id),
        ).fetchone()
        if answered is None:
            raise HubError("not_found")
        return
    item.effects.hint(cast(UUID, row[0]), RECONCILE_HINT, {})  # the parent's device lists the acceptance
