"""Rows of the context area (`store/migrations/0017_context.sql`; ADR-072 sections 4 and 7).

- `context_session`: one row per main session of this device that was ever due for a checkpoint (`mark_due`, `due`,
  `current`, `taken`, `postpone`, `postponed`, `drop_due`, `pending`, `mark_vm_due`, `due_on_vm`, `turn_ended`,
  `working_since`: the periodic interval counts from the start of a turn, `checkpoint_holds`: whether the newest
  checkpoint is complete, `saved_since`: whether it is complete and newer than a time,
  `checkpoint_state` of migration `0034_golden_switch`, ADR-093), plus the restore it started with (`set_restored`,
  `take_restore_audit`, `mark_restore_started`, `unstarted_restore`, `mark_restore_failed`, `restore_failures`,
  `restore_refused`), and whether a checkpoint's session crossed provider families (`crossed`, ADR-791).
- `context_object`: the encrypted checkpoints of the local cache (`insert_object`, `get_object`, `objects_of_task`,
  `uploads`, `uploaded`, `finish_object`, `retry_upload`, `delete_object`, `cache_rows`), and the
  logs of test runs and work VM jobs an older runner sealed (`kind` `log`, KOR-43; since the ADR-080 addendum of
  2026-12-12 none is sealed or sent, `Checkpointer.upload` refuses them; `objects_of_task` lists only checkpoints).
- `context_pr_link`: registrations of pull requests at the hub (`pr_link_work`, `pr_link_state`).
- `context_pr_involvement` (ADR-650): registrations of every operation that touched a pull request
  (`involvement_work`, `pull_of_branch`, `read_before`, `involvement_state`).

A session of the main orchestrator (a row in `runner.orchestrator`, 05-runner.md section 17.6) never becomes due:
`mark_due`, `mark_periodic` and `mark_vm_due` leave it out, and `due` and `due_on_vm` never name it (also a checkpoint
that was due before the session became the orchestrator).

HOT-24 (ADR-093 addendum): a session *worked* when a prompt was accepted for it on this device (`runner.prompt_delivery`
`accepted`, `_TURNS`). A request that ended for good is `drop_due` with an outcome: `dropped` (as before), `nothing`
(no complete turn to save) or `impossible` (never savable on its VM, with `impossible_reason`, the turns at that
moment, `impossible_turns`, and the VM, `impossible_vm_id`: on another VM the mark no longer counts). `mark_due`,
`mark_periodic` and `mark_vm_due` leave out an `impossible` session until it worked again or moved (`_SETTLED`);
`checkpoint_holds` lets a session that never worked or has `nothing` to save hold nothing and names an `impossible`
one on its VM `checkpoint_impossible`; `fallback_times` gives the checkpoint such a session would continue from.

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent_runner.ci.bounds import LINK_WAIT_S


@dataclass(frozen=True)
class DueSession:
    session_id: str
    task_id: str
    org_id: str
    wg_id: str
    due_at: datetime
    archive_sha256: str | None
    attempts: int
    archive_state: str | None = None
    """The workspace state of the checkpoint `archive_sha256` names (None: not known, a checkpoint of a runner
    before)."""
    due_seq: int = 0
    """The number of the newest request when this one was read (`context_session.due_seq`): its take or drop clears
    the request only while no later one was marked (`taken`, `drop_due`)."""


@dataclass(frozen=True)
class StoredObject:
    object_id: str
    task_id: str
    session_id: str
    org_id: str
    wg_id: str
    source: str
    state: str
    manifest: dict[str, Any]
    sig: str
    bytes: int
    uploaded: int
    attempts: int
    created_at: datetime
    kind: str = "context"
    """`context` (a checkpoint) or `log` (ADR-080 section 3)."""
    session_created_at: datetime | None = None
    """When this device created the object's session (`objects_of_task` only; None for a session of another
    device)."""


OBJECT_COLUMNS = (
    "object_id::text AS object_id, task_id::text AS task_id, session_id::text AS session_id, org_id::text AS org_id,"
    " wg_id::text AS wg_id, source, state, manifest, sig, bytes, uploaded, attempts, created_at, kind"
)


_NOT_ORCHESTRATOR = "NOT EXISTS (SELECT 1 FROM runner.orchestrator o WHERE o.session_id = {column})"
"""The session `{column}` is not the main orchestrator (05-runner.md section 17.6)."""
_TURNS = "(SELECT count(*) FROM runner.prompt_delivery d WHERE d.session_id = {column} AND d.state = 'accepted')"
"""The prompts accepted for the session `{column}` on this device (HOT-24: a session with none never worked)."""
_ON_VM = "(SELECT s.vm_id FROM runner.session s WHERE s.id = {column})"
"""The VM the session `{column}` is on."""
_SETTLED = (
    "({row}.checkpoint_state IS DISTINCT FROM 'impossible' OR {row}.impossible_turns IS NULL"
    " OR {row}.impossible_turns < " + _TURNS.format(column="{row}.session_id") + ""
    " OR {row}.impossible_vm_id IS DISTINCT FROM " + _ON_VM.format(column="{row}.session_id") + ")"
)
"""The `context_session` row `{row}` is not a session that can never be checkpointed on its VM and has not worked
since."""
_NEXT_REQUEST = "due_seq = {row}.due_seq + 1"
"""Every mark of the `context_session` row `{row}` is a new request with the next number: a take or drop that read an
earlier one clears only that one (`taken`, `drop_due`), also when the mark kept the earlier due time."""
_THIS_REQUEST = "due_at = CASE WHEN due_seq = %s THEN NULL ELSE due_at END"
"""Clears the request whose number the take or drop read; a request marked since stays due."""


async def mark_due(
    conn: AsyncConnection[Any],
    *,
    session_id: str,
    task_id: str,
    org_id: str,
    wg_id: str,
    at: datetime,
    forget: bool = False,
) -> None:
    """A checkpoint of the session is due (an earlier due time is kept, so a coalesced request is not delayed, and the
    request gets the next number, `due_seq`, so a take that read an earlier one leaves it due); with `forget` the hash
    of the last archive is dropped, so an unchanged archive is taken as a new object again. A session that can never be
    checkpointed stays as it is until it worked again (`_SETTLED`)."""
    await conn.execute(
        "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, due_at)"
        " SELECT %s::uuid, %s::uuid, %s::uuid, %s::uuid, %s::timestamptz"
        f" WHERE {_NOT_ORCHESTRATOR.format(column='%s::uuid')}"
        " ON CONFLICT (session_id) DO UPDATE SET due_at = LEAST(runner.context_session.due_at, EXCLUDED.due_at),"
        f" {_NEXT_REQUEST.format(row='runner.context_session')}, attempts = 0, next_at = NULL,"
        " archive_sha256 = CASE WHEN %s THEN NULL ELSE runner.context_session.archive_sha256 END"
        f" WHERE {_SETTLED.format(row='runner.context_session')}",
        (session_id, task_id, org_id, wg_id, at, session_id, forget),
    )


async def mark_periodic(conn: AsyncConnection[Any], *, interval_s: float, at: datetime) -> int:
    """Main sessions of this device that are `working` and had no checkpoint for `interval_s` of work become due (a
    session seen working for the first time counts from now, a turn after a taken checkpoint from its start:
    `working_since`); returns the number of sessions that became due."""
    cur = await conn.execute(
        "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, last_at)"
        " SELECT s.id, s.task_id, s.org_id, s.wg_id, %s FROM runner.session s"
        " WHERE s.depth = 0 AND s.state = 'working' AND NOT EXISTS (SELECT 1 FROM runner.context_session c"
        f" WHERE c.session_id = s.id) AND {_NOT_ORCHESTRATOR.format(column='s.id')}"
        " ON CONFLICT (session_id) DO NOTHING",
        (at,),
    )
    cur = await conn.execute(
        f"UPDATE runner.context_session c SET due_at = %s, {_NEXT_REQUEST.format(row='c')} FROM runner.session s"
        " WHERE s.id = c.session_id"
        " AND s.depth = 0 AND s.state = 'working' AND c.due_at IS NULL"
        f" AND (c.last_at IS NULL OR c.last_at <= %s) AND {_NOT_ORCHESTRATOR.format(column='s.id')}"
        f" AND {_SETTLED.format(row='c')}",
        (at, at - timedelta(seconds=interval_s)),
    )
    return cur.rowcount


async def turn_ended(conn: AsyncConnection[Any], session_id: str) -> None:
    """The session's turn ended (`idle`, `suspended`, `stopped`, `failed`; `contexts.session_state`): its next accepted
    prompt opens a turn (`working_since`). A column of its own (`context_session.turn_ended`), so the mark depends on no
    other observer or state of the session."""
    await conn.execute("UPDATE runner.context_session SET turn_ended = true WHERE session_id = %s", (session_id,))


async def working_since(conn: AsyncConnection[Any], session_id: str, at: datetime) -> bool:
    """The session accepted a prompt at `at` (the guest's `prompt_accepted`, `contexts.session_state`; never a guest
    `working`, which may come in the middle of a turn). When that prompt opens a turn - the turn before ended
    (`turn_ended`) - the periodic interval (`mark_periodic`) counts from the turn's start, not from the last
    checkpoint, so the time the session sat idle after that checkpoint is no working time. Without this a session idle
    for longer than the interval became periodic due in the first export round of its next turn - a checkpoint seconds
    after the prompt, holding nothing but the prompt, and a second one at the turn's end (measured 2026-12-13/14: 16 of
    33 gaps of one session 15-64 s, each a full copy). A prompt accepted inside an open turn (text typed into the pane
    while the session works, `agent_guest.prompts`) moves nothing: it would push the periodic checkpoint of a long turn
    back each time, and prompts less than the interval apart would starve it. Only when the newest request was taken (a
    checkpoint or an identical archive: `checkpoint_state` not one of `DROP_OUTCOMES`) and none is due: a session whose
    last turn was never saved keeps its old `last_at`, so its periodic checkpoint still comes at once. Every accepted
    prompt ends the mark of an ended turn. Returns whether the clock moved."""
    cur = await conn.execute(
        "UPDATE runner.context_session SET last_at = GREATEST(last_at, %s) WHERE session_id = %s AND turn_ended"
        " AND due_at IS NULL AND last_at IS NOT NULL AND checkpoint_state IS NOT NULL"
        " AND checkpoint_state <> ALL(%s)",
        (at, session_id, sorted(DROP_OUTCOMES)),
    )
    moved = cur.rowcount > 0
    await conn.execute("UPDATE runner.context_session SET turn_ended = false WHERE session_id = %s", (session_id,))
    return moved


DUE_COLUMNS = (
    "c.session_id::text AS session_id, c.task_id::text AS task_id, c.org_id::text AS org_id, c.wg_id::text AS wg_id,"
    " c.due_at, c.archive_sha256, c.attempts, c.archive_state, c.due_seq"
)
_WAITING_VM = (
    "EXISTS (SELECT 1 FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id WHERE s.id = c.session_id"
    " AND v.state NOT IN ('running', 'deleted'))"
)
"""The session's VM exists but does not run: its checkpoint stays due until the VM runs again or is deleted."""


async def due(conn: AsyncConnection[Any], at: datetime, limit: int = 16) -> list[DueSession]:
    """Due checkpoints whose backoff passed, except those waiting for their VM (`_WAITING_VM`)."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {DUE_COLUMNS} FROM runner.context_session c WHERE c.due_at IS NOT NULL AND c.due_at <= %s"
        f" AND (c.next_at IS NULL OR c.next_at <= %s) AND NOT {_WAITING_VM}"
        f" AND {_NOT_ORCHESTRATOR.format(column='c.session_id')} ORDER BY c.due_at, c.session_id LIMIT %s",
        (at, at, limit),
    )
    return [DueSession(**row) for row in await cursor.fetchall()]


async def current(conn: AsyncConnection[Any], session_id: str) -> DueSession | None:
    """The session's request as it is now, None when none is due (taken or dropped since it was listed, or the session
    became the orchestrator). `Checkpointer.take` reads it under the session's lock right before the export: a request
    marked while the take waited for the lock or the export gate is coalesced into this take (the export holds it), and
    only one marked after this read stays due (`taken`, `drop_due`)."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {DUE_COLUMNS} FROM runner.context_session c WHERE c.session_id = %s AND c.due_at IS NOT NULL"
        f" AND {_NOT_ORCHESTRATOR.format(column='c.session_id')}",
        (session_id,),
    )
    row = await cursor.fetchone()
    return None if row is None else DueSession(**row)


async def mark_vm_due(conn: AsyncConnection[Any], vm_id: str, at: datetime) -> int:
    """Every main session on the VM that has not ended becomes due (before the VM stops or goes away, a new request:
    `_NEXT_REQUEST`), except one that can never be checkpointed and has not worked since (`_SETTLED`)."""
    cur = await conn.execute(
        "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, due_at)"
        " SELECT id, task_id, org_id, wg_id, %s FROM runner.session WHERE vm_id = %s AND depth = 0"
        " AND state NOT IN ('stopped', 'failed')"
        f" AND {_NOT_ORCHESTRATOR.format(column='runner.session.id')} ON CONFLICT (session_id) DO UPDATE"
        " SET due_at = LEAST(COALESCE(runner.context_session.due_at, EXCLUDED.due_at), EXCLUDED.due_at),"
        f" {_NEXT_REQUEST.format(row='runner.context_session')}"
        f" WHERE {_SETTLED.format(row='runner.context_session')}",
        (at, vm_id),
    )
    return cur.rowcount


async def due_on_vm(conn: AsyncConnection[Any], vm_id: str, *, worked: bool = False) -> list[DueSession]:
    """Due checkpoints of the sessions on the VM, regardless of their backoff; with `worked` only those of sessions
    that worked (a session that never did has nothing to save, HOT-24)."""
    cursor = conn.cursor(row_factory=dict_row)
    turns = f" AND {_TURNS.format(column='c.session_id')} > 0" if worked else ""
    await cursor.execute(
        f"SELECT {DUE_COLUMNS} FROM runner.context_session c JOIN runner.session s ON s.id = c.session_id"
        f" WHERE s.vm_id = %s AND c.due_at IS NOT NULL AND {_NOT_ORCHESTRATOR.format(column='c.session_id')}{turns}"
        " ORDER BY c.due_at, c.session_id",
        (vm_id,),
    )
    return [DueSession(**row) for row in await cursor.fetchall()]


async def pending(conn: AsyncConnection[Any], session_id: str) -> bool:
    """Whether a checkpoint of the session is due (not taken, dropped or given up yet)."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.context_session WHERE session_id = %s AND due_at IS NOT NULL", (session_id,)
    )
    return await cur.fetchone() is not None


async def taken(
    conn: AsyncConnection[Any],
    session_id: str,
    *,
    due_seq: int,
    sha256: str,
    workspace: str,
    at: datetime,
    references: list[dict[str, Any]] | None = None,
) -> None:
    """The checkpoint of the request numbered `due_seq` (`DueSession.due_seq`, read before its export) is taken (or
    identical) with the workspace state `workspace` - kept as `archive_state` next to `archive_sha256`, so an identical
    export takes it again (`DueSession.archive_state`) and a `dropped` of a request in between never stays - and the
    `references` of its `git.json` (None: they stay). A request marked after it was read (the end of a turn during a
    periodic export) has a later number and stays due, also when its mark kept the earlier due time
    (`_THIS_REQUEST`); when that request forgot the archive hash (`mark_due` with `forget`: the hub expired the upload
    of an object) the hash stays forgotten, so its export is taken as a new object even when it is identical."""
    await conn.execute(
        "UPDATE runner.context_session SET"
        " archive_sha256 = CASE WHEN due_seq <> %s AND archive_sha256 IS NULL THEN NULL ELSE %s END,"
        " checkpoint_state = %s, archive_state = %s,"
        " checkpoint_refs = COALESCE(%s, checkpoint_refs), last_at = %s, attempts = 0,"
        " next_at = NULL, impossible_reason = NULL, impossible_turns = NULL, impossible_vm_id = NULL,"
        f" {_THIS_REQUEST} WHERE session_id = %s",
        (
            due_seq,
            sha256,
            workspace,
            workspace,
            None if references is None else Jsonb(references),
            at,
            due_seq,
            session_id,
        ),
    )


async def checkpoint_references(conn: AsyncConnection[Any], session_id: str) -> list[dict[str, Any]]:
    """The references (`git.json` v2 `repos`) of the session's newest checkpoint of this release, [] when none."""
    cur = await conn.execute("SELECT checkpoint_refs FROM runner.context_session WHERE session_id = %s", (session_id,))
    row = await cur.fetchone()
    found = None if row is None else row[0]
    return list(found) if isinstance(found, list) else []


DROP_OUTCOMES = frozenset({"dropped", "nothing", "impossible"})


async def drop_due(
    conn: AsyncConnection[Any],
    session_id: str,
    *,
    due_seq: int,
    at: datetime,
    outcome: str = "dropped",
    reason: str | None = None,
) -> None:
    """No checkpoint was taken for the request numbered `due_seq`: `dropped` (the session or its VM is gone), `nothing`
    (no complete turn to save) or `impossible` (never savable on this VM: `reason`, and the accepted prompts so far,
    HOT-24); a request marked since stays due (`_THIS_REQUEST`)."""
    assert outcome in DROP_OUTCOMES
    impossible = outcome == "impossible"
    await conn.execute(
        "UPDATE runner.context_session SET last_at = %s, attempts = 0, next_at = NULL, checkpoint_state = %s,"
        " impossible_reason = %s,"
        f" impossible_turns = CASE WHEN %s THEN {_TURNS.format(column='%s::uuid')} END,"
        f" impossible_vm_id = CASE WHEN %s THEN {_ON_VM.format(column='%s::uuid')} END,"
        f" {_THIS_REQUEST} WHERE session_id = %s",
        (
            at,
            outcome,
            reason if impossible else None,
            impossible,
            session_id,
            impossible,
            session_id,
            due_seq,
            session_id,
        ),
    )


COMPLETE_STATES = frozenset({"full", "empty", "git"})
"""Checkpoint states whose workspace comes along completely (ADR-093 section 1): `git` - git holds all of it, the
checkpoint carries none (ADR-072 addendum 2026-12-12); `full` and `empty` of a checkpoint sealed before. `git_unsaved`
(work git does not hold) holds a switch to a new golden like a partial workspace did."""


async def checkpoint_holds(conn: AsyncConnection[Any], session_ids: list[str]) -> dict[str, str | None]:
    """Per session: None when its newest checkpoint is complete (not due, taken with a complete workspace, its newest
    object in the local cache and no restore from that object failed here before) or when it has nothing to save
    (it never worked, or its newest request found no complete turn: `nothing`, HOT-24), else the hold reason
    `checkpoint_due`, `checkpoint_missing`, `workspace_incomplete` (ADR-093 section 1) or `checkpoint_impossible`
    (never savable on this VM, HOT-24). A session never checkpointed here is `checkpoint_missing` when it worked."""
    if not session_ids:
        return {}
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        "SELECT ids.sid::text AS session_id, c.session_id IS NOT NULL AS known, c.due_at IS NOT NULL AS due,"
        f" c.archive_sha256, c.checkpoint_state, {_TURNS.format(column='ids.sid')} AS turns,"
        f" c.impossible_vm_id IS NOT DISTINCT FROM {_ON_VM.format(column='ids.sid')} AS here,"
        " EXISTS (SELECT 1 FROM (SELECT o.object_id FROM runner.context_object o WHERE o.session_id = c.session_id"
        " AND o.kind = 'context' ORDER BY o.created_at DESC, o.object_id DESC LIMIT 1) newest"
        " WHERE NOT EXISTS (SELECT 1 FROM runner.context_session f WHERE f.task_id = c.task_id"
        " AND f.restored_object_id = newest.object_id AND f.restore_failed)) AS cached"
        " FROM unnest(%s::uuid[]) ids(sid) LEFT JOIN runner.context_session c ON c.session_id = ids.sid",
        (session_ids,),
    )
    found: dict[str, str | None] = {}
    for row in await cursor.fetchall():
        found[row["session_id"]] = _hold(row)
    return {session_id: found[session_id] for session_id in session_ids}


async def saved_since(conn: AsyncConnection[Any], session_ids: list[str], at: datetime) -> bool:
    """Every session's newest request ended in a checkpoint with a complete workspace (`COMPLETE_STATES`) after `at`.
    Unlike `checkpoint_holds` a session with nothing to save is not enough: its workspace is in no checkpoint. The clock
    a new turn moves (`working_since`) misleads nobody: it moves only after the checkpoint of the turn before."""
    cur = await conn.execute(
        "SELECT count(*) FROM runner.context_session WHERE session_id = ANY(%s::uuid[]) AND due_at IS NULL"
        " AND checkpoint_state = ANY(%s) AND last_at > %s",
        (session_ids, sorted(COMPLETE_STATES), at),
    )
    row = await cur.fetchone()
    return row is not None and row[0] == len(set(session_ids))


def _hold(row: Mapping[str, Any]) -> str | None:
    """The hold reason of one row of `checkpoint_holds` (None: nothing holds)."""
    state = row["checkpoint_state"]
    if row["turns"] == 0 or (row["known"] and not row["due"] and state == "nothing"):
        return None  # it never worked, or its newest request found no complete turn: nothing to save
    if not row["known"]:
        return "checkpoint_missing"
    if row["due"]:
        return "checkpoint_due"
    if state == "impossible" and row["here"]:
        return "checkpoint_impossible"  # on another VM (it moved) its guest may well export it: missing there
    if row["archive_sha256"] is None or state is None or state == "dropped" or not row["cached"]:
        return "checkpoint_missing"
    return None if state in COMPLETE_STATES else "workspace_incomplete"


async def fallback_times(conn: AsyncConnection[Any], session_ids: list[str]) -> dict[str, datetime | None]:
    """Per session: when the checkpoint was taken that it would continue from after a move without its newest state -
    the newest cached checkpoint of the session, else of its task (`contexts.restore` orders them the same way);
    None when there is none (it starts fresh and reads the task's messages). HOT-24."""
    if not session_ids:
        return {}
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        "SELECT ids.sid::text AS session_id, COALESCE((SELECT max(o.created_at) FROM runner.context_object o"
        " WHERE o.session_id = ids.sid AND o.kind = 'context'), (SELECT max(o.created_at) FROM runner.context_object o"
        " JOIN runner.session s ON s.task_id = o.task_id WHERE s.id = ids.sid AND o.kind = 'context')) AS at"
        " FROM unnest(%s::uuid[]) ids(sid)",
        (session_ids,),
    )
    found = {row["session_id"]: row["at"] for row in await cursor.fetchall()}
    return {session_id: found[session_id] for session_id in session_ids}


async def postponed(conn: AsyncConnection[Any], session_id: str, at: datetime) -> bool:
    """The session's due checkpoint failed and waits for its next try after `at` (`postpone`). The row stays locked
    until the transaction ends: a failure being recorded meanwhile is seen, and none is recorded between this answer and
    a request the caller writes with it (`mark_due` ends the wait)."""
    cur = await conn.execute(
        "SELECT due_at IS NOT NULL AND next_at IS NOT NULL AND next_at > %s FROM runner.context_session"
        " WHERE session_id = %s FOR UPDATE",
        (at, session_id),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def postpone(conn: AsyncConnection[Any], session_id: str, *, next_at: datetime) -> None:
    await conn.execute(
        "UPDATE runner.context_session SET attempts = attempts + 1, next_at = %s WHERE session_id = %s",
        (next_at, session_id),
    )


async def set_restored(
    conn: AsyncConnection[Any],
    *,
    session_id: str,
    task_id: str,
    org_id: str,
    wg_id: str,
    object_id: str,
    audit: Mapping[str, object],
) -> None:
    """The session starts from checkpoint `object_id`; `audit` is sent once its agent starts (`take_restore_audit`)."""
    await conn.execute(
        "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, restored_object_id, restore_audit,"
        " last_at) VALUES (%s, %s, %s, %s, %s, %s, now()) ON CONFLICT (session_id) DO UPDATE"
        " SET restored_object_id = EXCLUDED.restored_object_id, restore_audit = EXCLUDED.restore_audit,"
        " restore_started = false, restore_failed = false, last_at = now()",
        (session_id, task_id, org_id, wg_id, object_id, Jsonb(dict(audit))),
    )


async def take_restore_audit(conn: AsyncConnection[Any], session_id: str) -> dict[str, Any] | None:
    """The pending audit detail of a restored session, cleared (None when there is none)."""
    cur = await conn.execute(
        "UPDATE runner.context_session c SET restore_audit = NULL FROM (SELECT session_id, restore_audit"
        " FROM runner.context_session WHERE session_id = %s AND restore_audit IS NOT NULL FOR UPDATE) old"
        " WHERE c.session_id = old.session_id RETURNING old.restore_audit",
        (session_id,),
    )
    row = await cur.fetchone()
    return None if row is None else dict(row[0])


async def mark_restore_started(conn: AsyncConnection[Any], session_id: str) -> None:
    """The restored agent ran: a later failure is no failed start from its checkpoint."""
    await conn.execute(
        "UPDATE runner.context_session SET restore_started = true WHERE session_id = %s"
        " AND restored_object_id IS NOT NULL AND NOT restore_started",
        (session_id,),
    )


async def unstarted_restore(conn: AsyncConnection[Any], session_id: str) -> str | None:
    """The checkpoint the session started from while its restored agent has not run yet (else None)."""
    cur = await conn.execute(
        "SELECT restored_object_id::text FROM runner.context_session WHERE session_id = %s"
        " AND restored_object_id IS NOT NULL AND NOT restore_started",
        (session_id,),
    )
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def mark_restore_failed(conn: AsyncConnection[Any], session_id: str) -> bool:
    """A session that started from a checkpoint failed inside its start window: that checkpoint does not resume."""
    cur = await conn.execute(
        "UPDATE runner.context_session SET restore_failed = true, restore_audit = NULL WHERE session_id = %s"
        " AND restored_object_id IS NOT NULL AND NOT restore_started",
        (session_id,),
    )
    return cur.rowcount == 1


START_FAILURES = frozenset({"agent_start_failed", "sandbox_failed"})
"""Failures of a start that a checkpoint it restored may have caused (`mark_restore_failed`)."""
RESTORE_FAILURES_MAX = 2
"""Failed starts from one checkpoint after which it is never used again (`restore_refused`)."""


async def restore_failures(conn: AsyncConnection[Any], task_id: str, object_id: str) -> int:
    """How many starts from `object_id` failed on this device."""
    cur = await conn.execute(
        "SELECT count(*) FROM runner.context_session WHERE task_id = %s AND restored_object_id = %s AND restore_failed",
        (task_id, object_id),
    )
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def restore_refused(conn: AsyncConnection[Any], task_id: str, object_id: str, session_id: str) -> bool:
    """Whether the start of main session `session_id` must not restore `object_id`: a start from it failed
    `RESTORE_FAILURES_MAX` times on this device (never again), or the previous start of the task on this device - the
    newest other main session of the task that got a VM (a start refused before, for lack of capacity for example,
    never got to its restore and does not count) - was such a failed start (the next start goes without it; when that
    one fails too, the checkpoint was not the cause, and the start after it may try the checkpoint once more)."""
    failures = await restore_failures(conn, task_id, object_id)
    if failures >= RESTORE_FAILURES_MAX:
        return True
    if failures == 0:
        return False
    cur = await conn.execute(
        "SELECT c.restored_object_id::text, coalesce(c.restore_failed, false) FROM runner.session s"
        " LEFT JOIN runner.context_session c ON c.session_id = s.id"
        " WHERE s.task_id = %s AND s.depth = 0 AND s.id <> %s AND s.vm_id IS NOT NULL"
        " ORDER BY s.created_at DESC, s.id DESC LIMIT 1",
        (task_id, session_id),
    )
    row = await cur.fetchone()
    return row is not None and row[0] == object_id and bool(row[1])


async def access_of(
    conn: AsyncConnection[Any], session_id: str | None
) -> tuple[str | None, str | None, str | None] | None:
    """`(bound_family, model_access, model_id)` of a session on this device (ADR-791), None for no session or one this
    device does not know."""
    if session_id is None:
        return None
    cur = await conn.execute(
        "SELECT bound_family, model_access, model_id FROM runner.session WHERE id = %s", (session_id,)
    )
    row = await cur.fetchone()
    return None if row is None else (row[0], row[1], row[2])


async def crossed(conn: AsyncConnection[Any], session_id: str | None) -> bool:
    """The session of a checkpoint was ended for being served across provider families (`runner.session.model_crossed`,
    ADR-791): its conversation carries a model of the other family, so none of its checkpoints is restored."""
    if session_id is None:
        return False
    cur = await conn.execute("SELECT model_crossed FROM runner.session WHERE id = %s", (session_id,))
    row = await cur.fetchone()
    return row is not None and bool(row[0])


# -- objects -------------------------------------------------------------------------------------------------------


async def insert_object(
    conn: AsyncConnection[Any],
    *,
    manifest: Mapping[str, Any],
    sig: str,
    source: str,
    state: str,
    size: int,
    at: datetime,
    kind: str = "context",
) -> None:
    await conn.execute(
        "INSERT INTO runner.context_object (object_id, task_id, session_id, org_id, wg_id, source, state, manifest,"
        " sig, bytes, created_at, committed_at, kind) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (object_id) DO NOTHING",
        (
            manifest["object"],
            manifest["task"],
            manifest["session"],
            manifest["org"],
            manifest["wg"],
            source,
            state,
            Jsonb(dict(manifest)),
            sig,
            size,
            at,
            at if state == "committed" else None,
            kind,
        ),
    )


async def has_object(conn: AsyncConnection[Any], session_id: str) -> bool:
    """Whether a checkpoint of the session is in the local cache."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.context_object WHERE session_id = %s AND kind = 'context' LIMIT 1", (session_id,)
    )
    return await cur.fetchone() is not None


async def get_object(conn: AsyncConnection[Any], object_id: str) -> StoredObject | None:
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(f"SELECT {OBJECT_COLUMNS} FROM runner.context_object WHERE object_id = %s", (object_id,))
    row = await cursor.fetchone()
    return None if row is None else StoredObject(**row)


async def objects_of_task(conn: AsyncConnection[Any], task_id: str) -> list[StoredObject]:
    """Every cached checkpoint of a task (refused ones too: their local copy is complete), with the creation time of
    its session where that session is one of this device's."""
    cursor = conn.cursor(row_factory=dict_row)
    columns = ", ".join(f"o.{part.strip()}" for part in OBJECT_COLUMNS.split(","))
    await cursor.execute(
        f"SELECT {columns}, s.created_at AS session_created_at FROM runner.context_object o"
        " LEFT JOIN runner.session s ON s.id = o.session_id WHERE o.task_id = %s AND o.kind = 'context'"
        " ORDER BY o.object_id",
        (task_id,),
    )
    return [StoredObject(**row) for row in await cursor.fetchall()]


async def uploads(conn: AsyncConnection[Any], at: datetime, limit: int = 8) -> list[StoredObject]:
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {OBJECT_COLUMNS} FROM runner.context_object WHERE state = 'sealed'"
        " AND (next_at IS NULL OR next_at <= %s) ORDER BY created_at, object_id LIMIT %s",
        (at, limit),
    )
    return [StoredObject(**row) for row in await cursor.fetchall()]


async def uploaded(conn: AsyncConnection[Any], object_id: str, count: int) -> None:
    await conn.execute(
        "UPDATE runner.context_object SET uploaded = GREATEST(uploaded, %s), attempts = 0 WHERE object_id = %s",
        (count, object_id),
    )


async def finish_object(conn: AsyncConnection[Any], object_id: str, state: str, at: datetime) -> None:
    """`committed` (the hub holds it) or `refused` (for good; the local copy stays)."""
    await conn.execute(
        "UPDATE runner.context_object SET state = %s, committed_at = %s, next_at = NULL WHERE object_id = %s",
        (state, at if state == "committed" else None, object_id),
    )


async def retry_upload(conn: AsyncConnection[Any], object_id: str, next_at: datetime) -> None:
    await conn.execute(
        "UPDATE runner.context_object SET attempts = attempts + 1, next_at = %s WHERE object_id = %s",
        (next_at, object_id),
    )


async def delete_object(conn: AsyncConnection[Any], object_id: str) -> None:
    await conn.execute("DELETE FROM runner.context_object WHERE object_id = %s", (object_id,))


async def cache_rows(conn: AsyncConnection[Any]) -> list[StoredObject]:
    """Every cached object, newest first."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(f"SELECT {OBJECT_COLUMNS} FROM runner.context_object ORDER BY created_at DESC, object_id DESC")
    return [StoredObject(**row) for row in await cursor.fetchall()]


# -- pull-request links --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PullRequest:
    operation_id: str
    session_id: str
    task_id: str
    wg_id: str
    org_id: str
    repo: str
    number: int
    attempts: int
    adopted: bool = False
    """The operation found the pull request open already (`result.existing`): its link is sealed as adopted, so no
    reader takes the session for its creator (CI-02, spec 16 section 18.6)."""


OWN_CREATION = (
    "EXISTS (SELECT 1 FROM runner.operation p WHERE p.type = 'github.create_pull_request' AND p.state = 'succeeded'"
    " AND p.session_id = o.session_id AND (p.result->'existing') IS DISTINCT FROM 'true'::jsonb"
    " AND jsonb_typeof(p.params->'repo') = 'string' AND lower(p.params->>'repo') = lower(o.params->>'repo')"
    " AND jsonb_typeof(p.result->'number') = 'number' AND p.result->'number' = o.result->'number')"
)
"""The session of the operation `o` created that pull request itself (a succeeded `github.create_pull_request`
without `existing`); the same text is in migration `0070_adopted_pr_links`."""
ADOPTED = "(o.result->'existing') IS NOT DISTINCT FROM 'true'::jsonb"


async def settle_own_adoptions(conn: AsyncConnection[Any]) -> int:
    """Operations that found open a pull request their own session created are done without a registration: the
    creation registers the link, sealed as created, and an adoption must not reseal it as adopted (CI-02, D-12). Their
    row takes the creation's epoch and tag when that is registered already. Returns how many were settled."""
    cursor = await conn.execute(
        "INSERT INTO runner.context_pr_link (operation_id, state, epoch, tag)"
        " SELECT DISTINCT ON (o.id) o.id, 'done', c.epoch, c.tag FROM runner.operation o"
        " LEFT JOIN runner.operation p ON p.type = 'github.create_pull_request' AND p.state = 'succeeded'"
        " AND p.session_id = o.session_id AND (p.result->'existing') IS DISTINCT FROM 'true'::jsonb"
        " AND lower(p.params->>'repo') = lower(o.params->>'repo') AND p.result->'number' = o.result->'number'"
        " LEFT JOIN runner.context_pr_link c ON c.operation_id = p.id AND c.state = 'done'"
        f" WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded' AND {ADOPTED} AND {OWN_CREATION}"
        " AND NOT EXISTS (SELECT 1 FROM runner.context_pr_link l WHERE l.operation_id = o.id)"
        " ORDER BY o.id, c.epoch DESC NULLS LAST ON CONFLICT (operation_id) DO NOTHING"
    )
    return cursor.rowcount


ADOPTED_WAIT_S = LINK_WAIT_S
"""How long after its operation an adopted pull request is registered at the earliest: the creating session of the
same task, maybe on another device, registers its link first (a few seconds after its operation, later after a hub
outage), so the hub keeps the creation's row and the adoption only finds it there (`prlinks._stored_adopted`). The
bound of a late link (`ci.bounds.LINK_WAIT_S`, spec 16 section 18.6), which the controller waits as well."""


async def pr_link_work(conn: AsyncConnection[Any], at: datetime, limit: int = 16) -> list[PullRequest]:
    """Succeeded `github.create_pull_request` operations of this device not registered yet (and due; an adopted pull
    request `ADOPTED_WAIT_S` after its operation at the earliest); an operation that adopted a pull request its own
    session created is settled by `settle_own_adoptions` instead."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        "SELECT o.id::text AS operation_id, o.session_id::text AS session_id, o.task_id::text AS task_id,"
        " o.wg_id::text AS wg_id, o.org_id::text AS org_id, o.params->>'repo' AS repo,"
        f" (o.result->>'number')::bigint AS number, COALESCE(l.attempts, 0) AS attempts, {ADOPTED} AS adopted"
        " FROM runner.operation o LEFT JOIN runner.context_pr_link l ON l.operation_id = o.id"
        " WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded' AND o.org_id IS NOT NULL"
        f" AND NOT ({ADOPTED} AND {OWN_CREATION}) AND (NOT {ADOPTED} OR o.updated_at <= %s)"
        " AND jsonb_typeof(o.result->'number') = 'number' AND jsonb_typeof(o.params->'repo') = 'string'"
        " AND (l.operation_id IS NULL OR (l.state = 'pending' AND (l.next_at IS NULL OR l.next_at <= %s)))"
        " ORDER BY o.updated_at, o.id LIMIT %s",
        (at - timedelta(seconds=ADOPTED_WAIT_S), at, limit),
    )
    return [PullRequest(**row) for row in await cursor.fetchall()]


async def pr_link_state(
    conn: AsyncConnection[Any],
    operation_id: str,
    state: str,
    *,
    next_at: datetime | None = None,
    link: tuple[int, str] | None = None,
) -> None:
    """The registration's state; `link` the epoch and tag the hub accepted (HOT-53, kept once known)."""
    epoch, tag = link or (None, None)
    await conn.execute(
        "INSERT INTO runner.context_pr_link (operation_id, state, attempts, next_at, epoch, tag)"
        " VALUES (%s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (operation_id) DO UPDATE SET state = EXCLUDED.state, next_at = EXCLUDED.next_at,"
        " attempts = runner.context_pr_link.attempts + EXCLUDED.attempts, updated_at = now(),"
        " epoch = COALESCE(EXCLUDED.epoch, runner.context_pr_link.epoch),"
        " tag = COALESCE(EXCLUDED.tag, runner.context_pr_link.tag)",
        (operation_id, state, 1 if state == "pending" else 0, next_at, epoch, tag),
    )


# -- who took part in a pull request (ADR-650) ---------------------------------------------------------------------

INVOLVEMENT_TYPES = (
    "github.create_pull_request",
    "github.push",
    "github.rebase",
    "github.merge_base",
    "github.comment",
    "review.verdict",
    "github.update_pull_request",
    "github.merge",
    "github.get_pull_request",
    "github.list_commits",
    "github.list_reviews",
)
"""The operation types that touch a pull request (`contexts.involvement`)."""


@dataclass(frozen=True)
class Touch:
    """A succeeded operation of this device that may have touched a pull request."""

    operation_id: str
    session_id: str
    task_id: str
    wg_id: str
    org_id: str
    """The organization of the operation's session: only a row of the hub's core organization names its pull request
    in the clear (ADR-1137 section 6)."""
    type: str
    params: dict[str, Any]
    result: dict[str, Any]
    created_at: datetime
    attempts: int
    waits: int


async def involvement_work(conn: AsyncConnection[Any], at: datetime, limit: int = 50) -> list[Touch]:
    """Succeeded operations of the `INVOLVEMENT_TYPES` not registered yet (and due), oldest first - also those stored
    before ADR-650 (the back-fill)."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        "SELECT o.id::text AS operation_id, o.session_id::text AS session_id, o.task_id::text AS task_id,"
        " o.wg_id::text AS wg_id, o.org_id::text AS org_id, o.type, o.params,"
        " CASE WHEN jsonb_typeof(o.result) = 'object' THEN o.result ELSE '{}'::jsonb END AS result, o.created_at,"
        " COALESCE(i.attempts, 0) AS attempts, COALESCE(i.waits, 0) AS waits"
        " FROM runner.operation o LEFT JOIN runner.context_pr_involvement i ON i.operation_id = o.id"
        " WHERE o.type = ANY(%s) AND o.state = 'succeeded' AND o.org_id IS NOT NULL"
        " AND (i.operation_id IS NULL OR (i.state = 'pending' AND (i.next_at IS NULL OR i.next_at <= %s)))"
        " ORDER BY o.created_at, o.id LIMIT %s",
        (list(INVOLVEMENT_TYPES), at, limit),
    )
    return [Touch(**row) for row in await cursor.fetchall()]


_STATED = (
    "(SELECT {shut} AS shut, created_at AS stated_at FROM runner.operation WHERE type = '{type}'"
    " AND state = 'succeeded' AND lower(params->>'repo') = lower(%(repo)s) AND params->>'number' = found.number::text"
    " AND jsonb_typeof(params->'number') = 'number' AND {seen} AND created_at <= %(at)s"
    " ORDER BY created_at DESC LIMIT 1)"
)
_CREATED = (
    "(SELECT {shut} AS shut, {stated} AS stated_at FROM runner.operation o{join}"
    " WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND lower(o.params->>'repo') = lower(%(repo)s) AND o.result->>'number' = found.number::text"
    " AND jsonb_typeof(o.result->'number') = 'number'"
    " AND {stated} <= %(at)s{seen} ORDER BY {stated} DESC LIMIT 1)"
)
OBSERVED = (
    _STATED.format(
        type="github.update_issue", shut="params->>'state' = 'closed'", seen="params->>'state' IN ('open', 'closed')"
    ),
    _STATED.format(
        type="github.get_pull_request",
        shut="result->>'state' = 'closed'",
        seen="result->>'state' IN ('open', 'closed')",
    ),
    _STATED.format(
        type="github.get_issue",
        shut="result->>'state' = 'closed'",
        seen="result->>'state' IN ('open', 'closed') AND result->>'pull_request' = 'true'",
    ),
    _CREATED.format(shut="false", stated="o.created_at", join="", seen=""),
    _CREATED.format(
        shut="true",
        stated="p.outcome_at",
        join=" JOIN runner.pr_outcome p ON p.operation_id = o.id",
        seen=" AND p.outcome IN ('merged', 'closed')",
    ),
)
"""The newest observation of the state of the candidate pull request `found.number` of `repo` of each kind this
device's store keeps, stated at or before `at`, each one probe of an index of runner migration
`20261224091000_operation_pull_state` (`operation_pull_state`, `operation_pull_created`): a `github.update_issue` that
closed or reopened it, a `github.get_pull_request` that read it closed or open, a `github.get_issue` that read it as a
pull request closed or open (its plain `state` and `pull_request`, `operations.records.REFERENCES`), a
`github.create_pull_request` that opened it or found it open (open at its time), and the outcome `merged` or `closed` of
a pull request this device opened (`runner.pr_outcome`, `contexts.outcomes`) at its time."""
OPEN_NOW = (
    "NOT COALESCE((SELECT shut FROM ("
    + " UNION ALL ".join(OBSERVED)
    + ") stated ORDER BY stated_at DESC LIMIT 1), false)"
)
"""A candidate number `found.number` of `pull_of_branch` with `open_only` the store does not know closed at `at`: the
newest of its observations (`OBSERVED`) is not `closed`, or there is none. Facts the store keeps already, never a read
of GitHub (KONZEPT E-93), and only for the distinct numbers the branch names, each number once and each observation by
index, so the many candidate rows of one number cost no more than one."""


WRITTEN = (
    "SELECT moved, sha, put, put AND (rewritten OR EXISTS (SELECT 1 FROM runner.operation c"
    " WHERE c.task_id = %(task)s AND c.created_at <= %(at)s AND c.type = 'github.commit' AND c.state = 'succeeded'"
    " AND c.params->>'branch' = %(branch)s AND c.result->>'commit_sha' = w.sha)) AS made FROM ("
    "SELECT lower(CASE WHEN o.type = 'github.rebase' THEN o.params->>'repo'"
    " ELSE COALESCE(o.result->>'fork', o.params->>'repo') END) AS moved, s.sha, s.put, s.rewritten"
    " FROM runner.operation o, LATERAL (VALUES (o.result->>'sha', true, false), (o.params->>'commit_sha', true, false),"
    " (o.result->>'before', false, false), (o.result->>'old_sha', false, false),"
    " (o.result->>'new_sha', o.result->>'commits' ~ '^[1-9][0-9]*$', true)) s (sha, put, rewritten)"
    " WHERE o.task_id = %(task)s AND o.created_at <= %(at)s AND o.type IN ('github.push', 'github.rebase')"
    " AND o.state = 'succeeded' AND o.params->>'branch' = %(branch)s AND s.sha IS NOT NULL) w"
)
"""The commits the pushes and rebases of the task put on, or found at, `branch` at or before `at`, each with the
repository it moved (`pull_of_branch`, `placed`): `put` a push's `sha` and `commit_sha` in its fork or `repo` and a
rebase's `new_sha` where it wrote commits, else found (a push's `before`, a rebase's `old_sha`). `made`: a put commit
the task created itself - its own `github.commit` of `branch` (also a merge commit), or a rebase that wrote commits -,
so no other repository can have had it before; a fast-forward to a commit of another repository is put, not made
(Review 1 of #4448). Probes of `operation_task` only."""
_BOTH = "%(head_id)s::text IS NOT NULL AND result->>'head_repo_id' IS NOT NULL"
_BY_ID = f"WHEN {_BOTH} AND result->>'head_repo_id' = %(head_id)s::text THEN 0 WHEN {_BOTH} AND NOT %(kept)s THEN NULL"
_SEEN = "EXISTS (SELECT 1 FROM written w WHERE w.sha = result->'head'->>'sha' AND w.moved {op} lower(%(head)s){made})"
_HERE, _ELSEWHERE = _SEEN.format(op="=", made=""), _SEEN.format(op="<>", made="")
_MADE_HERE, _MADE_ELSEWHERE = _SEEN.format(op="=", made=" AND w.made"), _SEEN.format(op="<>", made=" AND w.made")
HEAD_RULE = {
    "github.create_pull_request": (
        f"CASE {_BY_ID} WHEN lower(COALESCE(result->>'fork', params->>'repo')) = lower(%(head)s) THEN 0 END"
    ),
    "github.get_pull_request": (
        f"CASE {_BY_ID} WHEN %(own)s AND {_HERE} AND NOT {_ELSEWHERE} THEN 0"
        f" WHEN %(own)s AND {_MADE_ELSEWHERE} AND NOT {_HERE} THEN NULL WHEN %(own)s THEN 1"
        f" WHEN {_MADE_HERE} AND NOT {_ELSEWHERE} THEN 0 END"
    ),
    "github.merge_base": f"CASE {_BY_ID} WHEN %(own)s THEN 1 END",
}
"""The rank of a candidate row of each kind for the write's head repository (`pull_of_branch`, its table): 0 it is
confirmed there, 1 it fits by the names alone, NULL it counts for none."""
_KINDS = [
    (kind, number, head, typed, HEAD_RULE[kind])
    for kind, number, head, typed in (
        ("github.create_pull_request", "result->>'number'", "params->>'head'", "result->'number'"),
        ("github.get_pull_request", "params->>'number'", "result->'head'->>'ref'", "params->'number'"),
        ("github.merge_base", "params->>'number'", "result->>'branch'", "params->'number'"),
    )
]
_NAMED = (
    "SELECT ({number})::bigint AS number, task_id, created_at, {rank} AS rank FROM runner.operation"
    " WHERE type = '{type}' AND state = 'succeeded' AND lower(params->>'repo') = lower(%(repo)s)"
    " AND {branch} = %(branch)s AND jsonb_typeof({typed}) = 'number'"
)


async def pull_of_branch(
    conn: AsyncConnection[Any],
    task_id: str,
    repo: str,
    branch: str,
    *,
    at: datetime,
    others: bool,
    timed: bool = False,
    open_only: bool = False,
    head_repo: str | None = None,
    head_repo_id: int | None = None,
    head_repo_kept: bool = False,
) -> int | None:
    """The pull request whose head is `branch` of `repo` as an operation of this device names it: the pull request
    it opened (`github.create_pull_request`), read (`github.get_pull_request`) or merged its base into
    (`github.merge_base`). Without `others` only the operations of the task count, its newest; with `timed` (a row
    outside the core repositories while the hub keeps them, `contexts.involvement`) the newest made at or before `at`
    (the push or rebase) instead, so a delayed registration never names a pull request the task opened on the same
    branch later, and only without one the earliest after `at` (a first push before the pull request is opened). With
    `others` only those of other tasks, the one nearest in time to `at`, so a branch name reused later or earlier names
    the pull request of its own time. With `open_only` (every push and rebase, `contexts.involvement`; since Review 2
    of #4439 in the core repositories too) a pull request the store knows closed at or before `at` counts for none
    (`OPEN_NOW`, decided once per distinct candidate number, then the candidate rows are filtered by it), so a branch
    name reused after its pull request was closed, or a newer read of a closed pull request of the same branch name,
    never takes the write from the open one.

    With `head_repo`, the repository the push or rebase moved (a fork, or `repo` itself), each candidate row is judged
    by what it tells of the repository of its pull request's head (`HEAD_RULE`, Review 2 of #4403, #4423 and #4439),
    and the rows that tell it (`confirmed`) come before those that only fit by the names (`by name`); within each the
    order above decides. `head_repo_id` is GitHub's immutable ID of the moved repository, a candidate's the plain
    `result.head_repo_id` (`operations.records.DEVICE_ONLY`). With `head_repo_kept` the write's ID came from the
    response cache without asking GitHub (`github.ops.confirmed`, Review 1 of #4448): equal to a row's it confirms (a
    renamed fork keeps its ID), different from it it counts as unknown and the names decide - the repository may have
    been made anew under its name since; a fresh answer or a 304 confirms and excludes. A read's head commit
    (`head.sha`) is judged by the task's own pushes and rebases of `branch` at or before `at` (`WRITTEN`): `known` in a
    repository where one of them put or found it there, `made` where one of them put there a commit the task created.
    A read the hub answered (its brief state `hubpull` or its mirror `mirror.pull`) names no ID; a merge preparation
    names no head commit.

    | Candidate row (state open or unknown) | Both IDs   | Else what the row tells        | To `repo` | To a fork |
    |---|---|---|---|---|
    | creation `github.create_pull_request` | equal      | -                              | confirmed | confirmed |
    | creation                              | different  | -                              | never     | never     |
    | creation                              | -, or kept | its head repo is the moved one | confirmed | confirmed |
    | creation                              | -, or kept | its head repo is another one   | never     | never     |
    | read `github.get_pull_request`        | equal      | -                              | confirmed | confirmed |
    | read                                  | different  | -                              | never     | never     |
    | read (GitHub or the hub)              | -, or kept | made here, known nowhere else  | confirmed | confirmed |
    | read                                  | -, or kept | found or put here only         | confirmed | never     |
    | read                                  | -, or kept | made elsewhere, unknown here   | never     | never     |
    | read                                  | -, or kept | any other head commit          | by name   | never     |
    | merge preparation `github.merge_base` | equal      | -                              | confirmed | confirmed |
    | merge preparation                     | different  | -                              | never     | never     |
    | merge preparation                     | -, or kept | names no head commit           | by name   | never     |
    | any row known closed at `at`          | any        | `OPEN_NOW`, with `open_only`   | never     | never     |

    `-, or kept`: no ID on one side, or different IDs where the write's is kept. A commit a write only found
    (`before`, `old_sha`) or put without making it (a fast-forward) confirms a write to `repo` alone and excludes
    nothing; a fork is confirmed by a read only through a commit the task made and put there alone; a commit known in
    two repositories confirms none. So a write never names a pull request whose head is known to lie in another
    repository or that was known closed when it was made, and a write to the repository itself keeps every other link
    the names alone gave it.
    Undecidable (H1): reads without an ID of two pull requests of `branch`, one with its head in `repo` and one in a
    fork, neither decided by a commit, take a write to `repo` by the order alone - the newest, as before the IDs were
    kept; and a write to a fork whose pull request is known only from such a read waits for a creation, an ID or a
    read of a commit the task made there (never a link to a head that may lie upstream)."""
    union = " UNION ALL ".join(
        _NAMED.format(number=number, type=kind, branch=head, typed=typed, rank="0" if head_repo is None else rank)
        for kind, number, head, typed, rank in _KINDS
    )
    # `written` only where a read's head commit is judged (`HEAD_RULE`); without `head_repo` every row ranks alike
    if others:
        where, order = "task_id <> %(task)s", "abs(extract(epoch FROM created_at - %(at)s))"
    elif timed:
        where = "task_id = %(task)s"
        order = "created_at > %(at)s, CASE WHEN created_at <= %(at)s THEN created_at END DESC NULLS LAST, created_at"
    else:
        where, order = "task_id = %(task)s", "created_at DESC"
    where += " AND rank IS NOT NULL"
    written = f"WITH written AS MATERIALIZED ({WRITTEN})," if head_repo is not None else "WITH"
    statement = f"{written} named AS (SELECT number, task_id, created_at, rank FROM ({union}) found WHERE {where})"
    statement += f" SELECT number FROM named ORDER BY rank, {order} LIMIT 1"
    if open_only:
        statement = (
            f"{written} named AS MATERIALIZED (SELECT number, task_id, created_at, rank FROM ({union}) found"
            f" WHERE {where}),"
            f" still_open AS (SELECT number FROM (SELECT DISTINCT number FROM named) found WHERE {OPEN_NOW})"
            f" SELECT number FROM named WHERE number IN (SELECT number FROM still_open) ORDER BY rank, {order} LIMIT 1"
        )
    values = {
        "branch": branch,
        "repo": repo,
        "task": task_id,
        "at": at,
        "head": head_repo,
        "head_id": None if head_repo_id is None else str(head_repo_id),
        "kept": head_repo_kept,
        "own": head_repo is not None and head_repo.lower() == repo.lower(),
    }
    cur = await conn.execute(statement, values)
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def head_of_branch(
    conn: AsyncConnection[Any], task_id: str, repo: str, branch: str, *, at: datetime
) -> str | None:
    """The head a `github.create_pull_request` of the task opened or found: the head of the task's newest succeeded
    `github.push` to `branch` of `repo` (`result.sha`, else `params.commit_sha`) or `github.rebase` of it that moved
    the branch (`result.new_sha`, its repository `result.upstream`), made at or before `at`; None without one - the
    creation's result names no head (`contexts.involvement`, a pull request outside the core repositories)."""
    cur = await conn.execute(
        "SELECT CASE type WHEN 'github.rebase' THEN result->>'new_sha'"
        " ELSE COALESCE(result->>'sha', params->>'commit_sha') END FROM runner.operation"
        " WHERE task_id = %(task)s AND state = 'succeeded' AND params->>'branch' = %(branch)s AND created_at <= %(at)s"
        " AND ((type = 'github.push' AND lower(params->>'repo') = lower(%(repo)s))"
        " OR (type = 'github.rebase' AND lower(result->>'upstream') = lower(%(repo)s)"
        " AND result->>'up_to_date' IS DISTINCT FROM 'true'))"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        {"task": task_id, "branch": branch, "repo": repo, "at": at},
    )
    row = await cur.fetchone()
    return None if row is None or row[0] is None else str(row[0])


READ_TYPES = ("github.get_pull_request", "github.list_commits", "github.list_reviews")


async def read_before(conn: AsyncConnection[Any], touch: Touch, repo: str, number: int) -> bool:
    """Whether the session read the same pull request before (`contexts.involvement` registers the first read)."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.operation WHERE session_id = %s AND type = ANY(%s) AND state = 'succeeded'"
        " AND lower(params->>'repo') = lower(%s) AND params->'number' = to_jsonb(%s::bigint)"
        " AND (created_at, id) < (%s, %s) LIMIT 1",
        (touch.session_id, list(READ_TYPES), repo, number, touch.created_at, touch.operation_id),
    )
    return await cur.fetchone() is not None


async def own_creation(conn: AsyncConnection[Any], operation_id: str) -> bool:
    """Whether the session of the operation created the pull request it found open itself (`OWN_CREATION`, CI-02 D-12):
    such an adoption is no involvement of its own, the creation's `created` row says it (`contexts.involvement`)."""
    cur = await conn.execute(f"SELECT 1 FROM runner.operation o WHERE o.id = %s AND {OWN_CREATION}", (operation_id,))
    return await cur.fetchone() is not None


async def involvement_state(
    conn: AsyncConnection[Any],
    operation_id: str,
    state: str,
    *,
    next_at: datetime | None = None,
    waited: bool = False,
) -> None:
    """The registration's state: `pending` counts a failed attempt, or with `waited` one more wait for the pull request
    of a branch (the two never share a count)."""
    failed = 1 if state == "pending" and not waited else 0
    await conn.execute(
        "INSERT INTO runner.context_pr_involvement (operation_id, state, attempts, waits, next_at)"
        " VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (operation_id) DO UPDATE SET state = EXCLUDED.state, next_at = EXCLUDED.next_at,"
        " attempts = runner.context_pr_involvement.attempts + EXCLUDED.attempts,"
        " waits = runner.context_pr_involvement.waits + EXCLUDED.waits, updated_at = now()",
        (operation_id, state, failed, 1 if waited else 0, next_at),
    )
