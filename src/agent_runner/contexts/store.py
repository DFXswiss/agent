"""Rows of the context area (`store/migrations/0017_context.sql`; ADR-072 sections 4 and 7).

- `context_session`: one row per main session of this device that was ever due for a checkpoint (`mark_due`, `due`,
  `current`, `taken`, `postpone`, `postponed`, `drop_due`, `pending`, `mark_vm_due`, `due_on_vm`, `turn_ended`,
  `turn_cut`, `unasked`, `ask_again`, `working_since`: the periodic interval counts from the start of a turn,
  `checkpoint_holds`: whether the newest checkpoint is complete, `saved_since`: whether it is complete and newer than
  a time, `checkpoint_state` of migration `0034_golden_switch`, ADR-093), plus the restore it started with
  (`set_restored`, `take_restore_audit`, `mark_restore_started`, `unstarted_restore`, `mark_restore_failed`,
  `restore_failures`, `restore_refused`), and whether a checkpoint's session crossed provider families (`crossed`,
  ADR-791).
- `context_object`: the encrypted checkpoints of the local cache (`insert_object`, `get_object`, `objects_of_task`,
  `uploads`, `uploaded`, `finish_object`, `retry_upload`, `delete_object`, `cache_rows`), and the
  logs of test runs and work VM jobs an older runner sealed (`kind` `log`, KOR-43; since the ADR-080 addendum of
  2026-12-12 none is sealed or sent, `Checkpointer.upload` refuses them; `objects_of_task` lists only checkpoints).
- `context_pr_link`: registrations of pull requests at the hub (`pr_link_work`, `pr_link_state`).
- `context_pr_involvement` (ADR-650): registrations of every operation that touched a pull request
  (`involvement_work`, `pull_of_branch`, `read_before`, `unreported`, `involvement_state`).

A session that is or was the main orchestrator (a row in `runner.orchestrator`, or the lasting mark in
`runner.orchestrator_session`; 05-runner.md section 17.6) never becomes due: `mark_due`, `mark_periodic` and
`mark_vm_due` leave it out, and `due` and `due_on_vm` never name it (also a checkpoint that was due before the session
became the orchestrator). An export that began before asks `storable` before anything of it is stored. The pairing makes
the row of such a session where it has none, so its rest is reported (`orchestrator.store.mark`, `contexts.rest`).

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

from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice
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


_ORCHESTRATOR = (
    "EXISTS (SELECT 1 FROM (SELECT session_id FROM runner.orchestrator"
    " UNION ALL SELECT session_id FROM runner.orchestrator_session) o WHERE o.session_id = {column})"
)
"""The session `{column}` is or was the main orchestrator (05-runner.md section 17.6): its row goes with the end of the
session, the mark stays (`orchestrator.store.mark`)."""
_NOT_ORCHESTRATOR = "NOT " + _ORCHESTRATOR
NEVER_TAKEN = _ORCHESTRATOR.format(column="c.session_id")
"""No request of the `context_session` row `c` is ever taken, so nothing waits for one (`contexts.rest`, `pending`,
`taskwipe.wipe.GATES`). One can still stand there: a mark that waited for the row while the session became the
orchestrator (`orchestrator.store.mark`) does not see that in its own statement."""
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
SAVED, UNSAVED = "git", "git_unsaved"
WORKSPACE_ANSWERS = frozenset({SAVED, UNSAVED})
"""The values of `context_session.workspace_state`: whether git holds the workspace of a session at rest."""


@dataclass(frozen=True)
class Proof:
    """What a request for a checkpoint proves beside the contents of the files (ADR-4681 section 8). It decides the
    answer for the session's rest alone: the checkpoint's own state, which a switch of the VM asks, stays as it is."""

    modes: bool = True
    """The file modes of every repository were compared too."""
    unpushed: bool = False
    """A directory stands on a commit no branch at GitHub names (`gittree.Tip.unpushed`)."""

    def answer(self, workspace: str | None) -> str | None:
        """The answer for the rest to a checkpoint or refusal that calls the workspace `workspace`: an unpushed commit
        is unsaved work whatever the files say, and `git` without a look at the modes proves only the contents (None:
        no answer)."""
        if self.unpushed:
            return UNSAVED
        return workspace if workspace == UNSAVED or (workspace == SAVED and self.modes) else None


PROVEN = Proof()

_ANSWER = "workspace_state = COALESCE(CASE WHEN due_seq = %s THEN %s::text END, workspace_state)"
"""Keeps the answer of the request whose number the take or drop read; one without an answer leaves the earlier one of
this rest."""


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


async def turn_ended(conn: AsyncConnection[Any], session_id: str, *, rests: bool = False) -> None:
    """The session's turn ended (`idle`, `suspended`, `stopped`, `failed`; `contexts.session_state`): its next accepted
    prompt opens a turn (`working_since`). A column of its own (`context_session.turn_ended`), so the mark depends on no
    other observer or state of the session. Nothing is reported of this state yet (`contexts.rest`). What is known of
    the workspace (`workspace_state`) stays only when the session rested already and just changed its state (`rests`: a
    `suspended`, `stopped` or `failed` after the end of its turn changes no file)."""
    await conn.execute(
        "UPDATE runner.context_session SET turn_ended = true, rest_reported = NULL,"
        " workspace_state = CASE WHEN turn_ended AND %s THEN workspace_state END WHERE session_id = %s",
        (rests, session_id),
    )


async def forget_rest(conn: AsyncConnection[Any], session_id: str) -> None:
    """A person's terminal was attached to the resting session and is gone (`terminal_open` ends): nothing known of its
    workspace holds any more, and a session that could never be checkpointed is asked again as well (`_SETTLED`). A
    checkpoint under way may have read the files before the person changed them, so its answer does not count (the next
    `due_seq`), also for an orchestrator's session, which `mark_due` leaves out."""
    await conn.execute(
        "UPDATE runner.context_session SET rest_reported = NULL, workspace_state = NULL, impossible_turns = NULL,"
        " due_seq = due_seq + 1, terminal_open = false WHERE session_id = %s",
        (session_id,),
    )


async def terminal_attached(conn: AsyncConnection[Any], session_id: str) -> int | None:
    """A person's terminal is about to be granted on the session: counts it (`terminal_attaches`) and keeps that one is
    open (`terminal_open`) until `contexts.rest` saw that it is gone. In the store and not in memory, so neither a
    restart of the daemon nor a full round forgets it. Returns its number, which the hub holds the session's task open
    for until a report names it (ADR-4681 section 8); None for a subagent's session.

    An orchestrator's session is counted too, but no checkpoint ever answers for its workspace (module docstring). So
    what is known of it, maybe from before it became the orchestrator, ends here, also the answer of a checkpoint under
    way (the next `due_seq`), and the next report says `unknown`. `terminal_open` stays false: its end would ask for a
    checkpoint (`contexts.rest`), which a session that is no orchestrator any more would get."""
    cur = await conn.execute(
        "INSERT INTO runner.context_session AS c"
        " (session_id, task_id, org_id, wg_id, terminal_attaches, terminal_open, turn_ended)"
        " SELECT s.id, s.task_id, s.org_id, s.wg_id, 1, k.saved,"
        # no end of a turn was noted for an orchestrator without a row (`turn_ended`): it may rest already
        " NOT k.saved AND s.state IN ('idle', 'suspended', 'stopped', 'failed')"
        f" FROM runner.session s CROSS JOIN LATERAL (SELECT {_NOT_ORCHESTRATOR.format(column='s.id')} AS saved) k"
        " WHERE s.id = %s AND s.depth = 0"
        " ON CONFLICT (session_id) DO UPDATE SET terminal_open = EXCLUDED.terminal_open,"
        " terminal_attaches = c.terminal_attaches + 1,"
        " workspace_state = CASE WHEN EXCLUDED.terminal_open THEN c.workspace_state END,"
        " rest_reported = CASE WHEN EXCLUDED.terminal_open THEN c.rest_reported END,"
        " due_at = CASE WHEN EXCLUDED.terminal_open THEN c.due_at END,"
        " due_seq = CASE WHEN EXCLUDED.terminal_open THEN c.due_seq ELSE c.due_seq + 1 END"
        " RETURNING c.terminal_attaches",
        (session_id,),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def turn_cut(
    conn: AsyncConnection[Any], *, session_id: str, task_id: str, org_id: str, wg_id: str, at: datetime
) -> None:
    """The runner itself ended the main session in the middle of its turn (`sessions.events.turn_cut`), so maybe no
    record of its guest ever says so: it rests from now on, and nothing is known of its workspace. It counts as one
    whose request was dropped without an answer, so it is reported as unknown at once; no new request is due, which
    would keep a VM that does not come back from being replaced. An export under way began during the turn: its request
    gets the next number, so it is no answer for this rest, and is made again. A session that rested already stays as
    it is."""
    await conn.execute(
        "INSERT INTO runner.context_session AS c"
        " (session_id, task_id, org_id, wg_id, last_at, checkpoint_state, turn_ended)"
        " SELECT %s::uuid, %s::uuid, %s::uuid, %s::uuid, %s::timestamptz, 'dropped', true"
        f" WHERE {_NOT_ORCHESTRATOR.format(column='%s::uuid')}"
        " ON CONFLICT (session_id) DO UPDATE SET turn_ended = true, rest_reported = NULL, workspace_state = NULL,"
        f" checkpoint_state = 'dropped', last_at = EXCLUDED.last_at, {_NEXT_REQUEST.format(row='c')}"
        " WHERE NOT c.turn_ended",
        (session_id, task_id, org_id, wg_id, at, session_id),
    )


_NOT_ASKED = (
    "EXISTS (SELECT 1 FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id WHERE s.id = c.session_id"
    " AND s.state IN ('stopped', 'failed') AND v.state NOT IN ('running', 'deleted'))"
)
"""The session `c` ended and its VM does not run: nothing starts a VM for it, and a due request of it would keep the VM
from being replaced (`vm_retire.pending`)."""


async def unasked(conn: AsyncConnection[Any], session_id: str, *, at: datetime) -> bool:
    """A terminal on the resting session is gone (`forget_rest`): whether the session is not asked about its workspace
    (`_NOT_ASKED`). It then counts as one whose request was dropped without an answer, so it is reported as unknown. A
    request that is due already stays."""
    cur = await conn.execute(
        "UPDATE runner.context_session c SET checkpoint_state = 'dropped', last_at = %s"
        f" WHERE c.session_id = %s AND c.due_at IS NULL AND {_NOT_ASKED}",
        (at, session_id),
    )
    return cur.rowcount > 0


async def ask_again(conn: AsyncConnection[Any], session_ids: list[str], *, at: datetime) -> int:
    """A commit of these sessions was pushed (`gittree.record_push_of_task`). Of those at rest become due again the ones
    whose workspace held something unsaved - the answer stays until the new one - and the ones whose request is open:
    an export under way may have read the commits before the push, so its request gets the next number and its answer
    counts no more (`_ANSWER`). An ended one whose VM does not run is not asked (`_NOT_ASKED`): its answer is unknown
    until the VM is deleted. Returns how many sessions have something to do for the export loop, which the caller wakes
    after its commit (`gittree.saved`)."""
    if not session_ids:
        return 0
    resting = f"c.session_id = ANY(%s::uuid[]) AND c.turn_ended AND {_NOT_ORCHESTRATOR.format(column='c.session_id')}"
    later = await conn.execute(
        "UPDATE runner.context_session c SET workspace_state = NULL, checkpoint_state = 'dropped', last_at = %s"
        f" WHERE {resting} AND c.due_at IS NULL AND c.workspace_state = '{UNSAVED}' AND {_NOT_ASKED}",
        (at, session_ids),
    )
    asked = await conn.execute(
        f"UPDATE runner.context_session c SET due_at = LEAST(c.due_at, %s), {_NEXT_REQUEST.format(row='c')},"
        f" attempts = 0, next_at = NULL WHERE {resting}"
        f" AND (c.workspace_state = '{UNSAVED}' OR c.due_at IS NOT NULL)",
        (at, session_ids),
    )
    return later.rowcount + asked.rowcount


async def mark_unanswered(conn: AsyncConnection[Any], *, at: datetime, after: timedelta) -> int:
    """A resting main session whose request was `dropped` without an answer about its workspace becomes due again
    `after` that, while its VM exists: a passing fault that outlasted the attempts must not leave its task open for
    ever (`contexts.rest`). One that ended (`stopped`, `failed`) is never asked again: the device makes no request of it
    by a time of its own, only for an event (`ask_again`, the end of a terminal, a late record of its guest). Nor is one
    that ever was the main orchestrator (`_NOT_ORCHESTRATOR`).

    A rest whose answer an update took back (`recheck`, migration `20270101234653_rest_modes_proof`) waits for no time:
    it is checked once its report `unknown` is queued (`rest_reported`), so the hub hears the correction first. Every
    main session gets such a report, also an earlier one of the task. Returns how many became due."""
    cur = await conn.execute(
        f"UPDATE runner.context_session c SET due_at = %s, {_NEXT_REQUEST.format(row='c')}, attempts = 0,"
        " next_at = NULL, recheck = false FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id"
        " WHERE s.id = c.session_id AND s.depth = 0 AND c.turn_ended AND c.due_at IS NULL"
        " AND s.state IN ('idle', 'suspended') AND v.state <> 'deleted'"
        " AND c.workspace_state IS NULL AND c.checkpoint_state = 'dropped'"
        " AND CASE WHEN c.recheck THEN c.rest_reported IS NOT NULL ELSE c.last_at <= %s END"
        f" AND {_NOT_ORCHESTRATOR.format(column='s.id')}",
        (at, at - after),
    )
    return cur.rowcount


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
    prompt ends the mark of an ended turn, and the one of an answer an update took back (`recheck`): that rest is over.
    Returns whether the clock moved."""
    cur = await conn.execute(
        "UPDATE runner.context_session SET last_at = GREATEST(last_at, %s) WHERE session_id = %s AND turn_ended"
        " AND due_at IS NULL AND last_at IS NOT NULL AND checkpoint_state IS NOT NULL"
        " AND checkpoint_state <> ALL(%s)",
        (at, session_id, sorted(DROP_OUTCOMES)),
    )
    moved = cur.rowcount > 0
    await conn.execute(
        "UPDATE runner.context_session SET turn_ended = false, rest_reported = NULL, workspace_state = NULL,"
        " recheck = false WHERE session_id = %s",
        (session_id,),
    )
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


async def storable(conn: AsyncConnection[Any], session_id: str) -> bool:
    """Whether a checkpoint of the session may be stored: it neither is nor was the main orchestrator. The caller's
    export had a request, so the session has a row here, which stays locked until the transaction ends; a session that
    becomes the orchestrator writes the same row first (`orchestrator.store.mark`). So either that came first and is
    seen here, or the checkpoint is stored before it and holds nothing of the orchestrator. Without the row the task was
    wiped during the export (`taskwipe.wipe`), its mark with it: nothing of it is stored again."""
    cur = await conn.execute("SELECT 1 FROM runner.context_session WHERE session_id = %s FOR UPDATE", (session_id,))
    if await cur.fetchone() is None:
        return False
    # a statement of its own: it sees what was committed while the one before waited for the lock
    cur = await conn.execute(f"SELECT {_NOT_ORCHESTRATOR.format(column='%s::uuid')}", (session_id,))
    row = await cur.fetchone()
    return row is not None and bool(row[0])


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
    """Whether a checkpoint of the session is due (not taken, dropped or given up yet) and can be taken."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.context_session c WHERE c.session_id = %s AND c.due_at IS NOT NULL"
        f" AND NOT {NEVER_TAKEN}",
        (session_id,),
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
    proof: Proof = PROVEN,
) -> None:
    """The checkpoint of the request numbered `due_seq` (`DueSession.due_seq`, read before its export) is taken (or
    identical) with the workspace state `workspace` - kept as `archive_state` next to `archive_sha256`, so an identical
    export takes it again (`DueSession.archive_state`) and a `dropped` of a request in between never stays - and the
    `references` of its `git.json` (None: they stay). A request marked after it was read (the end of a turn during a
    periodic export) has a later number and stays due, also when its mark kept the earlier due time
    (`_THIS_REQUEST`); when that request forgot the archive hash (`mark_due` with `forget`: the hub expired the upload
    of an object) the hash stays forgotten, so its export is taken as a new object even when it is identical. The state
    answers for the present rest (`workspace_state`) only when no request was marked since: an export that began during
    the turn says nothing about its end. What the answer is beside the state says `proof` (`Proof.answer`)."""
    answer = proof.answer(workspace)
    await conn.execute(
        "UPDATE runner.context_session SET"
        " archive_sha256 = CASE WHEN due_seq <> %s AND archive_sha256 IS NULL THEN NULL ELSE %s END,"
        f" checkpoint_state = %s, archive_state = %s, {_ANSWER},"
        " checkpoint_refs = COALESCE(%s, checkpoint_refs), last_at = %s, attempts = 0,"
        " next_at = NULL, impossible_reason = NULL, impossible_turns = NULL, impossible_vm_id = NULL,"
        f" {_THIS_REQUEST} WHERE session_id = %s",
        (
            due_seq,
            sha256,
            workspace,
            workspace,
            due_seq,
            answer,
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
    workspace: str | None = None,
) -> None:
    """No checkpoint was taken for the request numbered `due_seq`: `dropped` (the session or its VM is gone), `nothing`
    (no complete turn to save) or `impossible` (never savable on this VM: `reason`, and the accepted prompts so far,
    HOT-24); a request marked since stays due (`_THIS_REQUEST`). `workspace`: what the refusal said of the workspace
    (`WORKSPACE_ANSWERS`), None for nothing."""
    assert outcome in DROP_OUTCOMES
    impossible = outcome == "impossible"
    await conn.execute(
        "UPDATE runner.context_session SET last_at = %s, attempts = 0, next_at = NULL, checkpoint_state = %s,"
        " impossible_reason = %s,"
        f" impossible_turns = CASE WHEN %s THEN {_TURNS.format(column='%s::uuid')} END,"
        f" impossible_vm_id = CASE WHEN %s THEN {_ON_VM.format(column='%s::uuid')} END,"
        f" {_ANSWER}, {_THIS_REQUEST} WHERE session_id = %s",
        (
            at,
            outcome,
            reason if impossible else None,
            impossible,
            session_id,
            impossible,
            session_id,
            due_seq,
            workspace,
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
    (never savable on this VM, HOT-24). A session never checkpointed here is `checkpoint_missing` when it worked. One
    that is or was the main orchestrator and worked is `workspace_incomplete`, whatever an earlier checkpoint said: its
    turns make no request, so nothing tells what they left (05-runner.md section 17.6). A switch to a new golden still
    moves the orchestrator whose state is kept (`orchestrator.vm_retire.checkpoints` vouches for it)."""
    if not session_ids:
        return {}
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        "SELECT ids.sid::text AS session_id, c.session_id IS NOT NULL AS known, c.due_at IS NOT NULL AS due,"
        f" c.archive_sha256, c.checkpoint_state, {_TURNS.format(column='ids.sid')} AS turns,"
        f" c.impossible_vm_id IS NOT DISTINCT FROM {_ON_VM.format(column='ids.sid')} AS here,"
        f" {_ORCHESTRATOR.format(column='ids.sid')} AS orchestrator,"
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
    saved_nothing = row["known"] and not row["due"] and state == "nothing" and not row["orchestrator"]
    if row["turns"] == 0 or saved_nothing:
        return None  # it never worked, or its newest request found no complete turn: nothing to save
    if row["orchestrator"]:
        return "workspace_incomplete"  # no checkpoint will ever say more, so no start of the VM ends it
    if not row["known"] or row["due"]:
        return "checkpoint_due" if row["known"] else "checkpoint_missing"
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


async def sent_again(conn: AsyncConnection[Any], obj: StoredObject) -> bool:
    """Whether the cached archive of `obj`, whose upload the hub expired, goes up again as it is: its session is or was
    the main orchestrator or may have been (the mark in `runner.orchestrator_session`), so `mark_due` asks for no new
    export, and no newer checkpoint of it is in the cache."""
    cur = await conn.execute(
        f"SELECT {_ORCHESTRATOR.format(column='%(session)s::uuid')}"
        " AND NOT EXISTS (SELECT 1 FROM runner.context_object o WHERE o.session_id = %(session)s"
        " AND o.kind = 'context' AND (o.created_at, o.object_id) > (%(at)s::timestamptz, %(object)s::uuid))",
        {"session": obj.session_id, "at": obj.created_at, "object": obj.object_id},
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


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


SAME_PULL = " AND ".join(
    f"(jsonb_typeof(p.result->'{key}') IS DISTINCT FROM 'number'"
    f" OR jsonb_typeof(o.result->'{key}') IS DISTINCT FROM 'number' OR p.result->'{key}' = o.result->'{key}')"
    for key in ("id", "head_repo_id")
)
"""The creation `p` and the operation `o` name no two immutable IDs of GitHub: neither two IDs of the pull request
(`result.id`) nor two IDs of its head's repository (`result.head_repo_id`), where both name one (follow-up of #4532,
finding C of the review of #4532): a repository made anew under the same name numbers its pull requests from 1 again,
so name and number alone take a new pull request for the session's own old one."""
OWN_CREATION = (
    "EXISTS (SELECT 1 FROM runner.operation p WHERE p.type = 'github.create_pull_request' AND p.state = 'succeeded'"
    " AND p.id <> o.id AND p.session_id = o.session_id AND (p.result->'existing') IS DISTINCT FROM 'true'::jsonb"
    " AND jsonb_typeof(p.params->'repo') = 'string' AND lower(p.params->>'repo') = lower(o.params->>'repo')"
    f" AND jsonb_typeof(p.result->'number') = 'number' AND p.result->'number' = o.result->'number' AND {SAME_PULL})"
)
"""The session of the operation `o` created that pull request itself with another operation (a succeeded
`github.create_pull_request` without `existing` of the same name and number that names no other immutable ID,
`SAME_PULL`; never `o` itself, which `operations.creations.settle` may have made the creation since); migration
`0070_adopted_pr_links` holds the text of its time, without `SAME_PULL`."""
ADOPTED = "(o.result->'existing') IS NOT DISTINCT FROM 'true'::jsonb"


async def settle_own_adoptions(conn: AsyncConnection[Any]) -> int:
    """Operations that found open a pull request their own session created are done without a registration: the
    creation registers the link, sealed as created, and an adoption must not reseal it as adopted (CI-02, D-12). Their
    row takes the creation's epoch and tag when that is registered already - of a creation of the same pull request
    (`SAME_PULL`). Returns how many were settled."""
    cursor = await conn.execute(
        "INSERT INTO runner.context_pr_link (operation_id, state, epoch, tag)"
        " SELECT DISTINCT ON (o.id) o.id, 'done', c.epoch, c.tag FROM runner.operation o"
        " LEFT JOIN runner.operation p ON p.type = 'github.create_pull_request' AND p.state = 'succeeded'"
        " AND p.session_id = o.session_id AND (p.result->'existing') IS DISTINCT FROM 'true'::jsonb"
        " AND lower(p.params->>'repo') = lower(o.params->>'repo') AND p.result->'number' = o.result->'number'"
        f" AND {SAME_PULL}"
        " LEFT JOIN runner.context_pr_link c ON c.operation_id = p.id AND c.state = 'done'"
        f" WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded' AND {ADOPTED} AND {OWN_CREATION}"
        " AND NOT EXISTS (SELECT 1 FROM runner.context_pr_link l WHERE l.operation_id = o.id)"
        " ORDER BY o.id, c.epoch DESC NULLS LAST ON CONFLICT (operation_id) DO NOTHING"
    )
    return cursor.rowcount


ADOPTED_WAIT_S = LINK_WAIT_S
"""How long after its operation an adopted pull request is registered at the earliest: the creating session of the
same task, maybe on another device, registers its link first (a few seconds after its operation, later after a hub
outage), so the hub keeps the creation's row and the adoption only finds it there (`prlinks._stored_adopted`). The task
waits for nothing: the hub links an adoption with its involvement row, sent at once, until the creator's row comes
(`agent_hub.contexts.involvement`); this registration confirms the link and its epoch and tag on the device. The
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


async def link_again(conn: AsyncConnection[Any], operation_id: str) -> bool:
    """Make a registration the hub refused or put off due at once (`involvement._registered`); whether there was
    one."""
    cursor = await conn.execute(
        "UPDATE runner.context_pr_link SET state = 'pending', next_at = NULL, updated_at = now()"
        " WHERE operation_id = %s AND (state = 'refused' OR (state = 'pending' AND next_at IS NOT NULL))",
        (operation_id,),
    )
    return cursor.rowcount > 0


async def involvement_open(conn: AsyncConnection[Any], operation_id: str) -> bool:
    """Whether the operation's row is not at the hub yet and may still come (`prlinks.register`)."""
    cursor = await conn.execute(
        "SELECT NOT EXISTS (SELECT 1 FROM runner.context_pr_involvement WHERE operation_id = %s"
        " AND state <> 'pending')",
        (operation_id,),
    )
    row = await cursor.fetchone()
    return row is not None and bool(row[0])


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
    before ADR-650 (the back-fill). A pull request found while another session may have opened it is due at once, as
    adopted, so the hub knows who works on it; the decision who opened it makes it due again
    (`operations.creations.settle`)."""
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


BRANCH_OF = (
    "CASE type WHEN 'github.create_pull_request' THEN params->>'head'"
    " WHEN 'github.get_pull_request' THEN result->'head'->>'ref' ELSE result->>'branch' END"
)
"""The branch a row names with its pull request (`pull_of_branch`): the head of a creation, of a read, of a merge
preparation - the expression of the indexes `operation_pull_branch` (runner migration
`20261230062000_operation_pull_branch`) and `operation_pull_named` (`20261230131500_operation_pull_seen`)."""
_NAMING = ("github.create_pull_request", "github.get_pull_request", "github.merge_base")
NUMBER_OF = "CASE type WHEN 'github.create_pull_request' THEN result->>'number' ELSE params->>'number' END"
"""The number a row of `_NAMING` names: the expression of the index `operation_pull_named` (runner migration
`20261230131500_operation_pull_seen`)."""
_NAMED = (
    "FROM runner.operation WHERE state = 'succeeded'"
    " AND type IN ('github.create_pull_request', 'github.get_pull_request', 'github.merge_base')"
    " AND jsonb_typeof(CASE type WHEN 'github.create_pull_request' THEN result->'number' ELSE params->'number' END)"
    f" = 'number' AND lower(params->>'repo') = lower(%(repo)s) AND ({BRANCH_OF}) = %(branch)s"
)
_NEXT_NUMBER = f"SELECT ({NUMBER_OF}) {_NAMED} AND ({NUMBER_OF}) > numbers.number ORDER BY ({NUMBER_OF}) LIMIT 1"
_CANDIDATES = (
    f"WITH RECURSIVE numbers(number) AS ((SELECT ({NUMBER_OF}) {_NAMED} ORDER BY ({NUMBER_OF}) LIMIT 1)"
    f" UNION ALL SELECT ({_NEXT_NUMBER}) FROM numbers WHERE numbers.number IS NOT NULL)"
    " SELECT number FROM numbers WHERE number IS NOT NULL AND ({scope})"
)
"""The numbers of the pull requests rows of the scope name with the branch, by the index `operation_pull_named`: one
step of the index for each number the branch names and one for each test of the scope, however many rows name it
(Review 2 of #4461). The test of the scope is a subquery of one row, which the planner never turns into a join that
reads every row of the branch."""
_IN_SCOPE = (
    f"(SELECT 1 {_NAMED} AND ({NUMBER_OF}) = numbers.number AND task_id {{test}} %(task)s::uuid LIMIT 1) IS NOT NULL"
)
_OWN_SCOPE = _IN_SCOPE.format(test="=")
_OTHER_SCOPE = f"{_IN_SCOPE.format(test='<')} OR {_IN_SCOPE.format(test='>')}"
_SEEN_TYPES = ("github.update_issue", "github.get_pull_request", "github.get_issue", "github.merge_base")
_SEEN_BRANCH = (
    "COALESCE(CASE type WHEN 'github.get_pull_request' THEN result->'head'->>'ref'"
    " WHEN 'github.merge_base' THEN result->>'branch' END, '')"
)
_SEEN_STATE = (
    "COALESCE(CASE type WHEN 'github.update_issue' THEN params->>'state'"
    " WHEN 'github.get_pull_request' THEN result->>'state'"
    " WHEN 'github.get_issue' THEN CASE WHEN result->>'pull_request' = 'true' THEN result->>'state' END END, '')"
)
_SEEN_HEAD = (
    "COALESCE(CASE WHEN type IN ('github.get_pull_request', 'github.merge_base') THEN result->>'head_repo_id' END, '')"
)
_SEEN = (
    "FROM runner.operation WHERE state = 'succeeded'"
    " AND type IN ('github.update_issue', 'github.get_pull_request', 'github.get_issue', 'github.merge_base')"
    " AND jsonb_typeof(params->'number') = 'number' AND lower(params->>'repo') = lower(%(repo)s)"
)
"""The rows that observe a pull request of a number (`github.update_issue`, `github.get_pull_request`,
`github.get_issue`, `github.merge_base`), by the index `operation_pull_seen`: repository, number, then the class of a
row - type, branch, state, ID of the head's repository ('' for none) and task -, then its time."""
_SEEN_COLUMNS = (
    "type, task_id::text, created_at, params->>'number', NULLIF(" + _SEEN_BRANCH + ", ''),"
    " CASE WHEN type = 'github.merge_base' THEN 'open' ELSE NULLIF(" + _SEEN_STATE + ", '') END,"
    " NULLIF(" + _SEEN_HEAD + ", ''), NULL::text, NULL::text, false, NULL::text, NULL::timestamptz, id::text"
)
_CLASS = f"type, {_SEEN_BRANCH}, {_SEEN_STATE}, {_SEEN_HEAD}, task_id"
ENOUGH = 32
"""Rows of `_SEEN` read of one number at most as they are; a number with more is read as its classes
(`_CLASSES`, `_PICKED`), which keep every row the rule decides by (`_reduced`)."""
_CLASSES = (
    "WITH RECURSIVE classes(number, type, branch, state, head, task, first) AS ("
    " SELECT lowest.* FROM unnest(%(numbers)s::text[]) AS asked(number) CROSS JOIN LATERAL"
    f" (SELECT params->>'number', {_CLASS}, created_at {_SEEN} AND params->>'number' = asked.number"
    f" ORDER BY {_CLASS}, created_at LIMIT 1)"
    " lowest UNION ALL SELECT step.number, step.type, step.branch, step.state, step.head, step.task, step.first"
    " FROM classes CROSS JOIN LATERAL"
    f" (SELECT params->>'number', {_CLASS}, created_at {_SEEN} AND params->>'number' = classes.number AND ({_CLASS})"
    " > (classes.type, classes.branch, classes.state, classes.head, classes.task) ORDER BY "
    f"{_CLASS}, created_at LIMIT 1) step(number, type, branch, state, head, task, first))"
    " SELECT number, type, branch, state, head, task::text, first,"
    f" (SELECT created_at {_SEEN} AND params->>'number' = classes.number AND type = classes.type"
    f" AND {_SEEN_BRANCH} = classes.branch AND {_SEEN_STATE} = classes.state AND {_SEEN_HEAD} = classes.head"
    " AND task_id = classes.task ORDER BY created_at DESC LIMIT 1) FROM classes"
)
"""The classes of the rows of `_SEEN` of each number with the time of their first and their last row: two steps of
the index `operation_pull_seen` each (the first row of a class is the step that finds it)."""
_BATCH = 1024
"""The pairs of a class and a stretch of time one statement of `_PICKED` asks at most (`_picked`): two steps of the
index each, so one statement stays within its bound however many pairs a number has; more pairs take more statements
(`_reduced`)."""
_PICK = (
    f"SELECT {_SEEN_COLUMNS} {_SEEN} AND params->>'number' = asked.number AND type = asked.type"
    f" AND {_SEEN_BRANCH} = asked.branch AND {_SEEN_STATE} = asked.state AND {_SEEN_HEAD} = asked.head"
    " AND task_id = asked.task AND created_at BETWEEN asked.low AND asked.high ORDER BY created_at {way} LIMIT 1"
)
_UNNAMED = f"{_SEEN_BRANCH} = '' AND {_SEEN_HEAD} = ''"
"""A row of `_SEEN` that names no branch and no ID of the head's repository: a closing, a reopening, a read of an
issue (the predicate of the index `operation_pull_unnamed`, runner migration
`20261230234500_operation_pull_unnamed`)."""
_PICK_ANY = (
    f"SELECT {_SEEN_COLUMNS} {_SEEN} AND {_UNNAMED} AND params->>'number' = merged.number AND type = merged.type"
    f" AND {_SEEN_STATE} = merged.state AND created_at BETWEEN merged.low AND merged.high"
    " ORDER BY created_at {way} LIMIT 1"
)
_PICKED = (
    "SELECT picked.* FROM unnest(%(numbers)s::text[], %(types)s::text[], %(branches)s::text[], %(states)s::text[],"
    " %(heads)s::text[], %(tasks)s::uuid[], %(lows)s::timestamptz[], %(highs)s::timestamptz[])"
    " AS asked(number, type, branch, state, head, task, low, high) CROSS JOIN LATERAL"
    f" (({_PICK.format(way='ASC')}) UNION ALL ({_PICK.format(way='DESC')})) picked"
    " UNION ALL SELECT unnamed.* FROM unnest(%(merged_numbers)s::text[], %(merged_types)s::text[],"
    " %(merged_states)s::text[], %(merged_lows)s::timestamptz[], %(merged_highs)s::timestamptz[])"
    " AS merged(number, type, state, low, high) CROSS JOIN LATERAL"
    f" (({_PICK_ANY.format(way='ASC')}) UNION ALL ({_PICK_ANY.format(way='DESC')})) unnamed"
)
"""The first and the last row of each class in each stretch of time asked: two steps of the index each. A class of
rows that name no branch and no ID of the head's repository is asked without its task (`merged`, by the index
`operation_pull_unnamed`): nothing the rule decides by depends on the task of such a row (`_reduced`)."""
_KNOWN = (
    "SELECT o.type, o.task_id::text, o.created_at, o.result->>'number', o.params->>'head', NULL,"
    " o.result->>'head_repo_id', o.result->>'id', lower(COALESCE(o.result->>'fork', o.params->>'repo')),"
    " o.result->>'existing' = 'true', p.outcome, p.outcome_at, o.id::text"
    " FROM runner.operation o LEFT JOIN runner.pr_outcome p ON p.operation_id = o.id"
    " AND p.outcome IN ('merged', 'closed')"
    " WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND lower(o.params->>'repo') = lower(%(repo)s) AND o.result->>'number' = ANY(%(numbers)s)"
    " AND jsonb_typeof(o.result->'number') = 'number'"
    " UNION ALL SELECT seen.* FROM unnest(%(numbers)s::text[]) AS asked(number) CROSS JOIN LATERAL"
    f" (SELECT {_SEEN_COLUMNS} {_SEEN} AND params->>'number' = asked.number LIMIT %(enough)s) seen"
)
"""The rows of this device that name one of the candidate numbers, of any task: its creations (with the outcome
`merged` or `closed` of `runner.pr_outcome`, by the index `operation_pull_created`; a creation without `existing`
opened its pull request at its row, also the session's own one found again after a lost answer, as on develop: ADR-650,
addendum of 2026-12-31) and, up to one more than `ENOUGH` of each number, the closings and reopenings it made
(`github.update_issue`), its reads (`github.get_pull_request`, `github.get_issue` of a pull request) and merge
preparations (`_SEEN`) - one statement for every candidate."""


@dataclass(frozen=True, slots=True)
class _Known:
    """A row of `_KNOWN`: what one operation tells of a candidate pull request."""

    kind: str
    task_id: str
    at: datetime
    number: str
    branch: str | None
    state: str | None
    head_id: str | None
    pull_id: str | None
    name: str | None
    existing: bool
    outcome: str | None
    outcome_at: datetime | None
    id: str


def _facts(row: _Known) -> tuple[str | None, str | None, str | None]:
    """What a row names that never changes for one pull request: GitHub's ID of the pull request (`result.id` of a
    creation), its head branch (without the owner of a fork's `<owner>:<branch>`) and the ID of its head's
    repository."""
    pull_id = row.pull_id if row.kind == "github.create_pull_request" else None
    branch = None if row.branch is None or row.kind not in _NAMING else row.branch.split(":", 1)[-1]
    return pull_id, branch, row.head_id


_NOTHING = (None, None, None)


_Span = tuple[datetime, bool, datetime, list[_Known] | None]
"""A pull request of one number (`_spans`): when it began, whether a creation opened it then, its last proof, and its
rows (None where its facts contradict each other)."""


def _openings(rows: list[_Known]) -> list[_Known]:
    """The creations of the rows that opened their pull request then: those that did not find it open (`existing`).
    The session's own pull request found again after a lost answer counts as opened at that row, as on develop (ADR-650,
    addendum of 2026-12-31): the rows found again are judged by develop's rule. Whether the session counts as its
    creator is the role of its operation (`contexts.involvement`), not this order of time. Develop's comprehension of
    `_spans` and `_reduced`, unchanged and unsorted: both only count and compare the times of these rows."""
    return [row for row in rows if row.kind == "github.create_pull_request" and not row.existing]


def _spans(rows: list[_Known]) -> tuple[list[_Span], list[_Known]]:
    """The pull requests of the rows of one number by their facts, in the order they began, and the rows `_pulls`
    places by time (`_joined`): the parts between the creations that did not find their pull request open, each split
    by its facts. Those that began at the same moment follow each other by what identifies them (`_known_by`), then by
    their last proof, then by their facts, which no two of them share: never by the order the store gave the rows in,
    which no statement defines."""
    opening = _openings(rows)
    parts: dict[int, list[_Known]] = {}
    for row in rows:
        parts.setdefault(sum(1 for made in opening if made.at <= row.at), []).append(row)
    found: list[tuple[int, list[tuple[str, ...]], _Span]] = []
    bare: list[_Known] = []
    for part in parts.values():
        joined, loose = _joined(part)
        bare += loose
        for members, sound in joined:
            proving = [row for row in members if _facts(row) != _NOTHING] or members
            begun = min(row.at for row in proving)
            opened = any(row.at == begun and row in opening for row in proving)
            facts = sorted({tuple(fact or "" for fact in _facts(row)) for row in proving})
            span = (begun, opened, max(row.at for row in proving), members if sound else None)
            found.append((_known_by(members), facts, span))
    found.sort(key=lambda pull: (pull[2][0], pull[0], pull[2][2], pull[1]))
    return [span for _by, _named, span in found], bare


def _known_by(members: list[_Known]) -> int:
    """What identifies a pull request of `_joined`, for the order of those that began at the same moment (`_spans`): 0
    its creations or adoptions alone, 1 an observation with an ID as well, 2 a creation by its branch alone, 3 an
    observation by its branch alone. The next pull request of the number ends only its neighbour (`_pulls`), so a read
    of another branch at the moment of an adoption, which may be stale, stands between the adoption and what follows."""
    identified = [row for row in members if _facts(row)[0] is not None or None not in _facts(row)[1:]]
    creations = [row.kind == "github.create_pull_request" for row in identified or members]
    if identified:
        return 0 if all(creations) else 1
    return 2 if any(creations) else 3


def _moments(rows: list[_Known]) -> list[datetime]:
    """The moments `_pulls` compares the time of a row placed by time with: when each pull request of the rows began
    (which is also when the one before it ended) and its last proof (`_spans`)."""
    spans, _bare = _spans(rows)
    return [moment for begun, _opened, last, _rows in spans for moment in (begun, last)]


def _pulls(rows: list[_Known]) -> list[tuple[list[_Known], datetime | None, datetime | None]]:
    """The rows of one number, split by pull request, each with the moment it was over (None: not known over) and,
    for a newer one not known opened, the last proof of the one before it, after which it began (else None). A
    repository made anew numbers its pull requests from 1 again, so the pull requests of one number follow each other in
    time. A creation that did not find its pull request open opened a new one then: rows before it and rows from it on
    are never one pull request. Within that, rows that name two IDs of a pull request, two head branches or two IDs of
    the head's repository (`_facts`) are of two pull requests, joined only by these facts (`_joined`). From the first
    row that proves the newer one, the older one is over, where no row proves the older one after it (else they do not
    follow each other and neither ends the other); a row that names no ID and no branch, or a branch both name, belongs
    to the one whose time it lies in (if that one names its branch). A row of that kind that states a state - a closing,
    a reopening, a read - counts for every one that may be open then: each begun by then that no newer one ended before
    it (rows that interleave tell no order, Review 2 of #4461), and a newer one not known opened after the older one's
    last proof; a reopening thus reaches exactly the pull requests a closing then would (Review 1 of #4532). This is
    develop's rule unchanged: a pull request that is not the neighbour ends or delays none, and a recorded outcome
    stays with its creation (the reviews of #4598 at da68f602 found histories where either extension did worse than
    develop, so both are taken out; the older gaps they closed stay open, pinned in `test_involvement.py`)."""
    spans, bare = _spans(rows)
    follows = [place > 0 and spans[place - 1][2] < spans[place][0] for place in range(len(spans))]
    ends = [
        spans[place + 1][0] if place + 1 < len(spans) and follows[place + 1] else None for place in range(len(spans))
    ]
    for row in bare:
        index = max((place for place, span in enumerate(spans) if span[0] <= row.at), default=0)
        holders = [index]
        if row.state in ("open", "closed"):
            # every one that may be open then: begun by then and not ended by a newer one before it; rows that
            # interleave tell no order, and no link is better than a wrong one (Review 2 of #4461); a reopening or a
            # read that says open reaches the same ones as a closing then (Review 1 of #4532)
            holders = [
                place for place, span in enumerate(spans) if span[0] <= row.at < (ends[place] or _LATEST)
            ] or holders
            if index + 1 < len(spans) and not spans[index + 1][1] and row.at > spans[index][2]:
                holders.append(index + 1)  # the newer one may have begun before it
        branch = _facts(row)[1]
        for held in holders:
            pull = spans[held][3]
            if pull is not None and (branch is None or any(_facts(other)[1] == branch for other in pull)):
                pull.append(row)
    return [
        (kept, ends[place], spans[place - 1][2] if follows[place] and not opened else None)
        for place, (_begun, opened, _last, kept) in enumerate(spans)
        if kept
    ]


def _joined(rows: list[_Known]) -> tuple[list[tuple[list[_Known], bool]], list[_Known]]:
    """The rows between two openings (`_pulls`), split by their facts: rows of an equal pull request ID or an equal
    branch and head ID are one pull request, a row that names only the branch joins the one of that branch (with none
    it is one of its own). Each with whether its facts agree (False: they contradict each other, left out), and the rows
    that name no branch, or one that two of them name, which `_pulls` places by time."""
    facts = [_facts(row) for row in rows]
    if all(len({fact[place] for fact in facts} - {None}) < 2 for place in range(3)):
        return [(rows, True)], []
    groups: list[tuple[set[tuple[str, ...]], list[_Known]]] = []
    loose: list[tuple[_Known, str | None]] = []
    for row, (pull_id, branch, head_id) in zip(rows, facts, strict=True):
        keys: set[tuple[str, ...]] = {("pull", pull_id)} if pull_id is not None else set()
        if branch is not None and head_id is not None:
            keys.add(("head", branch, head_id))
        if not keys:
            loose.append((row, branch))
            continue
        joined = [group for group in groups if group[0] & keys]
        groups = [group for group in groups if not group[0] & keys]
        members = [row, *(other for group in joined for other in group[1])]
        groups.append((keys.union(*(group[0] for group in joined)), members))
    pulls: list[tuple[list[_Known], bool]] = []
    branches: list[set[str]] = []
    for _keys, members in groups:
        named = [_facts(row) for row in members]
        pulls.append((members, all(len({fact[place] for fact in named} - {None}) < 2 for place in range(3))))
        branches.append({fact[1] for fact in named if fact[1] is not None})
    for row, branch in loose:
        if branch is None:
            continue
        holders = [index for index, names in enumerate(branches) if branch in names]
        if not holders:
            pulls.append(([], True))
            branches.append({branch})
            holders = [len(pulls) - 1]
        if len(holders) == 1:
            pulls[holders[0]][0].append(row)
    shared = [row for row, branch in loose if branch is None or sum(branch in names for names in branches) > 1]
    return [pull for pull in pulls if pull[0]], shared


def _observed(rows: list[_Known]) -> list[tuple[datetime, bool, bool]]:
    """`(time, open, own)` of every state the rows observed: a creation opened it or found it open, a merge preparation
    found it open (`github.merge_base` refuses a closed one), a read or a closing or reopening states it, the outcome
    `merged` or `closed` of a creation shut it at its time. `own`: the device itself opened it again then
    (`github.update_issue` with `open`); a creation that found it open, a merge preparation or a read proves it open,
    never since when."""
    seen: list[tuple[datetime, bool, bool]] = []
    for row in rows:
        if row.kind == "github.create_pull_request":
            seen.append((row.at, True, False))
            if row.outcome_at is not None:
                seen.append((row.outcome_at, False, False))
        elif row.kind == "github.merge_base":
            seen.append((row.at, True, False))
        elif row.state in ("open", "closed"):
            seen.append((row.at, row.state == "open", row.kind == "github.update_issue" and row.state == "open"))
    return seen


def _fits(rows: list[_Known], head: str | None, head_id: str | None, kept: bool, own: bool) -> bool | None:
    """Whether the head of the pull request may lie in the repository the write moved, by everything the rows name of
    it (`pull_of_branch`, its table): True where an ID or a name of it is the moved one's, False where one excludes it,
    None where nothing is known of it."""
    if head is None:
        return True
    ids = {row.head_id for row in rows if row.head_id is not None}
    names = {row.name for row in rows if row.kind == "github.create_pull_request" and row.name is not None}
    if head_id is not None and head_id in ids:
        return True
    if head_id is not None and ids and not kept:
        return False
    if names:
        return head.lower() in names
    if head_id is not None and ids:
        return False
    return None if own else False


_Place = tuple[bool, bool, float, float]
"""The place of a candidate among the others (`_judged`)."""


def _judged(
    rows: list[_Known],
    span: tuple[datetime | None, datetime | None],
    branch: str,
    at: datetime,
    scope: Callable[[str], bool],
) -> _Place | None:
    """The place of one pull request among the candidates (`pull_of_branch`, its table), None where it is none: never
    a pull request no row of the scope names with the branch, over at or before the write (a newer one of its number
    began, `_pulls`), a newer one not known opened whose older one was still proven at or after the write (it did not
    exist then, and when it was opened is not known), merged then, or known closed then and not opened again by the
    device itself after it. One opened (or opened again) after the write is placed by that moment alone, after every
    one that could be open at the write: its creation that did not find it open, the session's own one found again
    after a lost answer included, as on develop (ADR-650, addendum of 2026-12-31)."""
    over, begun_after = span
    named = [row for row in rows if row.kind in _NAMING and row.branch == branch]
    mine = [row for row in named if scope(row.task_id)]
    if not mine or (over is not None and over <= at) or (begun_after is not None and begun_after >= at):
        return None
    if any(row.outcome == "merged" and row.outcome_at is not None and row.outcome_at <= at for row in rows):
        return None  # a merged pull request never opens again, whatever a later read from the cache says
    seen = _observed(rows)
    before = [item for item in seen if item[0] <= at]
    newest = max(before) if before else None  # the newest; at the same moment open over closed
    if newest is not None and not newest[1]:
        reopened = [moment for moment, is_open, made in seen if moment > at and is_open and made]
        if not reopened:
            return None
        return True, False, 0.0, min(reopened).timestamp()  # opened again after the write: by that time alone
    opened = [row.at for row in rows if row.kind == "github.create_pull_request" and not row.existing]
    if opened and min(opened) > at:
        return True, False, 0.0, min(opened).timestamp()  # opened after the write: by its opening alone
    after = [row.at for row in named if row.at > at]
    last = max((row.at for row in mine if row.at <= at), default=None)
    return (
        False,
        last is None,
        0.0 if last is None else -last.timestamp(),
        min(after).timestamp() if after else float("inf"),
    )


_EARLIEST = datetime(1, 1, 2, tzinfo=UTC)
_LATEST = datetime(9999, 12, 30, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


def _stretches(cuts: list[datetime]) -> list[tuple[datetime, datetime]]:
    """The stretches of time between the moments `cuts`, each moment a stretch of its own (times are kept to the
    microsecond): within one, every row compares alike with every moment (`_reduced`)."""
    bounds: list[tuple[datetime, datetime]] = []
    low = _EARLIEST
    for moment in sorted(set(cuts)):
        if low <= moment - _MICROSECOND:
            bounds.append((low, moment - _MICROSECOND))
        bounds.append((moment, moment))
        low = moment + _MICROSECOND
    bounds.append((low, _LATEST))
    return bounds


_Asked = tuple[tuple[str, ...], tuple[datetime, datetime]]
"""A class of `_CLASSES` (with or without its task) and a stretch of time to read its first and last row in."""
_Class = tuple[tuple[str, ...], datetime, datetime]
"""A class of `_CLASSES` with the time of its first and its last row."""


def _asked(classes: list[_Class], stretched: dict[str, list[tuple[datetime, datetime]]]) -> Iterator[_Asked]:
    """Each class with each stretch of its number that overlaps the time from its first to its last row, one after
    another (`_reduced`): a stretch outside it holds no row of the class."""
    for one, first, last in classes:
        for low, high in stretched[one[0]]:
            if low <= last and first <= high:
                yield one, (low, high)


async def _picked(
    conn: AsyncConnection[Any], values: dict[str, Any], asked: Iterator[_Asked], merged: Iterator[_Asked]
) -> list[_Known]:
    """The first and the last row of each class in each of its stretches (`_PICKED`): `asked` of a class `(number,
    type, branch, state, head, task)`, `merged` of a class without its task `(number, type, state)`; at most `_BATCH`
    pairs a statement, as many statements as the pairs need, the rows kept once by their operation."""
    found: dict[str, _Known] = {}
    while True:
        batch = list(islice(asked, _BATCH))
        batch_merged = list(islice(merged, _BATCH - len(batch)))
        if not batch and not batch_merged:
            return list(found.values())
        params = dict(values)
        for prefix, names, wanted in (
            ("", ("numbers", "types", "branches", "states", "heads", "tasks", "lows", "highs"), batch),
            ("merged_", ("numbers", "types", "states", "lows", "highs"), batch_merged),
        ):
            columns: list[Any] = list(zip(*(one + stretch for one, stretch in wanted), strict=True))
            columns = columns or [[] for _ in names]
            params.update({prefix + name: list(column) for name, column in zip(names, columns, strict=True)})
        cur = await conn.execute(_PICKED, params)
        for row in await cur.fetchall():
            known = _Known(*row)
            found[known.id] = known


async def _reduced(
    conn: AsyncConnection[Any], values: dict[str, Any], heavy: list[str], rows: list[_Known], at: datetime
) -> list[_Known]:
    """The rows of `_SEEN` of the numbers `heavy` (more than `ENOUGH` each) the rule decides by, however many there are
    (Review 2 of #4461). Of each class (type, branch, state, ID of the head's repository, task, `_CLASSES`) the first
    and the last row in each stretch between the openings of its number (creations that did not find it open) and
    `at`: its first and last of each part of `_pulls`, its newest at or before `at` and its first after it. These tell
    every pull request of the number, when it began and its last proof (`_spans`: by the first and the last row of each
    class in each part), so `_moments` of them are those of all rows. Then, of each class that names no branch or no ID
    of the head's repository (the rows `_pulls` may place by time), the first and the last in each stretch between the
    openings, `at` and these moments (Review 1 of #4532: not the time of every row found, whose count grows with the
    classes, so the steps grew with their square). An adoption (a creation that found it open) is no cut: no row is
    compared with its time alone, only through the first and the last proof of its pull request and the newest state at
    `at`, which these rows keep (Review 1 of #4532 at `ee9eb262`: the steps grew with classes times creations). A row
    in the middle of a stretch is placed like the first and the last of its class there and tells nothing they do
    not.

    A row that names no branch and no ID of the head's repository (a closing, a reopening, a read of an issue) is read
    without its task (`_PICKED`, `merged`): it is never a row of the scope (`_judged` names a pull request by the rows
    that name its branch), proves no fact (`_facts`), and the rule reads of it only its time, its type and its state
    (`_observed`, `_pulls`). So such rows of any number of tasks count as one class per type and state of the number
    (at most ten), and the reads no longer grow with the tasks times the pull requests of the number (Review 2 of
    #4532: N reads of one number on N heads, each its own pull request with two moments, and branchless reads of N
    tasks cut at all of them, so the steps grew with N squared).
    The steps of the index are at most two per class and stretch: for every class the stretches between the K
    openings of its number and `at` (2K + 3), and for the classes placed by time also between the P pull requests of
    the number by their facts (each its beginning and its last proof: 2(K + 2P) + 3). Classes placed by time are the
    rows that name a branch but no ID of its head's repository - their task stays a part of the class, since a row of
    the scope names the branch - and the at most ten classes of rows that name neither; so the steps grow with the
    classes times the openings and with the reads that name a branch without an ID times the pull requests of the
    number, never with the tasks of the rows that name neither.

    A pair of a class and a stretch is asked only where the stretch overlaps the time from the first to the last row of
    the class (`_CLASSES`, `_asked`), so the steps grow with the stretches each class spans, not with all of them. The
    pairs are made one after another (follow-up of #4532, finding E of the review of #4532: never all of them at once)
    and read in statements of at most `_BATCH` pairs: that bounds each statement, not the work of the call, which
    grows as above with the distinct spans of the number. All statements read the caller's one snapshot
    (`snapshot`)."""
    cur = await conn.execute(_CLASSES, {**values, "numbers": heavy})
    classes: list[_Class] = [(tuple(str(part) for part in row[:6]), row[6], row[7]) for row in await cur.fetchall()]
    named = [entry for entry in classes if entry[0][2] != "" or entry[0][4] != ""]
    spans: dict[tuple[str, ...], tuple[datetime, datetime]] = {}
    for one, first, last in classes:
        if one[2] == "" and one[4] == "":
            key = (one[0], one[1], one[3])
            earlier = spans.get(key, (first, last))
            spans[key] = (min(earlier[0], first), max(earlier[1], last))
    merged: list[_Class] = [(key, spans[key][0], spans[key][1]) for key in sorted(spans)]
    opening = _openings(rows)
    cuts = {number: [at, *(row.at for row in opening if row.number == number)] for number in heavy}
    stretched = {number: _stretches(moments) for number, moments in cuts.items()}
    found = await _picked(conn, values, _asked(named, stretched), _asked(merged, stretched))
    loose = [entry for entry in named if entry[0][2] == "" or entry[0][4] == ""]
    if loose or merged:
        for number in heavy:
            cuts[number] += _moments([row for row in (*rows, *found) if row.number == number])
        stretched = {number: _stretches(moments) for number, moments in cuts.items()}
    placed = await _picked(conn, values, _asked(loose, stretched), _asked(merged, stretched))
    kept = {row.id: row for row in found if row.branch is not None and row.head_id is not None}
    return list((kept | {row.id: row for row in placed}).values())


async def snapshot(conn: AsyncConnection[Any]) -> None:
    """Make the transaction of `conn`, which has not run a statement yet, read one snapshot of the store (`REPEATABLE
    READ`): every statement of `pull_of_branch` in it, of both scopes, sees the same rows (finding B of the
    review of #4532: `_reduced` reads a number in several statements, and under `READ COMMITTED` a row committed
    between them was seen by the one after it but not by `_CLASSES` before it, an answer no state of the store held)."""
    await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")


async def pull_of_branch(
    conn: AsyncConnection[Any],
    task_id: str,
    repo: str,
    branch: str,
    *,
    at: datetime,
    others: bool,
    head_repo: str | None = None,
    head_repo_id: int | None = None,
    head_repo_kept: bool = False,
) -> int | None:
    """The pull request of `repo` whose head is `branch` at the push or rebase made at `at`, as the operations of this
    device name it (Review 2 of #4454: pull requests are judged, not rows; Review 1 of #4461). Without `others` only
    the operations of the task make a pull request a candidate, with `others` only those of other tasks (once the
    task's own wait is over, `contexts.involvement`); the same rule then judges both, in and outside the core
    repositories and whether the hub keeps pull requests outside them or not.

    A candidate is a pull request an operation of the scope names with the branch: one it opened
    (`github.create_pull_request`), read (`github.get_pull_request`) or merged its base into (`github.merge_base`). Each
    is then judged with every row of the device that names its number, of any task (`_KNOWN`): the IDs of its head's
    repository (creations, reads, merge preparations), the names of that repository (its creations: the fork, else
    `repo`), when it was opened (a creation that did not find it open already), its states (`_observed`) and whether
    it was merged (`runner.pr_outcome`). Rows of one number before and from a creation that did not find it open, and
    rows that name two IDs of a pull request, two head branches or two IDs of its head's repository, are of two pull
    requests, joined only by these facts; the pull requests of one number follow each other in time (`_pulls`).
    `head_repo` is
    the repository the write moved (a fork, or `repo` itself), `head_repo_id` GitHub's immutable ID of it,
    `head_repo_kept` that the ID came from the response cache (`github.ops.confirmed`), so the name may have been given
    to a repository made anew since.

    | Step | Rule |
    |---|---|
    | two pull requests | rows of one number that contradict each other, or lie before and from a creation that |
    | | did not find it open, are never one pull request |
    | one after another | from the first row that proves the next one of a number, begun after the older one's last |
    | | proof, the older one is over (only the next one, as on develop); a row without an ID that names no |
    | | branch, or one both name, belongs to the one whose time it lies in |
    | outcome | a recorded merge or closing of a creation counts for the group of its creation, as on develop |
    | found again | the session's own pull request found again after a lost answer, a creation without `existing`, |
    | | opened it at its row, as on develop |
    | shared row | a row two pull requests may hold counts whole for each one that may be open then only where it |
    | | states a state (below); an adoption without IDs belongs only to the one whose time it lies in |
    | closing | a closing without an ID or a branch counts against every one that may be open then: each begun by |
    | | then that no newer one ended before it (rows that interleave tell no order), and a newer one not known |
    | | opened, after the older one's last proof; a reopening, or a read that states a state, without an ID or |
    | | a branch counts for the same ones |
    | over | over at or before `at`: never; nor a newer one not known opened whose older one was still proven at or |
    | | after `at` (it did not exist then) |
    | merged | merged at or before `at`: never, also after a later read that says open |
    | closed | its newest observed state at or before `at` is closed: never, unless reopened (below) |
    | reopened | closed at `at`, and the device itself opened it again later: counts as opened then |
    | open | a creation, a merge preparation or a read at or before `at` saw it open, or nothing is known by then |
    | equal ID | the write's ID (fresh or kept) is one of the candidate's: fits, also after a rename |
    | other fresh ID | the candidate names IDs, the write's fresh ID is none of them: never |
    | names | else, where the candidate names its repository: fits where the moved name is one of them, else never |
    | other kept ID | a kept ID none of the candidate's, and no name of its repository: never |
    | nothing to compare | no name, and no ID where the write names one: only for a write to `repo` itself, and only |
    | | while no candidate fits by an ID or a name |
    | order, open | first those that could be open at `at`: the newest row of the scope at or before `at`, then |
    | | the first row of the device after it that names it with the branch |
    | order, later | then those opened (or opened again) after `at`, by that moment alone: the first one |
    | order, equal | the lower number, then of one number the one that began first (`_spans`), never the ID of a row |

    "Opened it again": its own reopening (`github.update_issue` with `open`) after `at`; a read, which may come from the
    cache, a creation that found it open or a merge preparation proves it open, never since when. "Opened after": a
    creation that did not find it open, after `at`; it keeps the first push of a branch, made before its pull request
    is opened, with the pull request opened next. Identity only excludes, and a candidate known by nothing is only a
    fallback; no commit decides.
    Without `head_repo` identity decides nothing. Facts the store keeps already, two statements by index
    (`_CANDIDATES`, `_KNOWN`), three more for a number with more than `ENOUGH` reads, closings and merge preparations
    (`_reduced`: as many steps of the index as classes and stretches of time, however many rows; one more statement for
    each further `_BATCH` of them); no read of GitHub. The caller makes its transaction one snapshot (`snapshot`)."""
    found = await proof_of_branch(
        conn,
        task_id,
        repo,
        branch,
        at=at,
        others=others,
        head_repo=head_repo,
        head_repo_id=head_repo_id,
        head_repo_kept=head_repo_kept,
    )
    return None if found is None else found[0]


async def proof_of_branch(
    conn: AsyncConnection[Any],
    task_id: str,
    repo: str,
    branch: str,
    *,
    at: datetime,
    others: bool,
    head_repo: str | None = None,
    head_repo_id: int | None = None,
    head_repo_kept: bool = False,
) -> tuple[int, tuple[str, ...], tuple[bool, bool, float, float]] | None:
    """`pull_of_branch` with its proof: the number, the operations whose rows judged the pull request it names, so a
    test tells which pull request of a number used twice the rule meant, and its place among the candidates
    (`_judged`: whether it was opened after `at`, the time of the newest row of the scope that names it at or before
    `at`, the first row after it), the evidence of the scope the choice rests on."""
    values: dict[str, Any] = {"branch": branch, "repo": repo, "task": task_id}
    cur = await conn.execute(_CANDIDATES.format(scope=_OTHER_SCOPE if others else _OWN_SCOPE), values)
    numbers = sorted({str(row[0]) for row in await cur.fetchall() if row[0] is not None})
    if not numbers:
        return None
    cur = await conn.execute(_KNOWN, {**values, "numbers": numbers, "enough": ENOUGH + 1})
    rows = [_Known(*row) for row in await cur.fetchall()]
    counted = Counter(row.number for row in rows if row.kind in _SEEN_TYPES)
    heavy = [number for number in numbers if counted[number] > ENOUGH]
    if heavy:
        rows = [row for row in rows if row.kind not in _SEEN_TYPES or row.number not in heavy]
        rows += await _reduced(conn, values, heavy, rows, at)
    by_number: dict[str, list[_Known]] = {}
    for known in rows:
        by_number.setdefault(known.number, []).append(known)
    task = str(task_id)

    def in_scope(row_task: str) -> bool:
        return (row_task != task) if others else (row_task == task)

    head_id = None if head_repo_id is None else str(head_repo_id)
    own = head_repo is not None and head_repo.lower() == repo.lower()
    fitting: list[tuple[_Place, int, int, tuple[str, ...]]] = []
    unknown: list[tuple[_Place, int, int, tuple[str, ...]]] = []
    for number, rows in by_number.items():
        try:
            value = int(number)
        except ValueError:
            continue
        if value < 1:
            continue
        for turn, (pull, over, after) in enumerate(_pulls(rows)):  # of one number in the order they began (`_spans`)
            place = _judged(pull, (over, after), branch, at, in_scope)
            if place is None:
                continue
            fits = _fits(pull, head_repo, head_id, head_repo_kept, own)
            proof = tuple(sorted(row.id for row in pull))
            if fits is True:
                fitting.append((place, value, turn, proof))
            elif fits is None:
                unknown.append((place, value, turn, proof))
    chosen = fitting or unknown
    if not chosen:
        return None
    place, value, _turn, proof = min(chosen)
    return value, proof, place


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
    """Whether the session read the same pull request before (`contexts.involvement` registers the first read): a read
    of the same name and number that names no other ID of the head's repository and no other head branch where both
    name one (follow-up of #4532, finding C of the review of #4532: the new #1 of a repository made anew under the same
    name is another pull request than the old #1 the session read). Where the session read one with another ID or
    branch before, a read that does not name that fact may be one of that pull request, so it is no read of this one
    (follow-up of #4598): then only a read that names the same ID or branch is."""
    head = touch.result.get("head") if touch.type == "github.get_pull_request" else None
    branch = head.get("ref") if isinstance(head, dict) else None
    head_id = touch.result.get("head_repo_id")
    cur = await conn.execute(
        "WITH earlier AS MATERIALIZED (SELECT COALESCE(result->>'head_repo_id', '') AS head_id,"
        " CASE type WHEN 'github.get_pull_request' THEN COALESCE(result->'head'->>'ref', '') ELSE '' END AS branch"
        # the session's one task too: no index leads with the session, `operation_task` leads with the task
        " FROM runner.operation WHERE task_id = %(task)s AND session_id = %(session)s AND type = ANY(%(types)s)"
        " AND state = 'succeeded' AND lower(params->>'repo') = lower(%(repo)s)"
        " AND params->'number' = to_jsonb(%(number)s::bigint)"
        " AND (created_at, id) < (%(at)s, %(operation)s))"
        " SELECT 1 FROM earlier e WHERE (%(head_id)s::text IS NULL OR e.head_id = %(head_id)s::text OR (e.head_id = ''"
        " AND NOT EXISTS (SELECT 1 FROM earlier o WHERE o.head_id NOT IN ('', %(head_id)s::text))))"
        " AND (%(branch)s::text IS NULL OR e.branch = %(branch)s::text OR (e.branch = ''"
        " AND NOT EXISTS (SELECT 1 FROM earlier o WHERE o.branch NOT IN ('', %(branch)s::text)))) LIMIT 1",
        {
            "task": touch.task_id,
            "session": touch.session_id,
            "types": list(READ_TYPES),
            "repo": repo,
            "number": number,
            "head_id": None if not isinstance(head_id, int) or isinstance(head_id, bool) else str(head_id),
            "branch": branch if isinstance(branch, str) and branch else None,
            "at": touch.created_at,
            "operation": touch.operation_id,
        },
    )
    return await cur.fetchone() is not None


UNREPORTED_ROWS = 1000
"""The newest operations of a task `unreported` looks at: it bounds the read for a task of any age."""


async def unreported(conn: AsyncConnection[Any], task_id: str, repo: str, number: int, *, since: datetime) -> bool:
    """Whether a succeeded operation of the task on this device that names the pull request by its number (every one of
    `INVOLVEMENT_TYPES` but a push and a rebase, which name a branch) had not been registered at the hub at `since`: it
    has no registration yet, a `pending` one, or one that was `done` only after it. The hub then knew no link of the
    task by it, and a further read would not bring one sooner (a session's first read counts). One range of the index
    `operation_task`, at most `UNREPORTED_ROWS` rows, each with its registration by key; an older one is not seen."""
    cur = await conn.execute(
        "SELECT 1 FROM (SELECT id, type, state, org_id, params, result FROM runner.operation WHERE task_id = %(task)s"
        " ORDER BY created_at DESC LIMIT %(rows)s) o"
        " LEFT JOIN runner.context_pr_involvement i ON i.operation_id = o.id"
        " WHERE o.type = ANY(%(types)s) AND o.state = 'succeeded' AND o.org_id IS NOT NULL"
        f" AND lower(params->>'repo') = lower(%(repo)s) AND ({NUMBER_OF}) = %(number)s"
        " AND (i.operation_id IS NULL OR i.state = 'pending' OR (i.state = 'done' AND i.updated_at >= %(since)s))"
        " LIMIT 1",
        {
            "task": task_id,
            "rows": UNREPORTED_ROWS,
            "types": list(INVOLVEMENT_TYPES),
            "repo": repo,
            "number": str(number),
            "since": since,
        },
    )
    return await cur.fetchone() is not None


async def own_creation(conn: AsyncConnection[Any], operation_id: str) -> bool:
    """Whether the session of the operation created the pull request it found open itself (`OWN_CREATION`, CI-02 D-12):
    such an adoption is no involvement of its own, the creation's `created` row says it (`contexts.involvement`)."""
    cur = await conn.execute(f"SELECT 1 FROM runner.operation o WHERE o.id = %s AND {OWN_CREATION}", (operation_id,))
    return await cur.fetchone() is not None


async def still_adopted(conn: AsyncConnection[Any], operation_id: str) -> bool:
    """Whether the operation a round registered as adopted is an adoption still; False once
    `operations.creations.settle` made it its session's creation while the registration was on its way.
    The row's share lock, held until the caller's transaction stored the registration's state, orders the two: `settle`
    then finds that state and makes it due again, or this read finds what it decided."""
    cur = await conn.execute(
        f"SELECT {ADOPTED} FROM runner.operation o WHERE o.id = %s FOR SHARE OF o", (operation_id,)
    )
    row = await cur.fetchone()
    return row is None or bool(row[0])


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
