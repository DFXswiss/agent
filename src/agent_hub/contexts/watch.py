"""The central watch of merge conflicts of linked pull requests (ADR-608; 03-api.md section 6.1).

The owner on 2026-12-04: every session working on a pull request with conflicts is told, fully automatically and
centrally. Before, only the branch keeper of the device that opened a pull request watched it (`agent_runner.github.
keeper`, ADR-352), and only while that device still held a live main session of the task: a pull request another task
or a person opened, a task whose session moved to another device and a task whose session failed were never told.

The hub cannot read the index (`hub.pr_link` holds opaque tags, 04-crypto.md section 4.11a), so it does not read GitHub
itself. It decides centrally **who** watches what and keeps the result:

- **Assignment** (`assigned`, `GET /v1/device/pr-watch`): every link of an open task - whatever made it: the task's own
  `github.create_pull_request`, another task's, a person's `pr link` - with a sealed body and no final outcome, and
  every link with a sealed body whose auto-merge outcome is pending ("Auto-merge"), in a workgroup the device serves, is
  watched by the device of the task's **newest main session**, in whatever state that
  session is (working, idle, suspended, failed, stopped). That device holds the session's records, the person it acts
  for and the workgroup key, so it can open the link and read the pull request with the identity the task's operations
  use. When the task moves to another device (a new session, a failover), the watch moves with it at the next read.
  The answer also carries the notices that wait for the task (`notices`): those of tasks whose newest main session is
  on the device and live (not `failed`, `stopped` or `stopping`).
- **Report** (`report`, `POST /v1/device/pr-watch`): the watching device sends the state it read per link - `clean`,
  `conflict` with its opaque `conflict_key`, `checking` (GitHub has not computed it, or the device could not read the
  link this round), `merged` or `closed` - and, when it told a session of the conflict, that session
  (`told_session_id`). An item of a link the device does not watch (unknown link, another device's task, a closed task
  or a session that is no longer the newest) answers `found: false` and changes nothing. The hub keeps the state in
  `hub.pr_link_watch` (`checked_at`, `conflict_since`, `told_*`), which `GET /v1/workgroups/{wg}/pr-links`, the single
  link read and the `link` of the involvement answer (ADR-650, `pr show`) show as `watch`; `checked_at` is the time of
  the newest report that read the pull request (for a link whose first report was `checking`, the time of that report:
  the row exists from the first report on), `polled_at` (internal) the time of the newest report at all, which orders
  the assignment.
- **A conflict without a live session** (an item with `notice`, the sealed notice text): the hub keeps the notice for
  the task (`hub.pr_link_notice`, one per link, a newer conflict replaces it) and starts a new main session of an open
  task whose newest main session ended `failed` or `stopped` - not one a person stopped (audit `session.control`
  `stop`), not a failure a person must change (only where HOT-51 itself would start an attempt, `_may_restart`, and
  not once it gave up on the task), not a session this watch started itself (at most one start in a row, no loop),
  and never a closed task. The session's first transition
  `requested` carries the reason `WAKE_REASON` and no `triggered_by` (the hub chooses nobody it acts for); like
  HOT-51's attempt it takes over the prompts its predecessor did not deliver - each turn acts for its prompt's author,
  the notice for the person sealed into it - and HOT-51's count of attempts goes on across it
  (`prompts.RETRY_REASONS`: the watch and HOT-51 never restart a task in turn without end); the report takes the prompt
  lock of such a task before any other lock, then a key share of the reported links' rows, then the audit lock, before
  any other row, and never waits for a task row (`_lock`, `_task_free`), so a person's follow-up written at the same
  moment is received after the new session, and starts sessions only for the tasks it locked so (a session that ended
  later, or a task row another writer holds, waits for the next report); the device it is placed on
  delivers the notice as a prompt of the platform (`notices`), which names the person the turn acts for inside its
  sealed body. A notice that cannot be delivered now - a person stopped
  the session, no device is free - waits and goes to the next main session of the task. The answer per item says what
  happened (`wake`): `started` (a session was started for it), `live` (the newest main session lives and takes it),
  `waits` (it waits for the next session; when another writer holds the task row, nothing is kept and the device
  reports the conflict again with its next tick) or `told` (this conflict was told already, nothing kept).
- **Live** (PR-LIST-OPEN): a report that changes what a reader is shown of a link - its first report, another state,
  another conflict, or a state the hub no longer called current read again (`_shown_anew`) - sends the frame
  `pr_watch` `{wg_id, epoch, tag, watch}` after the commit, only to the readers of the link's workgroup, so an open
  "Pull requests" view updates the row as the device's read arrives; a `checking` of a stored state, a report that
  only confirms a current state and the report of a closed task's link (it changes no stored state) send nothing.
- **Closed tasks** are never reopened by the watch: their links are not assigned and a report of one is `found:
  false` - except a link whose auto-merge outcome is pending (below), which stays assigned until the device reported
  that outcome; its report only decides auto-merge and renews the link's `polled_at` (so it moves to the end of the
  assignment like every reported link): it stores no merge state, keeps no notice, starts no session and audits no
  `pr.conflict`, so a conflict first reported then counts as new once the task is reopened (`detected`).
  The conflict stays visible where the last report of the open task left it (`watch` of the link) and in `pr
  list`/`pr show`, which read a stored state the hub no longer calls current (older than `CURRENT_S`, `watches`) fresh
  through a device; a person who writes into the task reopens it as always, and its next session is told.
- **Once per conflict**: a notice is kept only for a `conflict_key` that was not told for the link (`told_key`); a
  report of a told session ends the link's waiting notice; a report that settles the state otherwise (`clean`, or the
  pull request `merged` or `closed`) drops it, while `checking` (pending data, or a link the device could not read
  this round) changes nothing but `polled_at` - the stored state keeps the time it was read, so the hub stops calling
  it current once it is older than `CURRENT_S` (`watches`) and `pr list` reads it fresh. A kept notice is handed out
  only while the link is in a conflict (also a
  newer one: the device then takes only the person sealed into it), of an open task whose link has no final outcome.
  The device dedupes its own notices the same way (`agent_runner.github.watch`).
- **Ended pull requests**: the device reports `merged` or `closed` for every link it watches, also for links nobody's
  `pr-outcomes` covers (a person's link). A merged pull request is no longer assigned (unless its auto-merge outcome
  is pending, below); a closed one stays (it may be reopened) and moves to the end of the assignment with every
  report like every other.
- **Auto-merge** (ADR-695 section 10): the assignment item of a link that is a candidate carries `auto_merge` (the
  merge account, the protected paths, the release branches, the extra checks and the attempt the hub ordered); the
  device reports the facts of the head and the outcome of an attempt with the item (`Item.auto_merge`), and the hub
  decides on them in the same transaction (`agent_hub.automerge.store.decide`, after the item's merge state was kept),
  answering the item's `auto_merge` with the link's state and the merge it orders now. The report takes the audit lock
  before any row of an item with `auto_merge` (`_lock`). A link whose outcome is pending (`automerge.OUTCOME_PENDING`:
  `merging`) stays assigned and its report is found whatever changed since the order - its pull request has an
  outcome, is reported merged, its task is closed, a person's setting restarted it, nothing wants it any more, the
  workgroup switch is off or the merge account is no longer valid: the device merges right after the report that
  ordered it, and these may come before its next report. Such an item carries `auto_merge` with `attempt` null unless
  the link may still carry it out (`automerge.assignment`: a candidate no person's setting restarted since), else
  `pending_attempt` with the attempt's ID only: the device reports the outcome it stored, or `outdated` for an attempt
  it never began; the hub takes it then (`merged`, audit and metric; `outdated` ends the pending state; after a
  person's setting a refusal or `outdated` starts the link afresh) and orders nothing new for a link that is no
  candidate. A link the device cannot open is reported `checking`, with `auto_merge` carrying only that outcome. Which
  of its attempt rows the device may stop reporting - the hub took the outcome, or no link awaits it any more - the hub
  answers on `POST /v1/device/auto-merge-attempts` (`automerge.settled`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge import store as automerge
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.access import DeviceView
from agent_hub.scheduler import load
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.derive import ENDING, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task

Connection = psycopg.Connection[Any]
AUDIT = "pr.conflict"
WAKE_REASON = prompts.BRANCH_REASON
"""The reason of the first transition of a main session the hub starts for a conflict notice (module docstring); one
of `prompts.RETRY_REASONS`, so the session takes over the prompts its predecessor did not deliver."""
ASSIGNED_MAX = 500
"""The links one read assigns at most, the least recently reported first (`polled_at`, never reported before all): a
device with more watches the rest in its next reads, as its reports - also `checking` ones - move the reported ones to
the end."""
NOTICES_MAX = 50
"""The waiting notices one read hands out at most (of links read with their last report first, then the oldest)."""
ITEMS_MAX = 100
"""The items of one report."""
STATES = ("clean", "conflict", "checking", "merged", "closed")
ENDED_STATES = ("merged", "closed")
"""A pull request that ended (a closed one the watch reported may be reopened and stays assigned; a merged one is never
assigned again, nor is a link with an outcome of `POST /v1/device/pr-outcomes`, `merged` or `closed`, until that
route reports it open again - except while its auto-merge outcome is pending, module docstring)."""
NEWEST_MAIN = (
    "SELECT s.id, s.state, s.device_id FROM hub.session s WHERE s.task_id = {task} AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
_ASSIGNED = (
    "SELECT l.wg_id, l.epoch, l.tag, l.sealed, l.task_id, l.session_id, l.linked_by, n.id, n.state,"
    " w.state, w.told_key, w.checked_at FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
    f" JOIN LATERAL ({NEWEST_MAIN.format(task='l.task_id')}) n ON true"
    " LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
    " WHERE l.wg_id = ANY(%s) AND l.sealed IS NOT NULL"
    " AND ((t.state <> 'closed' AND l.outcome IS NULL AND w.state IS DISTINCT FROM 'merged')"
    f" OR {automerge.OUTCOME_PENDING.format(link='l')})"
    " AND n.device_id = %s ORDER BY w.polled_at ASC NULLS FIRST, l.created_at DESC, l.epoch DESC,"
    ' l.tag COLLATE "C" DESC LIMIT %s'
)
_NOTICES = (
    "SELECT p.wg_id, p.epoch, p.tag, p.task_id, p.conflict_key, p.sealed, n.id FROM hub.pr_link_notice p"
    " JOIN hub.pr_link l ON l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag"
    " JOIN hub.task t ON t.id = p.task_id"
    " JOIN hub.pr_link_watch w ON w.wg_id = p.wg_id AND w.epoch = p.epoch AND w.tag = p.tag"
    f" JOIN LATERAL ({NEWEST_MAIN.format(task='p.task_id')}) n ON true"
    " WHERE p.wg_id = ANY(%s) AND n.device_id = %s AND n.state <> ALL(%s) AND t.state <> 'closed'"
    " AND l.outcome IS NULL AND w.state = 'conflict'"
    ' ORDER BY w.polled_at > w.checked_at, p.created_at, p.epoch, p.tag COLLATE "C" LIMIT %s'
)
"""The kept notices of open tasks whose link is still in a conflict (never one of an ended pull request or of a
resolved conflict), those of links the device read with its last report first: a link it could not read then
(`checking`: `polled_at` is past `checked_at`) cannot take its notice now, so it never holds the page of `NOTICES_MAX`
against a notice that can be handed out.
A notice of a conflict that a newer one replaced since is still handed out: the device hands its
text only for the conflict it names and otherwise takes only the person sealed into it (a session the hub started has
no turn of its own, and `develop` moves while it starts)."""
_LINK = (
    "SELECT l.task_id, t.state, n.id, n.state, n.device_id, t.org_id,"
    f" {automerge.OUTCOME_PENDING.format(link='l')} FROM hub.pr_link l"
    " JOIN hub.task t ON t.id = l.task_id"
    f" LEFT JOIN LATERAL ({NEWEST_MAIN.format(task='l.task_id')}) n ON true"
    " WHERE l.wg_id = %s AND l.epoch = %s AND l.tag = %s"
)


@dataclass(frozen=True)
class Item:
    """One item of `POST /v1/device/pr-watch` (module docstring, "Report")."""

    wg_id: str
    epoch: int
    tag: str
    state: str
    conflict_key: str | None
    told_session_id: str | None
    notice: str | None
    auto_merge: automerge.Report | None = None
    """The facts and the attempt outcome of a candidate for auto-merge (ADR-695 section 10, module docstring)."""


def assigned(connection: Connection, view: DeviceView, device: UUID) -> dict[str, Any]:
    """`{items, notices}` of `GET /v1/device/pr-watch` (module docstring, "Assignment"); the item of a candidate for
    auto-merge carries `auto_merge` (`agent_hub.automerge.store.assignments`, ADR-695 section 10 point 2)."""
    wgs = [UUID(wg) for _org, wg in view.assigned()]
    rows = connection.execute(_ASSIGNED, (wgs, device, ASSIGNED_MAX)).fetchall()
    candidates = automerge.assignments(connection, ((str(row[0]), row[1], row[2]) for row in rows))
    items = [
        {
            "wg_id": str(row[0]),
            "epoch": row[1],
            "tag": row[2],
            "sealed": row[3],
            "task_id": str(row[4]),
            "origin": f"device:{row[5]}" if row[5] is not None else f"user:{row[6]}",
            "session_id": str(row[7]),
            "session_state": row[8],
            "state": row[9],
            "told_key": row[10],
            "checked_at": None if row[11] is None else format_time(row[11]),
        }
        for row in rows
    ]
    for item in items:
        candidate = candidates.get((item["wg_id"], item["epoch"], item["tag"]))
        if candidate is not None:
            item["auto_merge"] = candidate
    found = connection.execute(_NOTICES, (wgs, device, list(ENDING), NOTICES_MAX)).fetchall()
    notices = [
        {
            "wg_id": str(row[0]),
            "epoch": row[1],
            "tag": row[2],
            "task_id": str(row[3]),
            "conflict_key": row[4],
            "sealed": row[5],
            "session_id": str(row[6]),
        }
        for row in found
    ]
    return {"items": items, "notices": notices}


def _watch(connection: Connection, item: Item, now: datetime) -> str | None:
    """Store the state of the item; the conflict key the link's session was told of (None: none). `checking` is
    pending data (GitHub has not computed the state, the device's merge has not confirmed it, or the device could not
    read the link this round): it only renews `polled_at` (the assignment order) of a stored state and changes nothing
    else - a kept conflict, its start, its notice and the time it was read (`checked_at`) stay. A first report of a
    link creates its row, also a `checking` one (state `checking`, both times that report's: the link enters the
    assignment order; `pr list` reads a kept `checking` fresh). Only a state that settles it (`clean`, `merged`,
    `closed`) drops the waiting notice."""
    previous = connection.execute(
        "SELECT state, conflict_key, conflict_since, told_key FROM hub.pr_link_watch"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s FOR UPDATE",
        (item.wg_id, item.epoch, item.tag),
    ).fetchone()
    if item.state == "checking" and previous is not None:
        _polled(connection, item, now)
        return cast(str | None, previous[3])
    conflict = item.state == "conflict"
    since = None
    if conflict:
        since = previous[2] if previous is not None and previous[0] == "conflict" else now
    connection.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = EXCLUDED.state,"
        " conflict_key = EXCLUDED.conflict_key, checked_at = EXCLUDED.checked_at, polled_at = EXCLUDED.polled_at,"
        " conflict_since = EXCLUDED.conflict_since",
        (item.wg_id, item.epoch, item.tag, item.state, item.conflict_key if conflict else None, now, now, since),
    )
    if item.state in ("clean", *ENDED_STATES):
        _drop_notice(connection, item)
    return None if previous is None else cast(str | None, previous[3])


def _polled(connection: Connection, item: Item, now: datetime) -> None:
    """Renew only `polled_at` (the assignment order) of the link's stored state; nothing else of it changes, and a link
    without one stays without."""
    connection.execute(
        "UPDATE hub.pr_link_watch SET polled_at = %s WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (now, item.wg_id, item.epoch, item.tag),
    )


def _drop_notice(connection: Connection, item: Item) -> None:
    connection.execute(
        "DELETE FROM hub.pr_link_notice WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (item.wg_id, item.epoch, item.tag),
    )


def _told(connection: Connection, item: Item, session: str, now: datetime) -> None:
    """The session was told of the link's current conflict `item.conflict_key`: a waiting notice of the link is done,
    also one of an older conflict (the told session knows the current one)."""
    connection.execute(
        "UPDATE hub.pr_link_watch SET told_key = %s, told_at = %s, told_session_id = %s"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (item.conflict_key, now, session, item.wg_id, item.epoch, item.tag),
    )
    _drop_notice(connection, item)


def forget_task(connection: Connection, wg_id: UUID | str, epoch: int, tag: str) -> None:
    """A link moved to another task (a device's link replaced a person's, `store.link_pr`): the conflict a session of
    the old task was told of and the notice kept for it do not belong to the new task; the stored merge state stays."""
    connection.execute(
        "UPDATE hub.pr_link_watch SET told_key = NULL, told_at = NULL, told_session_id = NULL"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (wg_id, epoch, tag),
    )
    connection.execute(
        "DELETE FROM hub.pr_link_notice WHERE wg_id = %s AND epoch = %s AND tag = %s", (wg_id, epoch, tag)
    )


def _keep_notice(connection: Connection, item: Item, task_id: UUID, now: datetime) -> None:
    connection.execute(
        "INSERT INTO hub.pr_link_notice (wg_id, epoch, tag, task_id, conflict_key, sealed, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET"
        " task_id = EXCLUDED.task_id, conflict_key = EXCLUDED.conflict_key, sealed = EXCLUDED.sealed,"
        " created_at = EXCLUDED.created_at"
        " WHERE hub.pr_link_notice.conflict_key <> EXCLUDED.conflict_key"
        " OR hub.pr_link_notice.task_id <> EXCLUDED.task_id",
        (item.wg_id, item.epoch, item.tag, task_id, item.conflict_key, item.notice, now),
    )


def _task_free(connection: Connection, task_id: UUID, mode: str) -> bool:
    """Lock the task row (`FOR UPDATE` or `FOR KEY SHARE`, the lock a start or a kept notice needs) without waiting:
    False when another writer holds it. The report holds the audit lock by then, and the hub's writers that lock a task
    row first and audit afterwards (a session's transition, `POST /v1/device/pr-outcomes`) would otherwise wait for it
    while the report waits for their row (a deadlock); the device reports the conflict again with its next tick."""
    found = connection.execute(
        f"SELECT 1 FROM hub.task WHERE id = %s FOR {mode} SKIP LOCKED",  # mode: "UPDATE" or "KEY SHARE"
        (task_id,),
    ).fetchone()
    return found is not None


def _wake(
    connection: Connection, task_id: UUID, session: UUID, *, now: datetime, online_seconds: int, effects: Effects
) -> str:
    """`started` when a new main session of the task was started for the notice, `waits` otherwise (module docstring,
    "A conflict without a live session"); the task row is locked and the newest main session read again under it -
    only when no other writer holds it (`_task_free`), else the notice waits for the next report."""
    if not _task_free(connection, task_id, "UPDATE"):
        return "waits"
    task = cast(TaskRow, lock_task(connection, task_id))
    newest = connection.execute(NEWEST_MAIN.format(task="%s"), (task_id,)).fetchone()
    if task.state == "closed" or newest is None or newest[0] != session or newest[1] not in ENDING:
        return "waits"
    stopped, _interrupted = failover.held(connection, session)
    return (
        "waits"
        if stopped or newest[1] == STOPPING or not _may_restart(connection, task, session)
        else _start(connection, task, now=now, online_seconds=online_seconds, effects=effects)
    )


def _may_restart(connection: Connection, task: TaskRow, session: UUID) -> bool:
    """The limits of the platform's own restarts (HOT-51, `agent_hub.sessions.recovery`), decided as HOT-51 decides
    them: a session that failed is started again only for a failure HOT-51 answers with its own attempt
    (`recovery._applies`: a reason of `recovery.CAUSES`, `model_access_unavailable` only while the owner holds a model
    credential) and only while HOT-51 has not given up on the task (`recovery.attempt_number` within
    `recovery.MAX_ATTEMPTS`: an exhausted task stays `failed` for a person's "Retry") - never for a credit, budget,
    runtime, quota or refusal stop a person must change; a session the closing of its task ended (audit `task.close`
    after the session started) is never started again, also when the task was reopened since without a session (by a
    change of its status, ADR-108); and a session this watch started itself is never followed by another start (at
    most one start per stop of a person-caused session; the notice then waits for the next session a person or HOT-51
    starts)."""
    from agent_hub.sessions import recovery  # noqa: PLC0415 - recovery imports this area (contexts.store)

    row = connection.execute(
        "SELECT s.state, s.state_reason, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id"
        " AND t.seq = 1), EXISTS (SELECT 1 FROM hub.audit a WHERE a.task_id = s.task_id AND a.action = 'task.close'"
        " AND a.at >= s.created_at) FROM hub.session s WHERE s.id = %s",
        (session,),
    ).fetchone()
    if row is None or row[2] == WAKE_REASON or row[3]:
        # a session the watch started, or one the closing of the task ended (a reopened task waits for a person)
        return False
    if row[0] != "failed":
        return True
    applies = recovery._applies(connection, task, session, row[1])
    return applies and recovery.attempt_number(connection, task.id) <= recovery.MAX_ATTEMPTS


def _start(connection: Connection, task: TaskRow, *, now: datetime, online_seconds: int, effects: Effects) -> str:
    """A new main session of the task for the notice, created at least one tick after the task's newest main session
    (as `agent_hub.tasks.service._prompt_time`: the order of the sessions never depends on a clock read before the
    locks were taken)."""
    from agent_hub.tasks.service import TICK  # noqa: PLC0415 - the tasks area imports this one

    newest = connection.execute(
        "SELECT max(created_at) FROM hub.session WHERE task_id = %s AND depth = 0", (task.id,)
    ).fetchone()
    at = now if newest is None or newest[0] is None else max(now, cast(datetime, newest[0]) + TICK)
    decision = load.decide(
        connection,
        task.wg_id,
        at,
        online_seconds,
        pin=load.task_pin(connection, task.id),
        owner=task.owner_id,
        task=task.id,
        model=load.task_model(connection, task.id),
    )
    created = UUID(uuid7(int(at.timestamp() * 1000)))  # as `agent_hub.tasks.service.new_session_id`
    create_main_session(connection, task, created, decision, at, actor=HUB, effects=effects, reason=WAKE_REASON)
    return "started"


@dataclass(frozen=True)
class Watched:
    """The task of a link the device watches, its newest main session and that session's state; `task_open` False
    for a closed task's link watched only for its pending auto-merge outcome (module docstring, "Closed tasks")."""

    org_id: UUID
    task_id: UUID
    session_id: UUID
    session_state: str
    task_open: bool = True


def _watched(connection: Connection, view: DeviceView, device: UUID, item: Item) -> Watched | None:
    """The scope of a link the device watches (module docstring, "Report"), else None: outside its workgroups, unknown,
    of a closed task without a pending auto-merge outcome, of a task whose newest main session is on another device,
    or told to a session that is not that one."""
    if not view.reads_wg(item.wg_id):
        return None
    row = connection.execute(_LINK, (item.wg_id, item.epoch, item.tag)).fetchone()
    if row is None or (row[1] == "closed" and not row[6]) or row[2] is None or str(row[4]) != str(device):
        return None
    if item.told_session_id is not None and item.told_session_id != str(row[2]):
        return None
    scope = (cast(UUID, row[5]), cast(UUID, row[0]), cast(UUID, row[2]), cast(str, row[3]))
    return Watched(*scope, task_open=row[1] != "closed")


def _audit(connection: Connection, device: UUID, item: Item, scope: Watched, *, event: str, now: datetime) -> None:
    """`pr.conflict {epoch, event}` on the task (actor the device, target the link): a new conflict was `detected`, a
    session was `told` of it, or a session was `started` for it."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="device",
            actor_id=device,
            action=AUDIT,
            result="ok",
            org_id=scope.org_id,
            wg_id=UUID(item.wg_id),
            task_id=scope.task_id,
            session_id=scope.session_id,
            device_id=device,
            target_kind="pr_link",
            target_id=item.tag,
            detail={"epoch": item.epoch, "event": event},
        ),
    )


def _conflict(
    connection: Connection,
    item: Item,
    scope: Watched,
    *,
    told_key: str | None,
    now: datetime,
    wake: Any,
) -> str | None:
    """The `wake` of a conflict item (module docstring), None for one without `told_session_id` and `notice`."""
    if item.told_session_id is not None:
        if told_key == item.conflict_key:
            return "told"  # told before: nothing changes
        _told(connection, item, item.told_session_id, now)
        return "told"
    if item.notice is None:
        return None
    if told_key == item.conflict_key:
        _drop_notice(connection, item)
        return "told"
    if not _task_free(connection, scope.task_id, "KEY SHARE"):
        return "waits"  # a writer holds the task row (a session's transition): the device reports it again next tick
    _keep_notice(connection, item, scope.task_id, now)
    return "live" if scope.session_state not in ENDING else cast(str, wake(scope.task_id, scope.session_id))


def _one(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    item: Item,
    *,
    now: datetime,
    online: int,
    effects: Effects,
    locked: frozenset[UUID],
) -> tuple[dict[str, Any], list[str], list[str]]:
    """The answer of one item, the `pr.conflict` events it audited and the auto-merge events it audited (counted after
    the commit); a session is started only for a task whose prompt lock the report took first (`locked`) - a session
    that ended after the report took its locks waits for the next report. An item with `auto_merge` is decided by
    `agent_hub.automerge.store.decide` (ADR-695 section 10 points 4 and 6) after its merge state was kept; the item of
    a closed task (found only while its auto-merge outcome is pending) is only decided and renews `polled_at`: no merge
    state, no notice, no session, no audit (module docstring, "Closed tasks")."""
    answer: dict[str, Any] = {"wg_id": item.wg_id, "epoch": item.epoch, "tag": item.tag, "found": False}
    scope = _watched(connection, view, device, item)
    if scope is None:
        return answer, [], []
    answer["found"] = True
    previous: tuple[Any, ...] | None = None
    told_key: str | None = None
    if scope.task_open:  # a closed task stores nothing of the watch: a reopened task detects the conflict anew
        previous = connection.execute(
            "SELECT conflict_key, state, checked_at FROM hub.pr_link_watch"
            " WHERE wg_id = %s AND epoch = %s AND tag = %s",
            (item.wg_id, item.epoch, item.tag),
        ).fetchone()
        told_key = _watch(connection, item, now)
        # the live frame of a kept state the report changed (PR-LIST-OPEN); a closed task's stored state stays as it was
        if _shown_anew(previous, item, now):
            _frame(connection, effects, scope.org_id, item, now)
    else:  # only the assignment order: the link moves to the end like every reported one, its stored state stays
        _polled(connection, item, now)
    merged: list[str] = []
    if item.auto_merge is not None:
        key = (item.wg_id, item.epoch, item.tag)
        reporter = automerge.Scope(device, scope.session_id)
        answer["auto_merge"], merged = automerge.decide(connection, key, item.auto_merge, reporter, now=now)
    events: list[str] = []
    if item.state != "conflict" or not scope.task_open:  # a closed task: no notice, no session, no audit
        return answer, events, merged
    if previous is None or previous[0] != item.conflict_key:
        events.append("detected")

    def wake(task_id: UUID, session: UUID) -> str:
        if task_id not in locked:
            return "waits"
        return _wake(connection, task_id, session, now=now, online_seconds=online, effects=effects)

    found = _conflict(connection, item, scope, told_key=told_key, now=now, wake=wake)
    if found is not None:
        answer["wake"] = found
    if found == "started" or (found == "told" and item.told_session_id is not None and told_key != item.conflict_key):
        events.append(found)
    for event in events:
        _audit(connection, device, item, scope, event=event, now=now)
    return answer, events, merged


FRAME = "pr_watch"
"""The live frame of a link whose kept state a report changed (module docstring, "Live"; contracts/changes/
PR-LIST-OPEN.md): `{wg_id, epoch, tag, watch}`, only to the readers of the link's workgroup."""


def _shown_anew(previous: tuple[Any, ...] | None, item: Item, now: datetime) -> bool:
    """Whether the report changes what a reader is shown of the link (`watch`): a first report, another state, another
    conflict, or a state the hub no longer called current read again; a `checking` of a stored state changes nothing
    of it (only the assignment order), and a report that only confirms a current state sends nothing."""
    if previous is None:
        return True
    if item.state == "checking":
        return False
    key = item.conflict_key if item.state == "conflict" else None
    stale = cast(datetime, previous[2]) < now - timedelta(seconds=CURRENT_S)
    return bool(previous[1] != item.state or previous[0] != key or stale)


def _frame(connection: Connection, effects: Effects, org_id: UUID, item: Item, now: datetime) -> None:
    """The `pr_watch` frame of the link with its `watch` as the list serves it, sent after the commit (`effects`)."""
    key = (item.epoch, item.tag)
    shown = watches(connection, UUID(item.wg_id), [key], now=now).get(key)
    data = {"wg_id": item.wg_id, "epoch": item.epoch, "tag": item.tag, "watch": shown}
    effects.org_frame(org_id, FRAME, data, wg_id=item.wg_id)


def _lock(connection: Connection, view: DeviceView, device: UUID, items: list[Item]) -> frozenset[UUID]:
    """The locks of the report, taken before any other lock of the transaction: the prompt locks, then a key share of
    the reported links' rows, then the audit lock - before any watch, notice or task row (`agent_hub.tasks.service.
    _prompt_time` takes the prompt lock, then the audit lock, then rows):

    - the prompt lock of every task the report may start a main session for (an item with a notice of a task whose
      newest main session ended), in the order of the task IDs, so a person's follow-up of that task waits for the start
      and is received after the new session (never before it); these tasks are returned - no other task gets a start;
    - a key share of every reported link's row (`hub.pr_link`, in the order of the links), in every report: the lock
      the report's inserts take for their foreign key, taken before any watch row - `contexts.store.link_pr` and
      `pr unlink` lock the link's row, then audit, then touch its watch row, so the report never holds a watch row
      while it waits for a link's row;
    - when an item is a conflict (`pr.conflict`) or carries `auto_merge` (`pr.auto_merge`, ADR-695) - only these
      audit -, then the audit lock, so the report never holds a link's watch row or its auto-merge state while it waits
      for the audit lock (`agent_hub.automerge.store.set_link` takes the link's key share and then the audit lock
      before its rows as well).

    Task rows come after the audit lock and are never waited for (`_task_free`): a session's transition and
    `POST /v1/device/pr-outcomes` lock the task row first and audit afterwards."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415 - the tasks area imports this one

    tasks = frozenset(
        scope.task_id
        for item in items
        if item.notice is not None
        and (scope := _watched(connection, view, device, item)) is not None
        and scope.session_state in ENDING
    )
    for task_id in sorted(tasks, key=str):
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    for wg_id, epoch, tag in sorted({(item.wg_id, item.epoch, item.tag) for item in items}):
        connection.execute(
            "SELECT 1 FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s FOR KEY SHARE",
            (wg_id, epoch, tag),
        )
    if any(item.state == "conflict" or item.auto_merge is not None for item in items):
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    return tasks


def report(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    items: list[Item],
    *,
    now: datetime,
    online_seconds: int,
    effects: Effects,
    counted: list[str] | None = None,
) -> dict[str, Any]:
    """`POST /v1/device/pr-watch` in one transaction (module docstring, "Report"); `{items}` in the order asked. A new
    conflict, a session told and a session started are audited `pr.conflict`, an order or outcome of auto-merge
    `pr.auto_merge` (its events are appended to `counted`, which the caller counts after the commit); a report that
    only confirms or refreshes a state is the device's metadata and audits nothing (`unchanged`)."""
    locked = _lock(connection, view, device, items)
    answers: list[dict[str, Any]] = []
    audited = False
    for item in items:
        answer, events, merged = _one(
            connection, view, device, item, now=now, online=online_seconds, effects=effects, locked=locked
        )
        answers.append(answer)
        audited = audited or bool(events) or bool(merged)
        if counted is not None:
            counted.extend(merged)
    if not audited:
        unchanged()
    return {"items": answers}


CURRENT_S = 900
"""A stored state other than `merged` (always current) and `checking` (never) counts as current while the report that
read it is at most this old (the watch reads every two minutes); a state that is not current: see `watches`."""


def watches(
    connection: Connection, wg_id: UUID, links: list[tuple[int, str]], *, now: datetime
) -> dict[tuple[int, str], Any]:
    """The `watch` of each link `(epoch, tag)` of the workgroup that has a report (`GET /v1/workgroups/{wg}/pr-links`,
    the single link read and the involvement answer's `link`): `{state, checked_at, conflict_since, told_at,
    current}`; `told_at` is the time the task's session was told of the current conflict (null when it was not, or
    when the state is not `conflict`). A link whose pull request has an outcome (`pr_link.outcome`, `POST
    /v1/device/pr-outcomes`) shows it as its state: such a link is no longer assigned, so its last report would stay
    behind (a `clean` of a merged pull request). `current` is the hub's decision, on its own clock, whether the state
    may be shown as it is (KONZEPT E-58: a client computes no state rule): `merged` always (it never changes), `clean`,
    `conflict` and `closed` while the report that read them is at most `CURRENT_S` old, `checking` never (it is no
    state yet); a client reads a state that is not current fresh through a device - except that of a link with an
    outcome, which the link row carries itself and no client reads by itself (agent-platform never, the web only on
    a person's "Check again"; contracts/changes/PR-LINKS.md)."""
    if not links:
        return {}
    rows = connection.execute(
        "SELECT w.epoch, w.tag, COALESCE(l.outcome, w.state), w.checked_at,"
        " CASE WHEN l.outcome IS NULL THEN w.conflict_since END, CASE WHEN l.outcome IS NULL AND w.state = 'conflict'"
        " AND w.told_key = w.conflict_key THEN w.told_at END FROM hub.pr_link_watch w JOIN hub.pr_link l"
        " ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag WHERE w.wg_id = %s"
        " AND (w.epoch, w.tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))",
        (wg_id, [epoch for epoch, _tag in links], [tag for _epoch, tag in links]),
    ).fetchall()
    oldest = now - timedelta(seconds=CURRENT_S)
    return {
        (row[0], row[1]): {
            "state": row[2],
            "checked_at": format_time(row[3]),
            "conflict_since": None if row[4] is None else format_time(row[4]),
            "told_at": None if row[5] is None else format_time(row[5]),
            "current": row[2] == "merged" or (row[2] != "checking" and row[3] >= oldest),
        }
        for row in rows
    }
