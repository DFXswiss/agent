"""The next attempt after the owner connected model access (ADR-079 section 4, rule E-05).

A main session whose start finds no model access fails at once with `model_access_unavailable`, that of a task pinned
to a combination with `combination_unavailable` and the detail `credential` (05-runner.md section 10.1): the missing
precondition is detected immediately. The task's chat shows its owner a card that starts the connection of the
subscription. Once the owner stores a model credential of either agent program (`model_kinds.MODEL_KINDS`,
`PUT /v1/me/credentials/{kind}`), the hub creates the next attempt of every open task of that owner whose newest main
session failed because it had no access the stored kind gives (`model_kinds.serving`: the pinned kind, else what the
owner's preference walks), with prompts pending: a new main session whose first
transition `requested` carries `model_access_unavailable` and takes over the undelivered prompts
(`agent_hub.sessions.prompts`), exactly as the attempt after a refusal for lack of capacity (`agent_hub.sessions.retry`,
whose rules decide: newest main session of an open task, not stopped by the user, prompts pending). The task continues
by itself; nobody repeats the instruction. A task whose program the hub chose while nobody had an access is continued by
a login of either program, and the hub chooses its program again before the attempt (`agent_hub.sessions.rechoice`), on
the scheduler's worker and never in the request of the write.

- `after_credential(connection, owner, kind, now, effects)` runs in the transaction that stores the credential (the
  credential row is no lock of the tasks area; the tasks are locked one by one, oldest failure first). It creates each
  attempt waiting, its task `scheduling` without a reason, and leaves its placement to the scheduler's worker right
  after the answer (`agent_hub.scheduler.core.after_answer`, ADR-2431): the worker places it by the rule of every
  waiting session (`agent_hub.scheduler.reschedule`), so the request makes no placement however many tasks it
  continues. It locks at most `IN_REQUEST` tasks and reads at most `RETRY_BATCH + 1`, so the request's cost does not
  grow with the owner's failed tasks. When a further task its kind serves waits, it marks the write in its own
  transaction (`hub.model_retry_due`, hub migration `20261224160512_model_retry_due`: the owner, the write's time; the
  kind it stored since `20261227164632_model_retry_kinds`) and signals `core.RETRY_SIGNAL`; the
  worker creates the rest right after the answer (`continue_later`, one task per transaction, the same rules; a task
  whose attempt fails is logged and passed over), at most `RETRY_BATCH` tasks per pass from the mark's cursor and the
  owner queued again while more remain; a task whose attempt raises is remembered on the mark and retried alone
  after a growing back-off, at most `MAX_RETRIES` times per write. A write that leaves nothing marks an open row of the
  owner done.
- `after_org_credential(connection, org, kind, now, effects)` runs in the transaction that stores a login of an
  organization's own subscription, or a use or a transfer that releases it further: the hosted orchestrators of its
  members run on those (`model_kinds.pooled`), so it marks every active member who has one that failed for want of an
  access and creates no attempt itself; the worker continues them right after the answer as the rest of a member's own
  write. The mark names the kind as the organization's (`ORG_KIND`), so the login continues no other task of the
  member.
- `after_own_record(connection, owner, kind, now, effects)` runs in the transaction that stores a login in a person's
  own record by its ID, or a use or a transfer that releases it further: it marks the owner while one of the owner's
  tasks failed for want of an access and creates no attempt itself; the worker continues those the record serves by
  its use (`model_kinds.released`).
- `catch_up(context)`, run by the job `scheduler.reschedule` every 15 s, makes that rest durable: the worker's queue
  lives in memory, so a hub process that ends before it ran, or a task that failed there, would leave the task
  `failed`. The job reads at most `CATCH_UP_BATCH` open marks and continues each owner as the worker does. Only a
  credential write that left tasks writes a mark: a key rotation, a device's renewal of a stored login, a transfer
  after which a subscription serves nobody new or the re-seal of an org's key moves the credential's `updated_at` but
  writes none, so none of them continues a task that already waits.
- The worker and the job mark a row done once no task remains after its cursor, no task it remembers as raised waits
  for a retry and no write came during their pass (`writes`); the row is never deleted (KONZEPT E-66).
- All take the advisory lock of the owner (`lock_owner`) behind the audit lock and before any task lock, so
  a credential written in the same moment as the failure is seen by one of them.
- `planned(connection, task, session_id, reason, now)` runs in the transaction that stores the failure: a credential
  that serves the session, stored after the failed session was created (it arrived while the start ran) gets its
  attempt at once; otherwise the next credential write creates it. Every change of the record's `updated_at` counts
  here, a renewal or a rotation as well: the failed start may not have read it. Only a record its owner logged out of
  never counts, here and on the worker (`records.LOGGED_IN`): a logout leaves the task waiting whether it comes before
  or after the failure, and what is written into the record then brings no login. So every stored credential leads to at
  most one attempt per task: an attempt that fails again for the same reason (the device could not open the credential
  yet) waits for the next write.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import wait_audit_lock
from agent_hub.db.pool import transaction
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.scheduler.core import RETRY_SIGNAL
from agent_hub.sessions import model_kinds, prompts, rechoice, retry
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.subscription_kinds import SUBSCRIPTION_KINDS

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions.model_retry")
REASON = prompts.MODEL_RETRY_REASON
"""The reason of the attempt's first transition `requested`, for a task of either agent program."""

_TASK_WITHOUT_ACCESS = (
    " t.state = 'failed' AND t.state_reason IN ('model_access_unavailable', 'combination_unavailable')"
)
"""A task `t` in the partial index `task_access_failed`, as constants."""
_WITHOUT_ACCESS = (
    _TASK_WITHOUT_ACCESS
    + " AND s.state = 'failed' AND s.state_reason IN ('model_access_unavailable', 'combination_unavailable')"
)
"""A failed task `t` whose newest main session `s` failed for a reason of `model_kinds.REASONS`, as constants."""
_FAILED = (
    " FROM hub.task t CROSS JOIN LATERAL (SELECT id, state, state_reason, created_at FROM hub.session"
    " WHERE task_id = t.id AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1) s"
    " WHERE t.owner_id = %s AND" + _WITHOUT_ACCESS
)
FAILED_SQL = "SELECT t.id, s.id, " + model_kinds.FACTS + _FAILED + " ORDER BY t.state_at, t.id LIMIT %s"
"""The owner's tasks whose newest main session failed for want of an access, oldest failure first, at most the limit:
the credential write reads `RETRY_BATCH + 1` of them. It names the state and the reasons as constants, so even a
prepared statement's generic plan takes them in order from the partial index `task_access_failed` (hub migration
`20261227164633_task_access_failed`) and stops at the limit, whatever the owner's other tasks. Which credential kinds
serve a task is a column (`model_kinds.FACTS`), never a condition, so a task another kind serves counts to the limit
and no read goes past it."""
DUE_SQL = (
    "SELECT t.id, s.id, t.state_at, s.created_at, " + model_kinds.FACTS + _FAILED + " AND (t.state_at, t.id) >"
    " ((SELECT m.after_at FROM hub.model_retry_due m WHERE m.owner_id = %s),"
    " (SELECT m.after_id FROM hub.model_retry_due m WHERE m.owner_id = %s)) ORDER BY t.state_at, t.id LIMIT %s"
)
"""The owner's tasks waiting for model access after the cursor of the owner's mark (`after_at`, `after_id`: the last
task a pass of the mark handled; the start until then), oldest failure first, at most the limit (`RETRY_BATCH + 1`),
from the same index: the cursor is read by the statement itself (its start is 1970-01-01 UTC and the zero UUID, older
than every task) and the row comparison is the index's own order, so the read starts at the cursor and stops at the
limit, however many tasks of the owner wait or were refused before it. Each row names its newest main session's
creation time and what decides which credential kinds serve it: a task no marked write serves (another kind, or a
session created after the write: an attempt that failed again for the same reason) waits for the next write; the pass
passes over it (`_due`) instead of the read filtering it, so no read goes through more rows than its limit."""


OWNER_LOCK = 742180110
"""Namespace of the advisory lock per owner (next to the hub's locks 742180100-742180102)."""


def lock_owner(connection: Connection, owner: UUID) -> None:
    """Serialise a credential write and a model-access failure of one owner (taken before any task lock), so that one
    of the two always sees the other committed: no attempt is lost when both happen at the same moment.

    The global audit lock comes first: every caller takes it next with the task's row, and a part of an outbox push
    holds it already when a session's failure asks for the owner (`agent_hub.outbox.process`, rule 2a). Waiting for it
    behind the owner's lock would close a circle with that part."""
    wait_audit_lock(connection)
    _lock_mark(connection, owner)


def _lock_mark(connection: Connection, owner: UUID) -> None:
    """The owner's lock alone, for a transaction that writes only the owner's mark and takes no other lock."""
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(%s, pg_catalog.hashtext(%s::text))", (OWNER_LOCK, str(owner))
    )


def _credential_after(connection: Connection, owner: UUID, kinds: frozenset[str], session_id: UUID) -> bool:
    """The owner stored a credential of `kinds` that serves the owner's sessions after the session was created."""
    found = connection.execute(
        f"SELECT 1 FROM hub.credential c WHERE c.owner_id = %s AND c.kind = ANY(%s) AND {model_kinds.SERVES}"
        " AND c.updated_at > (SELECT s.created_at FROM hub.session s WHERE s.id = %s) LIMIT 1",
        (owner, sorted(kinds), session_id),
    ).fetchone()
    return found is not None


def _arrived(connection: Connection, task: TaskRow, session_id: UUID, kinds: frozenset[str]) -> bool:
    """A credential of `kinds` that serves the session was stored after it was created: the owner's own access or a
    subscription released to the task's organization (`model_kinds.released`)."""
    if not kinds:
        return False
    waiting = model_kinds.Waiting(task.org_id, task.owner_id, kinds)
    return _credential_after(connection, task.owner_id, kinds, session_id) or bool(
        model_kinds.released(connection, {session_id: waiting}, since_start=True)
    )


def planned(
    connection: Connection, task: TaskRow, session_id: UUID, reason: str, now: datetime
) -> retry.Attempt | None:
    """The attempt (its creation time and the author of the first prompt it takes over) after `session_id` of the
    locked task failed with `reason` for want of an access, None when no credential that serves the session
    (`model_kinds.serving`; the owner's own access or a subscription released to the task's organization, for a hosted
    orchestrator one of the organization that serves it, `model_kinds.pooled`, or an own access of a program that a
    device without such an organization runs, `model_kinds.own_kinds`; never an own API key the choice leaves out,
    `rechoice.takes`) arrived after it was created or the capacity rules give none."""
    facts = model_kinds.facts_of(connection, session_id, reason)
    pool = model_kinds.pooled(connection, {session_id: facts}, since_start=True).get(session_id)
    arrived = pool is not None and pool.counts
    if not arrived:
        own = model_kinds.own_kinds(facts, pool)
        kinds = rechoice.takes(connection, {session_id: (task, facts, own)}, now)[session_id]
        arrived = _arrived(connection, task, session_id, kinds)
    return retry.planned(connection, task, session_id, now) if arrived else None


IN_REQUEST = 2
"""The most tasks the credential write itself locks and continues (`after_credential`, ADR-2431): each attempt,
its session, first transition, audit and the routing of its prompts, is created in the request, so the write's cost
grew with the owner's failed tasks even with every placement after the answer; the write marks the rest
(`hub.model_retry_due`), signals it (`core.RETRY_SIGNAL`) and the scheduler's worker creates them right after the
answer (`continue_later`). Five until #3004: each costs about 37 statements in the request, and a write with five took
up to 102.6 ms at the hub (V48)."""

_CLOSED = "'{}'::jsonb"
"""The kinds of a mark that is done, so a mark an earlier hub opens again names no outdated kind."""
_FIRST_AT = ", ".join(f"'{kind}', hub.model_retry_due.written_at" for kind in model_kinds.FIRST_KINDS)
_NAMED = (
    "EXISTS (SELECT 1 FROM pg_catalog.jsonb_each_text(hub.model_retry_due.kinds) k(kind, at)"
    " WHERE k.at::timestamptz = hub.model_retry_due.written_at)"
)
_MARKS = (
    " ON CONFLICT (owner_id) DO UPDATE"
    " SET written_at = GREATEST(hub.model_retry_due.written_at, EXCLUDED.written_at), done_at = NULL,"
    " kinds = CASE WHEN hub.model_retry_due.done_at IS NOT NULL THEN '{}'::jsonb"
    f" WHEN {_NAMED} THEN hub.model_retry_due.kinds"
    f" ELSE hub.model_retry_due.kinds || pg_catalog.jsonb_build_object({_FIRST_AT}) END"
    " || (SELECT pg_catalog.jsonb_object_agg(k.kind, GREATEST(hub.model_retry_due.written_at, EXCLUDED.written_at))"
    " FROM pg_catalog.jsonb_object_keys(EXCLUDED.kinds) k(kind)),"
    " writes = hub.model_retry_due.writes + 1, after_at = DEFAULT, after_id = DEFAULT, raised_ids = DEFAULT,"
    " failures = DEFAULT, due_at = DEFAULT"
)
MARK_SQL = (
    "INSERT INTO hub.model_retry_due (owner_id, written_at, kinds)"
    " VALUES (%s, %s, pg_catalog.jsonb_build_object(%s::text, %s::timestamptz))" + _MARKS
)
"""The mark of a credential write that left tasks (`after_credential`; owner, time, kind, time): the newest write's
time, open, one more write, its cursor at the start, no task that raised, no retry and no back-off. `kinds` names each
kind written since the mark opened with its time, so the write of one agent program's credential neither continues a
task of the other nor ends what the other's write left.

The newest write's kind always carries the mark's own `written_at`. A hub from before the column moves `written_at` and
leaves `kinds` as they are, so a `written_at` that is the time of no kind (`_NAMED`) is such a hub's write, which
stored a credential of the first program: its kinds join an open mark at that time before this write's (`_written`
reads such a mark alike)."""
ORG_KIND = "org:"
"""Before a kind in the `kinds` of a mark: the login was one of an organization's own subscription, which serves only
the hosted orchestrators of its members (`after_org_credential`)."""
ORG_MARK_SQL = (
    "INSERT INTO hub.model_retry_due (owner_id, written_at, kinds)"
    " SELECT m.principal_id, %(now)s::timestamptz, pg_catalog.jsonb_build_object(%(kind)s::text, %(now)s::timestamptz)"
    " FROM hub.org_member m WHERE m.org_id = %(org)s AND m.kind = 'user' AND m.removed_seq IS NULL"
    " AND EXISTS (SELECT 1 FROM hub.task t WHERE t.owner_id = m.principal_id AND"
    + _TASK_WITHOUT_ACCESS
    + f" AND t.agent_profile->>'name' = '{ORCHESTRATOR}') ORDER BY m.principal_id"
    + _MARKS
    + " RETURNING owner_id"
)
"""The marks of a login of the organization's own subscription, each as `MARK_SQL`: one for every active member with a
hosted orchestrator that failed for want of an access, in the order of the members, so two writes take the rows alike.
It reads a member's failed tasks alone (`task_access_failed`)."""
OWN_MARK_SQL = (
    "INSERT INTO hub.model_retry_due (owner_id, written_at, kinds)"
    " SELECT %(owner)s::uuid, %(now)s::timestamptz, pg_catalog.jsonb_build_object(%(kind)s::text, %(now)s::timestamptz)"
    " WHERE EXISTS (SELECT 1 FROM hub.task t WHERE t.owner_id = %(owner)s::uuid AND"
    + _TASK_WITHOUT_ACCESS
    + ")"
    + _MARKS
    + " RETURNING owner_id"
)
"""The mark of a login in a person's record by its ID (`after_own_record`), as `MARK_SQL`: none while no task of the
owner failed for want of an access (`task_access_failed`)."""
DONE_SQL = f"UPDATE hub.model_retry_due SET done_at = %s, kinds = {_CLOSED} WHERE owner_id = %s AND done_at IS NULL"
"""A credential write that left nothing continued every task an open mark of its owner named; its kinds go
(`_CLOSED`)."""
OPEN_SQL = (
    "SELECT written_at, writes, raised_ids, failures, due_at, kinds FROM hub.model_retry_due"
    " WHERE owner_id = %s AND done_at IS NULL"
)
_UNION = "ARRAY(SELECT DISTINCT x FROM pg_catalog.unnest(raised_ids || %(raised)s::uuid[]) x ORDER BY x)"
_DRAINED = f"%(drained)s AND pg_catalog.cardinality({_UNION}) = 0"
_FORWARD = "(after_at, after_id) < (%(at)s::timestamptz, %(id)s::uuid)"
WALKED_SQL = (
    "UPDATE hub.model_retry_due SET"
    f" after_at = CASE WHEN {_FORWARD} THEN %(at)s::timestamptz ELSE after_at END,"
    f" after_id = CASE WHEN {_FORWARD} THEN %(id)s::uuid ELSE after_id END,"
    f" raised_ids = {_UNION},"
    f" done_at = CASE WHEN {_DRAINED} THEN %(now)s::timestamptz END,"
    f" kinds = CASE WHEN {_DRAINED} THEN {_CLOSED} ELSE kinds END,"
    f" due_at = CASE WHEN pg_catalog.cardinality({_UNION}) > 0"
    f" AND (%(drained)s OR pg_catalog.cardinality({_UNION}) >= %(full)s) THEN %(due)s::timestamptz END"
    " WHERE owner_id = %(owner)s AND done_at IS NULL AND writes = %(writes)s RETURNING done_at, due_at"
)
"""A walking pass handled its batch (`continue_later`), under the owner's lock and only while no write came during it
(`writes`; a write reset the mark itself): the cursor moves past the last task read, and only forward, so a pass of
the job and one of the worker that overlap never move it back (hint 2 of Review 1 at 8c3b007); the tasks whose attempt
raised join `raised_ids`. When no task remains after the cursor (`drained`) the mark is done if none raised (and its
kinds go, `_CLOSED`), or waits for its back-off (`due_at`) with its cursor where it is; it waits as well when
`raised_ids` reached `RAISED_MAX`, so a failure of every attempt stops the walk. It names the mark's `done_at` and
`due_at` after the pass, or no row."""
RAISED_SQL = (
    "SELECT t.id, s.id, s.created_at, "
    + model_kinds.FACTS
    + " FROM pg_catalog.unnest(%s::uuid[]) r(id) CROSS JOIN LATERAL"
    " (SELECT k.id, k.owner_id, k.state, k.state_reason FROM hub.task k WHERE k.id = r.id OFFSET 0) t"
    " CROSS JOIN LATERAL (SELECT id, state, state_reason, created_at FROM hub.session"
    " WHERE task_id = t.id AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1) s"
    " WHERE t.owner_id = %s AND" + _WITHOUT_ACCESS + " ORDER BY t.id"
)
"""The tasks of the mark's `raised_ids` that still wait for model access, by their primary key: a retry reads only the
tasks that raised, never the owner's others. The task is a lateral subquery that `OFFSET 0` keeps from being pulled
up (as `contexts.watch._LAST_AUDITED`), so the owner's conditions stay a filter of each row read by its key and no plan
reads the owner's failed tasks through `task_access_failed` instead."""
RETRIED_SQL = (
    "UPDATE hub.model_retry_due SET raised_ids = ARRAY(SELECT DISTINCT x FROM pg_catalog.unnest(raised_ids) x"
    " WHERE x <> ALL(%(taken)s::uuid[]) OR x = ANY(%(keep)s::uuid[]) ORDER BY x), failures = %(failures)s,"
    " due_at = %(due)s::timestamptz WHERE owner_id = %(owner)s AND done_at IS NULL AND writes = %(writes)s"
)
"""A retry of the tasks that raised (`continue_later`): those it took leave `raised_ids` except the ones that raised
again (`keep`), with the retries that raised again (`failures`) and the next back-off; a task that joined meanwhile
stays. Nothing changes when a write came during the retry."""
RETRY_BATCH = 20
"""The most tasks one pass of the worker or the job continues for an owner (`continue_later`), as `CATCH_UP_BATCH` and
`agent_hub.sessions.jobs.BATCH`: a pass reads at most `RETRY_BATCH + 1` of the owner's due tasks from the mark's
cursor, so neither its read nor its statements grow with the owner's due or refused tasks, and the scheduler's thread
for work that writes audit rows runs what was queued there meanwhile before the owner's next pass; the placements have
a thread of their own (`agent_hub.scheduler.signals`, ADR-2964)."""
RAISED_MAX = 20
"""The most tasks that raised a mark collects before its walk stops and waits for its back-off: a retry reads and
continues at most these (and the few an overlapping pass added), however many of the owner's attempts fail."""
RETRY_BACKOFF = timedelta(seconds=60)
"""The wait before the first retry of the tasks that raised; it doubles with every retry that raised again, so a task
whose attempt keeps raising costs no pass in between (the job reads the mark and passes it by)."""
MAX_RETRIES = 3
"""The retries of a task whose attempt keeps raising per credential write: after the third it is given up (logged
`model_retry_gave_up`) and waits for the owner's next write, which resets the mark."""


def _written(mark: tuple[Any, ...]) -> dict[str, datetime]:
    """The credential kinds a row of `OPEN_SQL` stands for, each with the time of its newest write. A mark whose
    `written_at` is the time of none of them was last written by a hub from before the column, which marked the first
    program's kinds only (`MARK_SQL`)."""
    written = {kind: datetime.fromisoformat(at) for kind, at in mark[5].items()}
    if mark[0] not in written.values():
        written.update(dict.fromkeys(model_kinds.FIRST_KINDS, mark[0]))
    return written


def _due(facts: dict[str, Any], created: datetime, written: dict[str, datetime]) -> frozenset[str]:
    """The kinds of the marked writes that may continue the task's newest main session (`model_kinds.accepted`), which
    was created before them; those of an organization (`ORG_KIND`) only for a hosted orchestrator."""
    kinds = model_kinds.accepted(facts)
    if facts.get("hosted"):
        kinds |= {ORG_KIND + kind for kind in kinds & SUBSCRIPTION_KINDS}
    return frozenset(kind for kind in kinds if kind in written and created < written[kind])


def _takes(facts: dict[str, Any], kinds: frozenset[str], pool: model_kinds.Served | None) -> bool:
    """A login of `kinds` (of `_due`) serves the session: `pool` is what `model_kinds.pooled` says of a hosted
    orchestrator an organization serves - a subscription of that organization stored after the session was created
    counts, and its owner's own login only where a device uses one of its kind, so no other starts a useless attempt -;
    for every other session (None) a kind of `model_kinds.serving`, read from `facts` alone, never a login of an
    organization."""
    return (pool is not None and pool.counts) or not kinds.isdisjoint(model_kinds.own_kinds(facts, pool))


def _served(
    connection: Connection,
    task: TaskRow,
    now: datetime,
    *,
    session_id: UUID,
    facts: dict[str, Any],
    kinds: frozenset[str],
) -> bool:
    """A login of `kinds` (of `_due`) serves the one session still, judged after the write's answer: as `_takes`, with
    its own read of `model_kinds.pooled`, and an own login only while a credential of those kinds is stored (`_arrived`)
    - its owner may have removed the login since the mark - and the next attempt takes it (`rechoice.takes`)."""
    pool = model_kinds.pooled(connection, {session_id: facts}, since_start=True).get(session_id)
    if pool is not None and pool.counts:
        return True
    own = model_kinds.own_kinds(facts, pool) & kinds
    taken = rechoice.takes(connection, {session_id: (task, facts, own)}, now)[session_id]
    return _arrived(connection, task, session_id, taken)


def _continue(
    connection: Connection, owner: UUID, kind: str, now: datetime, effects: Effects
) -> tuple[int, bool, bool]:
    """Of the `IN_REQUEST` oldest failures of the owner's tasks waiting for model access lock those `kind` serves and
    create their attempts, except those of tasks whose program the hub chooses again; their number, whether a further
    task may wait for `kind` (one it serves is among the rest of the `RETRY_BATCH + 1` read, or more wait than were
    read), and whether another login serves one of those read: one of another kind, or for a hosted orchestrator `kind`
    does not serve one of its organization. The hosted orchestrators of the rest are judged only when nothing else there
    leaves a mark already."""
    lock_owner(connection, owner)
    started = 0
    found = connection.execute(FAILED_SQL, (owner, RETRY_BATCH + 1)).fetchall()
    served = [kind in model_kinds.accepted(facts) for _task, _session, facts in found]
    # a task whose program the hub chooses again (`agent_hub.sessions.rechoice`) is the worker's: the choice reads every
    # access of both programs, and the request makes none
    here = [place < IN_REQUEST and not facts.get("open") for place, (_task, _session, facts) in enumerate(found)]
    fitting = [(row, now_here) for row, fits, now_here in zip(found, served, here, strict=True) if fits]
    asked = [row for row, now_here in fitting if now_here]
    rest = [row for row, now_here in fitting if not now_here]
    more = len(found) > RETRY_BATCH or any(not facts.get("hosted") for _task, _session, facts in rest)
    judged = asked if more else asked + rest
    pool = model_kinds.pooled(connection, {session: facts for _task, session, facts in judged}, since_start=True)
    refused = False
    if not more:
        taken = [_takes(facts, frozenset({kind}), pool.get(session)) for _task, session, facts in rest]
        more, refused = any(taken), not all(taken)
    for task_id, session_id, facts in asked:
        if not _takes(facts, frozenset({kind}), pool.get(session_id)):
            refused = True
            continue
        task = cast(TaskRow, lock_task(connection, task_id))
        due = retry.planned(connection, task, session_id, now)
        if due is None:
            continue
        # ADR-2431: created waiting and placed by the scheduler's worker right after the answer, so a write that
        # continues many tasks makes no placement inside its request (20 attempts took about 250 ms there, #2397)
        retry.start(connection, task, due, effects, REASON, later=True)
        started += 1
    return started, more, refused or not all(served)


def after_credential(connection: Connection, owner: UUID, kind: str, now: datetime, effects: Effects) -> int:
    """Create the attempts of the owner's tasks waiting for the access `kind` gives after it stored `kind`, of at most
    `IN_REQUEST` tasks; when a further task may wait for `kind`, mark the write (`hub.model_retry_due`) in this
    transaction and leave the rest to the scheduler's worker right after the answer (`core.RETRY_SIGNAL`,
    `continue_later`), otherwise mark an open row of the owner done - unless a task waits for another login, which that
    row may name: its own pass closes it. So a login none of the tasks read waits for leaves no mark: a hub from before
    `kinds` reads only the time of a mark and would try every task on it. The number created here."""
    if kind not in model_kinds.MODEL_KINDS:
        return 0
    started, more, other = _continue(connection, owner, kind, now, effects)
    if more:
        connection.execute(MARK_SQL, (owner, now, kind, now))
        effects.signal(RETRY_SIGNAL, owner_id=owner)
    elif not other:
        connection.execute(DONE_SQL, (now, owner))
    return started


def after_org_credential(connection: Connection, org: UUID, kind: str, now: datetime, effects: Effects) -> None:
    """Continue the hosted orchestrators of the organization's members that wait for an access, after a login of the
    organization's own subscription of `kind` (either agent program) was stored: mark each such member in this
    transaction (`ORG_MARK_SQL`, one statement however many tasks wait) and leave the attempts to the scheduler's worker
    right after the answer (`continue_later`). The caller appended the write's audit row before, so it holds the global
    audit lock, which a failing session takes before it decides about its attempt (`planned`): one of the two sees the
    other committed."""
    if kind not in SUBSCRIPTION_KINDS:
        return
    marked = connection.execute(ORG_MARK_SQL, {"org": org, "kind": ORG_KIND + kind, "now": now}).fetchall()
    for (owner,) in marked:
        effects.signal(RETRY_SIGNAL, owner_id=owner)


def after_own_record(connection: Connection, owner: UUID, kind: str, now: datetime, effects: Effects) -> None:
    """Continue the owner's tasks that wait for an access, after a login of the owner's own subscription of `kind` was
    stored in a record by its ID, by a client or a device, which serves whom its use names: mark the owner in this
    transaction (`OWN_MARK_SQL`, one statement however many tasks wait) and leave the attempts to the scheduler's
    worker right after the answer (`continue_later`), which judges for each task whether the record serves it
    (`_served`: one released to nobody starts nothing). The audit row was appended before, as for
    `after_org_credential`."""
    if kind not in SUBSCRIPTION_KINDS:
        return
    if connection.execute(OWN_MARK_SQL, {"owner": owner, "kind": kind, "now": now}).fetchone() is not None:
        effects.signal(RETRY_SIGNAL, owner_id=owner)


def _attempt(
    context: Any, owner: UUID, task_id: UUID, session_id: UUID, serves: Callable[[Connection, TaskRow, datetime], bool]
) -> int | None:
    """The attempt after `session_id` of the task in a transaction of its own under the owner's lock, then the task's
    lock, when a marked login serves the session (`serves`: `_served`) and by the rules of `retry.planned` (still the
    task's newest main session, not stopped by a person, prompts pending), so a task another path continued meanwhile
    gets none; its effects go out after the commit (its `core.WAITING_SIGNAL` queues the placement). 1 when it was
    created, 0 when the rules refuse it; a failure is logged and gives None, so one task never stops the others
    (ADR-2431)."""
    effects = Effects()
    try:
        with transaction(context.pool) as connection:
            lock_owner(connection, owner)
            task = cast(TaskRow, lock_task(connection, task_id))
            # after the locks: which devices are online decides what serves, and a heartbeat may expire during the batch
            now = context.clock()
            due = retry.planned(connection, task, session_id, now) if serves(connection, task, now) else None
            if due is not None:
                retry.start(connection, task, due, effects, REASON, later=True)
        effects.flush()
    except Exception:
        LOG.error("model_retry_failed owner_id=%s task_id=%s", owner, task_id, exc_info=True)
        return None
    return int(due is not None)


def _again(owner: UUID) -> None:
    """Queue the owner's next pass on the scheduler's worker (`core.RETRY_SIGNAL`), after the work queued meanwhile."""
    effects = Effects()
    effects.signal(RETRY_SIGNAL, owner_id=owner)
    effects.flush()


def _walk(context: Any, owner: UUID, written: dict[str, datetime], writes: int, found: list[Any]) -> int:
    """One walking pass over the due tasks read from the mark's cursor (`continue_later`); the number created."""
    batch = found[:RETRY_BATCH]
    # a task of another kind, and an attempt created after the marked write that failed again, wait for the next write
    # (module docstring)
    results = [
        (task, _attempt(context, owner, task, session, partial(_served, session_id=session, facts=facts, kinds=kinds)))
        for task, session, _at, created, facts in batch
        if (kinds := _due(facts, created, written))
    ]
    more = len(found) > RETRY_BATCH
    last_id, _session, last_at, _created, _facts = batch[-1] if batch else (None,) * 5
    with transaction(context.pool) as connection:
        _lock_mark(connection, owner)
        now = context.clock()
        row = connection.execute(
            WALKED_SQL,
            {
                "at": last_at,
                "id": last_id,
                "raised": [task for task, result in results if result is None],
                "drained": not more,
                "now": now,
                "full": RAISED_MAX,
                "due": now + RETRY_BACKOFF,
                "owner": owner,
                "writes": writes,
            },
        ).fetchone()
    if more and row is not None and row == (None, None):
        _again(owner)
    return sum(result or 0 for _task, result in results)


def _retry(context: Any, owner: UUID, mark: tuple[Any, ...], found: list[Any]) -> int:
    """One retry of only the tasks whose attempt raised (`continue_later`), never a new walk over the owner's others;
    the number created."""
    _at, writes, taken, failures, *_rest = mark
    written = _written(mark)
    results = [
        (task, _attempt(context, owner, task, session, partial(_served, session_id=session, facts=facts, kinds=kinds)))
        for task, session, created, facts in found
        if (kinds := _due(facts, created, written))
    ]
    still = [task for task, result in results if result is None]
    rounds = int(failures) + 1
    due: datetime | None = None
    keep: list[Any] = []
    if still and rounds >= MAX_RETRIES:
        # the cap per credential write: the next write resets the mark and tries them again
        LOG.error("model_retry_gave_up owner_id=%s task_ids=%s", owner, ",".join(str(task) for task in still))
        rounds = 0
    elif still:
        keep, due = still, context.clock() + RETRY_BACKOFF * 2**rounds
    else:
        rounds = 0
    with transaction(context.pool) as connection:
        _lock_mark(connection, owner)
        updated = connection.execute(
            RETRIED_SQL,
            {"taken": list(taken), "keep": keep, "failures": rounds, "due": due, "owner": owner, "writes": writes},
        ).rowcount
    if updated and due is None:
        _again(owner)  # the walk goes on from the cursor, or finds nothing after it and closes the mark
    return sum(result or 0 for _task, result in results)


def continue_later(context: Any, owner: UUID) -> int:
    """One bounded pass over the attempts a credential write left for after its answer (`after_credential`), when the
    owner's mark is open and not waiting for its back-off (`due_at`; such a mark costs this one read):

    - a walk: at most `RETRY_BATCH` of the owner's tasks waiting for model access after the mark's cursor (`DUE_SQL`),
      each that a marked write serves (`_due`) continued in a transaction of its own (`_attempt`),
      so no transaction holds the tasks of many attempts and a task whose attempt fails is logged and passed over. Under
      the owner's lock, and only while no write came meanwhile (`writes`): the cursor moves forward past the last task
      read, the tasks that raised join `raised_ids`, and while more remain the owner is signalled again
      (`core.RETRY_SIGNAL`), so the scheduler's worker runs the next pass after the work queued meanwhile. When none
      remains the mark is done if no task raised; otherwise, or once `RAISED_MAX` tasks raised, it waits `RETRY_BACKOFF`
      with its cursor where it is (`WALKED_SQL`).
    - a retry, once the back-off is over: only the tasks that raised (`RAISED_SQL`, by their keys); those that raise
      again wait twice as long, up to `MAX_RETRIES` retries per write, then they are given up until the next write; the
      walk then goes on from the cursor (`RETRIED_SQL`).

    So a task whose attempt keeps raising costs at most `1 + MAX_RETRIES` attempts per write and never a new walk over
    the owner's other tasks (defect of Review 1 at 8c3b007). A hub process that ended before this ran leaves the mark
    open for the job's `catch_up`. The number created."""
    now = context.clock()
    with transaction(context.pool) as connection:
        mark = connection.execute(OPEN_SQL, (owner,)).fetchone()
        if mark is None or (mark[4] is not None and mark[4] > now):
            return 0
        if mark[4] is not None:
            found = connection.execute(RAISED_SQL, (list(mark[2]), owner)).fetchall()
        else:
            found = connection.execute(DUE_SQL, (owner, owner, owner, RETRY_BATCH + 1)).fetchall()
    if mark[4] is not None:
        return _retry(context, owner, tuple(mark), found)
    return _walk(context, owner, _written(tuple(mark)), mark[1], found)


CATCH_UP_BATCH = 20
"""The most open marks one pass of `catch_up` reads, so its read is bounded by the batch, not by the history."""
CATCH_UP_SQL = (
    "SELECT owner_id FROM hub.model_retry_due WHERE done_at IS NULL AND owner_id > %s ORDER BY owner_id LIMIT %s"
)
"""The next open marks after the cursor (`catch_up`), from the partial index `model_retry_due_open` (hub migration
`20261224160512_model_retry_due`): done marks are not in it, so the read does not grow with the platform's history."""
_FIRST = UUID(int=0)


class _Cursor:
    """The last owner of the newest full pass of `catch_up` in this process."""

    last: UUID = _FIRST


def catch_up(context: Any) -> int:
    """The attempts no path created (ADR-2431): a credential write leaves the tasks beyond `IN_REQUEST` to the
    scheduler's worker (`continue_later`), which holds them only in memory - a hub process that ends before it ran (a
    release), or a task whose attempt failed there, leaves its task `failed`. The write's mark (`hub.model_retry_due`)
    keeps them: each pass reads at most `CATCH_UP_BATCH` open marks after the cursor, in the order of their owners (the
    cursor lives in the process; after the last mark it begins again, as `sessions.jobs.route_starts_pass`), so an
    owner whose task keeps failing never keeps the others waiting (its mark waits for its back-off and costs one read
    of `continue_later`), and runs one pass of each owner as the worker does
    (`continue_later`: at most `RETRY_BATCH` tasks from the mark's cursor; while more remain it queues the owner on the
    worker, and the job's next run continues it as well). Nothing else starts an attempt here: a credential whose
    `updated_at` moved without a write that left tasks (a key rotation, a transfer after which a subscription serves
    nobody new, the re-seal of an org's key) wrote no mark. Run by the job `scheduler.reschedule` every 15 s. The
    number created."""
    with transaction(context.pool) as connection:
        found = connection.execute(CATCH_UP_SQL, (_Cursor.last, CATCH_UP_BATCH)).fetchall()
    _Cursor.last = UUID(str(found[-1][0])) if len(found) == CATCH_UP_BATCH else _FIRST
    return sum(continue_later(context, UUID(str(owner))) for (owner,) in found)
