"""The tasks a change of configuration moves, after the request (ADR-906 section 1; ADR-1191, rule E-87; inventory
V-PR2190, V-PR2190-b and V-PR2190-c; the owner's standing rule: every request stays within 100 ms, longer work leaves
the request path and its state is answered through the Agent API).

Two changes give tasks a status that went: the archive of a status (`PUT /v1/orgs/{org}/workflows/{workflow}`), and
another workflow for a topic (`PUT /v1/orgs/{org}/topics/{topic}/workflow`). Each request stores where the tasks go -
`move_to` of the archived status, the topic's `mapping` (`agent_hub.workflows.store`) - and records, in its own
transaction, the move of every topic concerned (`record`, one row of `hub.topic_move` per topic, migration
`20261223205700_topic_move`; the index `task_topic_status` of migration `20261223205701_task_topic_status`): the
topic's tasks that hold one of the move's `statuses` are to be moved. It moves no task: until 2026-12-23 the request
moved up to 2,000 tasks itself, about 1.3 s for a topic of 100,000 tasks (the violation V-PR2182, which V-PR2190-b
replaced). A crash between the request and the job loses nothing.

**The job** `workflows.moves` (`run`) moves the tasks in steps. Each task goes to its final status
(`agent_hub.workflows.store.final_status`): the status a move of every change in one go would have given it, read from
the stored configuration at the step, so a step never moves a task by a configuration a request is changing.

**A step** (`step`), in one transaction, in the order of every configuration write: the configuration it reads - the
topic's row of `hub.topic_workflow` and the row of the workflow it uses, `FOR SHARE NOWAIT` (`_hold_configuration`),
never the organization's lock of the configuration (`store.CONFIG_LOCK`): no configuration request of another topic or
workflow waits for these rows, and a change of the moving topic or its workflow waits for the step's commit, with the
organization's lock held (every audited request, a configuration request of any topic included, still waits for the
step's audit lock until its commit, below) -, the move's row, the global audit lock (the one lock order of
`agent_hub.sessions.taskstate`: the audit lock before the task rows), then at most `BATCH` tasks of the topic that
hold the first of the move's statuses (`FOR NO KEY UPDATE SKIP LOCKED`, in the order of their IDs, through the index
`task_topic_status`; a task another transaction holds is remembered in `skipped` and taken later), their update, the
move's row written, and last one append of their audit rows `task.fields` (`status_id`, `from_status_id`, `cause`
`status_archived` or `workflow_change`, under the person who made the change: who archived the status, or who gave the
topic its workflow - as before). From the lock of its task rows to its commit the step holds the global audit lock, as
every writer of a task holds it before the task's row and every audited write until its commit
(`agent_hub.audit.chain`): meanwhile every other audited write, of any organization, waits for it - also for the
commit's flush of the write-ahead log (module section "Durability"). That wait is the chain's, shared by every audited
write; the step holds the lock for the update of at most `BATCH` task rows and the move's row, one append of their
audit rows and its commit - the append and the commit about 1 ms in the median, up to 150.1 ms at 100,000 tasks, and
5,190.8 ms once when its commit waited for the disk during a checkpoint (inventory M-PR2190). Their frames are read
after the commit (`announce`), so the read of the rows and the tables beside them holds no lock a request may wait
for. The tasks of a status come in the order of
their IDs above the move's cursor - the status it works on and the highest ID it moved of it -, so no step and no read
walks the index entries of the tasks moved before (`step`). A status of which the topic holds no task leaves the move's
list; at most `PROBES_MAX` such statuses per step. A move whose list is empty ends `done`. A step is idempotent - a task
that holds its final status is no task of the list - and a step rolled back by a crash is done again by the next pass.

**The pages before the locks** (`warm`). Before its transaction a step reads, without any lock, the pages its update and
its append will touch: the next tasks' rows, the places of their audit rows in the audit's indexes by task, and the
leaves of the index of the hash where their audit rows go (`agent_hub.audit.chain.touch`, with the rows the step will
append, built from the same reads and the same time). Under its locks it then finds them in the shared buffers; it
decides nothing by that read and reads everything again.

**Why the audit append stays in the step's transaction.** The rows of a step's tasks and their audit rows commit
together, under the task rows' locks and the topic's configuration rows: so every moved task has exactly one audit row
(a crash rolls back both), and its row comes in the chain before the row of any later change of the task (a person's
change waits for the task's row lock until the step commits). An append in a transaction after the step's would need
a record of the rows still to append (a crash between the two must not lose them) and would let a person's change of
the task commit its audit row first - the chain would tell the task's changes in the wrong order. Letting the
configuration rows go before the append is not possible (a row lock lasts to the commit), and a change of the topic's
configuration that committed before the step's tasks are visible to it would miss them in its probes (a task in a
status archived meanwhile without a move that names it). So the append stays, as the step's last statement; the global
audit lock is taken once for the step's 5 rows (one read of the chain's head, one insert), which is shorter than five
appends, and the pages it reads are read before the locks (`warm`).

**Readers while a move runs.** A task of a topic whose move runs may still hold a status that went: an archived one,
which the workflow's read answers with `archived_at`, or one of the topic's earlier workflow. Its category never changes
(the row is valid at every moment), a status change and the moves a task may take start from its final status
(`agent_hub.workflows.status`), and a board shows it in the column of its final status (`hub.board_status_key`). A
change of this code records its move in the transaction of the change (`record`), and the trigger `task_workflow_status`
keeps every other write of a task to a live status; the topic's read (`GET /v1/orgs/{org}/topics/{topic}/work`,
`move_state`) and the move's own read (`GET /v1/orgs/{org}/topics/{topic}/workflow/move`, `read`) say so.

**Statuses no move names** (`reconcile`). A task may still hold a status that is no live one of its topic's workflow and
that no move names: a change of the previous hub code during a rolling deploy, which knows no `hub.topic_move`, or a
task it wrote that committed after the migration recorded the moves. The job finds them: it goes round every topic of
every organization for good, `SCAN_TOPICS` per pass, reads each topic's statuses outside every lock (`held`) and records
the move of every such status as a change does, in a transaction of its own that holds the topic's configuration rows as
a step does (`_hold_reconciled`, `RECONCILE_SQL`); its place is kept in `hub.topic_move_scan`, so a restart or a failed
pass loses no topic. A change of a topic's workflow does not wait for it and does not look for it: it probes only the
live statuses of its old workflow and the statuses of the topic's move (`held_of`), never a skip scan over the topic's
tasks, whose dead index entries a request cannot bound. It carries the successor of every status the old mapping names
and of every archived status of the old workflow into its stored mapping, so such a status ends where a move in one go
had taken it once this job recorded its move. Going back to the workflow such a status belongs to is taken: the tasks
keep that status, which is live again - the limit of the rollout (ADR-906 section 12, point 2).

**Two changes.** A change while the topic's move runs is taken: it adds its statuses to the move (one row per topic, a
new `generation`), and the job moves every task to its final status by the configuration as it is at each step, which is
where a move of both changes in one go takes it. The two changes that have no clean rule while tasks wait stay refused
with `409 conflict`, `moving` (`agent_hub.workflows.store`): taking back the archive of a status whose tasks wait, and
giving a topic back a workflow some of its tasks still wait to leave.

**Rules** (WM-14). A move is a consequence of the hub: its audit rows name a `cause`, which no trigger reads
(`agent_hub.automation.engine`), so no rule runs on it. A rule or a person that changes the status of a waiting task
meanwhile moves it from its final status; the task then holds a live status and the job leaves it where it is - the
status the rule or the person chose is kept, and the rule's own audit row names the rule and the run.

**Failures.** A step that fails is rolled back whole. A deadlock, a serialization failure, a lock or statement
timeout, a lost connection - and any other error, logged without its text - count as a failed step: the move is taken
again after a pause (`backoff`), at most `ATTEMPTS_MAX` times in a row, then it ends `failed` with
`attempts_exhausted`. A step that moves tasks or ends the move sets the failed steps in a row back to 0; a failure
counts only against the move it was a step of (`generation`), never against the one a new change started meanwhile. A
failed move leaves its tasks where they are; a new change of the topic takes it up again, and so does a retry
(`retry`, `POST /v1/orgs/{org}/topics/{topic}/workflow/move/retry`), under a new `generation` and the admin who
retries.

**Durability.** A step commits as every commit of the hub does, waiting for PostgreSQL's flush of the write-ahead log.
Whether a commit may skip that flush is the owner's decision still open for the read log (ADR-063 section 3), which
this job does not take ahead of it; a stall of the disk at a step's `COMMIT` counts in the step's time (inventory
M-PR2190 names the figures).

**Bounds** (ADR-1191 section 3: a job holds no lock a call waits for beyond the bound). A step moves at most `BATCH`
tasks, so it holds its topic's configuration rows and the task rows for the time of `BATCH` rows and its commit - a
change of that topic's workflow or of the workflow it uses waits for them until that commit, and so does every other
configuration request of the organization that comes after that change (the organization's lock, which the change
holds); a person's change of a moved task waits for the task's row until the commit -, and it waits for no
configuration row and no task's row at all - a configuration row a write holds gives the move back at once, a task
another transaction holds is passed over and taken later (`SKIP LOCKED`, `skipped`), so a person's long transaction on
one task never holds a configuration write for its length - and for no other lock longer than `ROW_LOCK_WAIT_MS` (the
move's row, the audit's), after which the move is given back for later (`busy`). What it cannot bound alone is the
time from its append to its commit, which every audited write shares (above): a commit that waits for the disk holds
the audit lock that long, whichever write it is. The job pauses `PAUSE_SECONDS` after each step; a pass makes at most
`PASS_STEPS` steps. The job runs whatever the feature `work_management` says: it finishes a write the hub already
answered (ADR-1191 section 6; ADR-906 section 12, invariant 10).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit, append_audits, touch
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit_row
from agent_hub.tasks.fields import topic_known

LOG = logging.getLogger("agent_hub.workflows")
Connection = psycopg.Connection[Any]

BATCH = 5
"""The tasks one step moves at most: the time the step holds its topic's configuration rows and the task rows, the
pages of the task table, its indexes and the audit a step touches, and the write-ahead log its commit carries.
Measured on a work VM of one core (inventory M-PR2190): a step of 200 tasks took 69 to 77 ms in the median and up to
125.5 ms; steps of 25 single ones up to 103.2 ms while the disk stalled; steps of 10, with the tables beside the
tasks seeded, 6 of 23,603 over 100 ms, each statement over it reading 8 to 41 pages its disk gave at 10 to 35 ms each -
so 5, which halves the pages a statement reads (the coordinator's decision of 2026-12-23 under the owner's standing
rule)."""
PENDING_MAX = 100
"""The tasks still to move the read counts at most (`answer`): beyond it the answer says that more are left
(`pending_more`). The count reads the index `task_topic_status` and the rows' pages, one entry per task: every task of a
topic of 100,000 took the read up to 120.6 ms, and 1,000 of them read 93 uncached pages in 109.7 ms beside the running
job (inventory M-PR2190) - so 100 (the coordinator's decision of 2026-12-23 under the owner's standing rule)."""
ROW_LOCK_WAIT_MS = 50
"""The longest a step waits for a lock after it took its topic's configuration rows (`lock_timeout` for the rest of its
transaction): the move's row a request writes, or the audit a request appends to. A task's row and a configuration row
it never waits for (`SKIP LOCKED`, `skipped`, `NOWAIT`). The step holds its topic's configuration rows meanwhile, which
a change of that topic's workflow or of the workflow it uses waits for."""
SKIPPED_MAX = 100
"""The tasks a move remembers at most as passed over (`hub.topic_move.skipped`, the CHECK holds the same value): a
task another transaction held when a step came to it. With the list full a step takes its tasks `NOWAIT` and gives the
move back for later (`busy`) when one is held, so it still never waits for a task's row."""
BUSY_SECONDS = 1
"""The pause after a step that found nothing but held rows (`busy`), counted as no failure."""
PROBES_MAX = 50
"""The statuses of a move a step finds empty at most, before it stores the shorter list and ends."""
PASS_STEPS = 50
"""The steps of one pass: at most 250 tasks (`BATCH` each)."""
PAUSE_SECONDS = 0.01
"""The pause after each step: the job runs in the hub's process, and its work in one stretch takes a share of a core
that a request waits for (as the follow job, inventory V39)."""
INTERVAL_SECONDS = 1.0
"""The time between two passes: the tasks of a change start to move within a second."""
ATTEMPTS_MAX = 5
"""The failed steps of a move in a row after which it ends `failed`; the CHECK of `hub.topic_move.attempts` holds the
same value."""
BACKOFF_SECONDS = (1, 2, 4, 8)
"""The pause after the first, second, ... failed step of a move."""
RUNNING, DONE, FAILED = "running", "done", "failed"
ATTEMPTS_EXHAUSTED = "attempts_exhausted"
STATUS_ARCHIVED, WORKFLOW_CHANGE = "status_archived", "workflow_change"
"""`cause` of the audit row of a task the job moved: its status was archived, or its topic was given another
workflow."""
_TASK_COLUMNS = ("id", "org_id", "wg_id", "owner_id", "state", "state_reason")
_TRANSIENT = (
    psycopg.errors.DeadlockDetected,
    psycopg.errors.SerializationFailure,
    psycopg.errors.LockNotAvailable,
    psycopg.errors.QueryCanceled,
    psycopg.OperationalError,
)
_UPSERT = (
    " ON CONFLICT (org_id, topic_id) DO UPDATE SET"
    " statuses = ARRAY(SELECT DISTINCT s FROM unnest(hub.topic_move.statuses || EXCLUDED.statuses) s ORDER BY s),"
    " requested_by = EXCLUDED.requested_by, requested_at = EXCLUDED.requested_at, state = 'running', attempts = 0,"
    " next_at = EXCLUDED.next_at, finished_at = NULL, reason = NULL,"
    " moved = CASE WHEN hub.topic_move.state = 'running' THEN hub.topic_move.moved ELSE 0 END,"
    " generation = hub.topic_move.generation + 1, noted_at = EXCLUDED.noted_at"
)
"""A change of a topic whose row exists: the statuses still to clear - of a running or a failed move - and the
change's own, one running move under a new `generation`, requested by the person of the change, `noted_at` the start of
this transaction (the column's default, `now()`). A done move holds no status."""


# --- the request ---


def record(
    connection: Connection, org: UUID, topic: UUID, statuses: Sequence[UUID], *, user: UUID, now: datetime
) -> None:
    """The move of `topic` a change of its workflow leaves to the job (module docstring): its tasks that hold one of
    `statuses` (the statuses of the old configuration the topic's tasks hold). The caller holds the organization's lock
    of the configuration. No row for a change that leaves no task to move and finds no move of the topic unfinished."""
    if not statuses:
        found = connection.execute(
            "SELECT 1 FROM hub.topic_move WHERE topic_id = %s AND org_id = %s AND state <> 'done'", (topic, org)
        ).fetchone()
        if found is None:
            return
    connection.execute(
        "INSERT INTO hub.topic_move (topic_id, org_id, statuses, requested_by, requested_at, state, attempts, next_at,"
        " moved, generation) VALUES (%s, %s, %s::uuid[], %s, %s, 'running', 0, %s, 0, 1)" + _UPSERT,
        (topic, org, sorted(set(statuses)), user, now, now),
    )


def record_archive(
    connection: Connection, org: UUID, workflow: UUID, statuses: Sequence[UUID], *, user: UUID, now: datetime
) -> None:
    """The moves an archive of `statuses` of `workflow` leaves to the job: one per topic that uses the workflow and has
    a task that holds one of them (one probe of the index `task_topic_status` per topic and status), in one statement.
    The tasks of a topic that left the workflow before go where its `mapping` says; its running move names their
    statuses already. The caller holds the organization's lock of the configuration."""
    if not statuses:
        return
    going = sorted(set(statuses))
    connection.execute(
        "INSERT INTO hub.topic_move (topic_id, org_id, statuses, requested_by, requested_at, state, attempts, next_at,"
        " moved, generation) SELECT w.topic_id, w.org_id, %s::uuid[], %s, %s, 'running', 0, %s, 0, 1"
        " FROM hub.topic_workflow w WHERE w.workflow_id = %s AND w.org_id = %s AND EXISTS (SELECT 1 FROM hub.task t"
        " WHERE t.topic_id = w.topic_id AND t.status_id = ANY(%s::uuid[]) AND t.org_id = w.org_id)" + _UPSERT,
        (going, user, now, now, workflow, org, going),
    )


CANDIDATES_SQL = (
    "SELECT s.id FROM hub.workflow f JOIN hub.workflow_status s ON s.workflow_id = f.id AND s.org_id = f.org_id"
    " LEFT JOIN hub.topic_workflow w ON w.org_id = %(org)s AND w.topic_id = %(topic)s"
    " WHERE f.org_id = %(org)s AND (s.workflow_id IS DISTINCT FROM w.workflow_id OR s.archived_at IS NOT NULL)"
    " ORDER BY s.id"
)
"""The statuses of `org` a task of `topic` may hold that the reconciliation looks for (`held`): every status of the
organization's workflows that is no live status of the topic's workflow - an archived one, or one of another workflow
-, named by a move or not (`RECONCILE_SQL` leaves out those a running or failed move names, under the topic's
configuration rows). A status belongs to one organization's workflow, and a task holds only a status of its own
organization's (the trigger `task_workflow_status`). It reads no task: the organization's workflows (`workflow_org`),
their statuses (`workflow_status_workflow`) and the topic's row."""
PROBE_SQL = (
    "SELECT 1 FROM hub.task t WHERE t.org_id = %(org)s AND t.topic_id = %(topic)s AND t.status_id = %(status)s LIMIT 1"
)
"""Whether a task of `topic` of `org` holds `status`: one probe of the index `task_topic_status` that reads only that
status's entries of the topic, each its own statement (`held`)."""


def held(connection: Connection, org: UUID, topic: UUID) -> list[UUID]:
    """The statuses of `CANDIDATES_SQL` a task of `topic` of `org` holds: what the reconciliation records (`reconcile`).
    One probe per status, each its own statement (`PROBE_SQL`), never a skip scan over the topic's tasks: a skip scan
    steps in one statement over the dead index entries of every status the topic's tasks left - a move of the previous
    hub code during the rollout leaves them until vacuum, and its first read of 90,000 of them took 130.3 ms with a
    cold cache (inventory M-PR2190) -, while a probe reads only those of its own status. Outside every lock, on the
    caller's connection."""
    candidates = connection.execute(CANDIDATES_SQL, {"org": org, "topic": topic}, prepare=False).fetchall()
    found: list[UUID] = []
    for (status,) in candidates:
        probe = connection.execute(PROBE_SQL, {"org": org, "topic": topic, "status": status}, prepare=False)
        if probe.fetchone() is not None:
            found.append(cast(UUID, status))
    return found


HELD_OF_SQL = (
    "SELECT u.s FROM unnest(%(statuses)s::uuid[]) u(s) CROSS JOIN LATERAL (SELECT 1 FROM hub.task t"
    " WHERE t.org_id = %(org)s AND t.topic_id = %(topic)s AND t.status_id >= u.s AND t.status_id <= u.s"
    " ORDER BY t.status_id, t.id LIMIT 1) found ORDER BY u.s"
)
"""Which of `statuses` a task of `topic` of `org` holds (`held_of`). The probe names its status as a range of one value,
in the order of the index `task_topic_status`: with an equality and a limit alone the planner expects every status to
have many tasks when the organization's tasks hold few statuses, and reads all of `hub.task` for each status no task
holds (inventory V-PR2190-b)."""


def held_of(connection: Connection, org: UUID, topic: UUID, statuses: Sequence[UUID]) -> list[UUID]:
    """Those of `statuses` a task of `topic` of `org` holds: one probe of the index `task_topic_status` per status,
    each naming the organization, the topic and the status, so it reads only that status's entries of the topic - never
    those of a status the topic's tasks left, which the moves leave dead until vacuum (inventory V-PR2190-b). What a
    change of the topic's workflow asks of the live statuses of its old workflow and of the statuses of a move it would
    go back to (`store.put_topic_workflow`). The probe is a lateral subquery with a limit, which the planner cannot
    turn into a join over the topic's whole range of the index."""
    if not statuses:
        return []
    found = connection.execute(HELD_OF_SQL, {"statuses": sorted(set(statuses)), "org": org, "topic": topic}).fetchall()
    return [row[0] for row in found]


def waiting(connection: Connection, org: UUID, topic: UUID) -> list[UUID]:
    """The statuses of the topic's move of `org` while it runs or failed, none once it is done: the statuses whose
    tasks it still moves."""
    found = connection.execute(
        "SELECT statuses FROM hub.topic_move WHERE topic_id = %s AND org_id = %s AND state <> 'done'", (topic, org)
    ).fetchone()
    return [] if found is None else list(found[0])


_LIVE_AGAIN = (
    "UPDATE hub.topic_move m SET statuses = ARRAY(SELECT u.s FROM unnest(m.statuses) WITH ORDINALITY AS u(s, n)"
    " WHERE u.s <> ALL(%(live)s::uuid[]) ORDER BY u.n),"
    " cursor_status = CASE WHEN m.cursor_status = ANY(%(live)s::uuid[]) THEN NULL ELSE m.cursor_status END,"
    " cursor = CASE WHEN m.cursor_status = ANY(%(live)s::uuid[]) THEN NULL ELSE m.cursor END,"
    " swept = CASE WHEN m.cursor_status = ANY(%(live)s::uuid[]) THEN NULL ELSE m.swept END,"
    " skipped = CASE WHEN m.cursor_status = ANY(%(live)s::uuid[]) THEN '{}' ELSE m.skipped END"
)
_NAMING = "(m.statuses && %(live)s::uuid[] OR m.cursor_status = ANY(%(live)s::uuid[]))"


def forget_live(
    connection: Connection,
    org: UUID,
    statuses: Sequence[UUID],
    *,
    topics: Sequence[UUID] = (),
    workflow: UUID | None = None,
) -> None:
    """The statuses `statuses` are live again for `topics`, or for every topic that uses `workflow` (a topic goes back
    to its workflow, an archive is taken back), and the caller found no task of them still to move
    (`holding`): they leave the moves' lists of `org`, with a cursor on one of them and its skipped tasks. So no probe
    skips a task a person gives such a status from now on, and the read counts none of them as pending (`answer`): a
    live status holds no task to move. A step that would have probed it found its final status to be itself and
    dropped it as well; the order of the other statuses stays."""
    if not statuses:
        return
    live = {"live": list(statuses), "org": org}
    if workflow is not None:
        connection.execute(
            _LIVE_AGAIN + " FROM hub.topic_workflow w WHERE w.org_id = m.org_id AND w.topic_id = m.topic_id"
            f" AND w.workflow_id = %(workflow)s AND m.org_id = %(org)s AND {_NAMING}",
            {**live, "workflow": workflow},
        )
    if topics:
        connection.execute(
            _LIVE_AGAIN + f" WHERE m.topic_id = ANY(%(topics)s::uuid[]) AND m.org_id = %(org)s AND {_NAMING}",
            {**live, "topics": list(topics)},
        )


def state(connection: Connection, org: UUID, topic: UUID) -> str | None:
    """The state of the topic's move of `org` (`running`, `done`, `failed`), None when the topic never had one there."""
    found = connection.execute(
        "SELECT state FROM hub.topic_move WHERE topic_id = %s AND org_id = %s", (topic, org)
    ).fetchone()
    return None if found is None else cast(str, found[0])


# --- the job ---


@dataclass(frozen=True)
class Move:
    """A move the job takes, as `due` read it before any lock: the topic and its organization, which never change, and
    `generation`, the exact identity of that move (a new change replaces the row with the next generation, `record`).
    The statuses and the failed steps in a row are read under the row's lock (`step`, `failed`), never from here."""

    topic_id: UUID
    org_id: UUID
    generation: int


DUE_SQL = (
    "SELECT topic_id, org_id, generation FROM hub.topic_move"
    " WHERE state = 'running' AND next_at <= %s ORDER BY next_at, topic_id LIMIT %s"
)


def due(connection: Connection, now: datetime) -> Move | None:
    """The running move whose turn it is (the oldest `next_at`), None when none is."""
    found = connection.execute(DUE_SQL, (now, 1)).fetchone()
    return None if found is None else Move(*found)


def due_moves(connection: Connection, now: datetime, limit: int) -> list[Move]:
    """The running moves whose turn it is, at most `limit`, the oldest `next_at` first: one round of a pass (`run`)."""
    return [Move(*row) for row in connection.execute(DUE_SQL, (now, limit)).fetchall()]


def _lock_org(connection: Connection, org: UUID) -> None:
    """The organization's lock of the configuration."""
    from agent_hub.workflows.store import CONFIG_LOCK  # noqa: PLC0415 - the store imports this module

    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (CONFIG_LOCK, str(org)))


def _final(connection: Connection, org: UUID, topic: UUID, status: UUID) -> tuple[UUID | None, str, UUID]:
    """Where the tasks of `topic` of `org` that hold `status` go (`store.final_status`), the `cause` of their audit
    rows and the person of the change: who archived the status of the topic's workflow, else who gave the topic its
    workflow. The topic's row of `org` alone: a topic ref is unique only within its organization."""
    from agent_hub.workflows.store import final_status  # noqa: PLC0415 - the store imports this module

    target = final_status(connection, org, topic, status)
    found = connection.execute(
        "SELECT w.workflow_id = s.workflow_id, COALESCE(CASE WHEN w.workflow_id = s.workflow_id THEN s.archived_by END,"
        " w.updated_by) FROM hub.workflow_status s JOIN hub.topic_workflow w ON w.org_id = %s AND w.topic_id = %s"
        " WHERE s.id = %s",
        (org, topic, status),
    ).fetchone()
    archived, person = cast(tuple[bool | None, UUID], found)
    return target, STATUS_ARCHIVED if archived else WORKFLOW_CHANGE, person


FIRST_ID = UUID(int=0)
"""Below every task ID: the start of a status that has no cursor yet."""


Moved = list[tuple[UUID, UUID]]
"""The tasks a step moved, each with its organization: their frames are read and sent after the step's commit
(`announce`)."""


@dataclass(frozen=True)
class Taken:
    """What `_move` did for one status: the tasks it moved, the cursor after it, the tasks of the status passed over
    below the cursor that still hold it (`skipped`), whether it came to tasks above the cursor (`advanced`), and the
    audit rows of its tasks, which the step appends last (`step`)."""

    count: int
    cursor: UUID | None
    skipped: list[UUID]
    advanced: bool
    rows: list[AuditRow] = field(default_factory=list)


def _audit_rows(
    moved: Sequence[Sequence[Any]], status: UUID, cause: str, person: UUID, now: datetime
) -> list[AuditRow]:
    """The audit rows `task.fields` of the tasks a step moves from `status`, in the order of their creation: `moved`
    holds each task's `_TASK_COLUMNS`, its new status and its creation time."""
    actor = Actor("user", person)
    return [
        audit_row(
            actor,
            "task.fields",
            TaskRow(*row[:6]),
            now,
            detail={
                "status_id": None if row[6] is None else str(row[6]),
                "from_status_id": str(status),
                "cause": cause,
            },
        )
        for row in sorted(moved, key=lambda row: (row[7], row[0]))
    ]


def _move(
    connection: Connection,
    place: tuple[UUID, UUID],
    status: UUID,
    after: UUID | None,
    skipped: Sequence[UUID],
    *,
    now: datetime,
    moved_tasks: Moved,
) -> Taken:
    """At most `BATCH` tasks of the topic of `place` (topic, organization) that hold `status` with an ID above `after`
    (the move's cursor, `step`), moved to their final status - only tasks of the move's organization; their audit rows
    come back for the step's append (`Taken.rows`), and the tasks join
    `moved_tasks` for their frames after the commit. A task another transaction holds is passed over (`SKIP LOCKED`)
    and remembered below the cursor; with the list at `SKIPPED_MAX` the tasks are taken `NOWAIT` (`LockNotAvailable`,
    `busy`). With no task left above the cursor, the tasks passed over before (`skipped`) are taken by their keys, at
    most `BATCH` of them, again without waiting; the others stay remembered, and those still held behind them, so the
    next step tries the others first."""
    topic, org = place
    target, cause, person = _final(connection, org, topic, status)
    if target == status:
        # the status is a live one of the topic's workflow again: no task of it is to move
        return Taken(0, None, [], advanced=False)
    candidates = [
        cast(UUID, row[0])
        for row in connection.execute(
            "SELECT id FROM hub.task WHERE topic_id = %s AND status_id = %s AND id > %s AND org_id = %s"
            " ORDER BY id LIMIT %s",
            (topic, status, after or FIRST_ID, org, BATCH),
        ).fetchall()
    ]
    # with no task left above the cursor, the tasks passed over before - at most BATCH of them, as every step's tasks;
    # the others stay remembered for the next step (`rest`)
    taking = candidates or list(skipped)[:BATCH]
    rest = [] if candidates else list(skipped)[BATCH:]
    if not taking:
        return Taken(0, after, [], advanced=False)
    wait = "NOWAIT" if candidates and len(skipped) + BATCH > SKIPPED_MAX else "SKIP LOCKED"
    # the global audit lock before the task rows, the one order of `agent_hub.sessions.taskstate`: a writer that holds
    # the audit lock and waits for one of these rows never waits for a step that waits for the audit lock (a cycle,
    # and the writers queued behind the step's wait aborted with it); the wait is bounded by `ROW_LOCK_WAIT_MS` (`busy`)
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    moved = connection.execute(
        "WITH held AS (SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) AND topic_id = %s AND status_id = %s"
        f" AND org_id = %s FOR NO KEY UPDATE {wait}) UPDATE hub.task t SET status_id = %s, status_at = %s FROM held"
        " WHERE t.id = held.id"
        f" RETURNING {', '.join(f't.{name}' for name in _TASK_COLUMNS)}, t.status_id, t.created_at",
        (taking, topic, status, org, target, now),
    ).fetchall()
    done = {cast(UUID, row[0]) for row in moved}
    passed = [task for task in taking if task not in done]
    if passed:
        # held by another transaction, or moved by it meanwhile: only those that still hold the status stay
        passed = [
            cast(UUID, row[0])
            for row in connection.execute(
                "SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) AND topic_id = %s AND status_id = %s"
                " AND org_id = %s ORDER BY id",
                (passed, topic, status, org),
            ).fetchall()
        ]
    rows = _audit_rows(moved, status, cause, person, now)
    moved_tasks.extend((cast(UUID, row[0]), cast(UUID, row[1])) for row in moved)
    if candidates:
        return Taken(len(moved), max(candidates), [*skipped, *passed], advanced=True, rows=rows)
    # the tasks not tried yet first, those still held behind them: a batch a long transaction holds never keeps the
    # next step from the others
    return Taken(len(moved), after, [*rest, *passed], advanced=False, rows=rows)


def announce(connection: Connection, moved_tasks: Moved, effects: Effects) -> None:
    """The frames of the tasks a step moved, read after its commit - outside the configuration rows, the task rows and
    the audit lock the step held, so the read of the rows and of the tables beside them (`rows.tasks_json`) never
    lengthens the time a request waits for the step - and recorded in `effects` in the order of the moves. A frame
    shows the task as it is when it is read; a task changed meanwhile sends its newer row, as its own change does
    too."""
    if not moved_tasks:
        return
    framed = rows.tasks_json(connection, [task for task, _org in moved_tasks])
    for task, org in moved_tasks:
        effects.org_frame(org, "task", framed.get(task) or {})


WARM_SQL = (
    # the next tasks' rows, which their update rewrites
    "SELECT max(t.status_at) FROM hub.task t WHERE t.id = ANY(%(tasks)s::uuid[])",
    # the place of each task's newest audit row in every index of the audit by task, where the append writes its new
    # entry: audit_task, audit_org_target_newest and audit_org_target_action_newest (each read takes its index, checked
    # by the volume test's plans); the leaf of `audit_hash_key` a new row goes to follows from its hash, which only the
    # append computes, so it cannot be read ahead
    "SELECT (SELECT a.seq FROM hub.audit a WHERE a.task_id = x ORDER BY a.seq DESC LIMIT 1)"
    " FROM unnest(%(tasks)s::uuid[]) x",
    "SELECT (SELECT a.seq FROM hub.audit a WHERE a.org_id = %(org)s AND a.target_id = x::text AND a.seq > 0"
    " ORDER BY - a.seq LIMIT 1) FROM unnest(%(tasks)s::uuid[]) x",
    "SELECT (SELECT a.seq FROM hub.audit a WHERE a.org_id = %(org)s AND a.target_id = x::text"
    " AND a.action = 'task.fields' ORDER BY - a.seq LIMIT 1) FROM unnest(%(tasks)s::uuid[]) x",
)
"""The reads of `warm`, each over the at most `BATCH` next tasks of a step."""


def warm(connection: Connection, move: Move, now: datetime | None = None) -> list[UUID]:
    """Read the pages the next step of `move` will touch, before it takes any lock (ADR-1191 section 3): the next
    tasks of the move's first status above its cursor (as `step` will find them unless a change or a person comes
    first), their rows and the places of their audit rows in the audit's indexes by task - and, with `now` (the time
    the step will run with), the leaves of the index of the hash (`audit_hash_key`) where their audit rows go if no
    other row comes first (`touch`): the rows are those the step will append, built here from the same reads. The
    step's update and its audit append then find the pages in the shared buffers instead of reading them from the disk
    while it holds the configuration rows, the task rows and the audit lock, which a request waits for: an append that
    read 4 hash leaves from the disk took 168.8 ms at 100,000 tasks (inventory M-PR2190). A plain read in a transaction
    of its own, which waits for no lock and decides nothing - the step reads everything again under its locks. The
    tasks it read (none when the move has none left above its cursor).

    First it reads the index entries of the tasks the last step moved away (from `swept`, the cursor before that step,
    to the cursor): their rows are dead once the step committed, and an index scan that finds a row dead to every
    transaction marks its entry dead. So no later probe of the topic's statuses (`held`, `reconcile`) reads the rows of
    the tasks a move took away: a probe that had to read 100,000 of them first took 402.0 to 420.3 ms with a cold
    cache, 60.0 ms when every step's tasks were read so (inventory M-PR2190)."""
    found = connection.execute(
        "SELECT statuses[1], cursor_status, cursor, skipped, swept FROM hub.topic_move WHERE topic_id = %s"
        " AND org_id = %s AND state = 'running'",
        (move.topic_id, move.org_id),
    ).fetchone()
    if found is None or found[0] is None:
        return []
    first = cast(UUID, found[0])
    own = found[1] == first
    after = cast(UUID, found[2]) if own else FIRST_ID
    if own and found[4] is not None:
        # at most the last step's BATCH tasks and the SKIPPED_MAX it passed over
        connection.execute(
            "SELECT id FROM hub.task WHERE topic_id = %s AND status_id = %s AND id > %s AND id <= %s AND org_id = %s"
            " ORDER BY id",
            (move.topic_id, first, found[4], after, move.org_id),
        ).fetchall()
    tasks = [
        cast(UUID, row[0])
        for row in connection.execute(
            "SELECT id FROM hub.task WHERE topic_id = %s AND status_id = %s AND id > %s AND org_id = %s"
            " ORDER BY id LIMIT %s",
            (move.topic_id, first, after, move.org_id, BATCH),
        ).fetchall()
    ]
    if not tasks and own:
        # none left above the cursor: the step takes the first BATCH tasks it passed over before (`_move`)
        tasks = list(found[3])[:BATCH]
    if not tasks:
        return []
    for query in WARM_SQL:
        connection.execute(query, {"tasks": tasks, "org": move.org_id}).fetchall()
    if now is not None:
        target, cause, person = _final(connection, move.org_id, move.topic_id, first)
        if target != first:
            columns = ", ".join(_TASK_COLUMNS)
            moving = connection.execute(
                f"SELECT {columns}, %s::uuid, created_at FROM hub.task WHERE id = ANY(%s::uuid[]) AND topic_id = %s"
                " AND status_id = %s AND org_id = %s",
                (target, tasks, move.topic_id, first, move.org_id),
            ).fetchall()
            touch(connection, _audit_rows(moving, first, cause, person, now))
    return tasks


def _hold_configuration(connection: Connection, org: UUID, topic: UUID) -> None:
    """Hold, without waiting, the configuration a step of `topic` of `org` reads (`final_status`, `_final`): the
    topic's row of `hub.topic_workflow` (its workflow and its `mapping`) and the row of the workflow it uses (the
    statuses of it, their archive and `move_to`), both `FOR SHARE` until the step's commit - as a status change of a
    task holds the workflow's row (`agent_hub.workflows.status`). Every write that changes where a task of the topic
    goes holds one of these rows `FOR UPDATE` first: a change of the topic's workflow its topic's row and both
    workflows' rows (`store.put_topic_workflow`), a change of the workflow its row and then the rows of the topics whose
    mapping it rewrites (`store.put_workflow`, `_repoint`); a status of an earlier workflow of the topic goes where the
    topic's mapping says, whatever that workflow's own archive does. So no such write commits while the step runs, and
    a step never holds the organization's lock of the configuration, which every configuration request of the
    organization takes first: a configuration request of another workflow or topic never waits for a step's rows, and
    one of this topic or workflow waits for the step's commit with the organization's lock held. A row held by such a
    write raises `LockNotAvailable` at once (`busy`), so a step never waits for a configuration write either. That
    holds before the step's append; from its append to its commit the step holds the global audit lock, and every
    audited request of the hub - any configuration request of the organization included, with the organization's lock
    held - waits for it until the step commits, as beside any audited write (module docstring)."""
    found = connection.execute(
        "SELECT workflow_id FROM hub.topic_workflow WHERE org_id = %s AND topic_id = %s FOR SHARE NOWAIT", (org, topic)
    ).fetchone()
    if found is not None and found[0] is not None:
        connection.execute("SELECT 1 FROM hub.workflow WHERE id = %s FOR SHARE NOWAIT", (found[0],))


def step(
    connection: Connection, move: Move, now: datetime, moved_tasks: Moved, taken: list[Move] | None = None
) -> int | None:
    """One step of `move` (module docstring): the number of tasks it moved, 0 when it only found statuses without a
    task, None when the move ended (or another pass ended it meanwhile, or it is not due any more). Everything it acts
    on is read under its locks: the move's statuses and cursor as they are now, the configuration, the tasks; a change
    that committed after `due` read the move is the one the step carries out, and the move it took under the row's
    lock, with that change's `generation`, joins `taken` - so a failure of the step counts against the move it carried
    out (`_one_step`, `failed`, `busy`), never only against the one `due` read. A step that moves tasks or ends the move
    sets the failed steps in a row back to 0.

    The cursor (`cursor_status`, `cursor`) is the status the move works on and the highest task ID it moved of it: the
    next tasks of that status are those above it, so no step and no read walks the index entries of the tasks it moved
    before, which stay until the table is vacuumed. A task never comes to hold a status that went (the trigger
    `task_workflow_status`), so no task of it below the cursor is left but those a step passed over because another
    transaction held them (`skipped`, at most `SKIPPED_MAX`): they are taken by their keys, `BATCH` at a time, once no
    task is left above the cursor, and the status stays in the list until none of them holds it. A step whose status
    has nothing left but held tasks gives the move back for `BUSY_SECONDS` without a failure. A cursor of another
    status than the first of the list is not used, with its skipped tasks (a change may have put a status before it;
    that status is read from its start again when its turn comes).

    The step's last statement is the append of its audit rows, after the move's row is written. The global audit lock
    is held from the lock of the step's task rows (`_move`, at most `BATCH` of them) to the commit: the one lock order
    of `agent_hub.sessions.taskstate`, the audit lock before the task rows."""
    _hold_configuration(connection, move.org_id, move.topic_id)
    # from here the step waits for no lock longer than ROW_LOCK_WAIT_MS (the move's row, the audit's) and for no task's
    # row at all: it holds its topic's configuration rows, which a change of that topic or its workflow waits for
    connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (f"{ROW_LOCK_WAIT_MS}ms",))
    held = connection.execute(
        "SELECT statuses, cursor_status, cursor, skipped, generation, swept FROM hub.topic_move WHERE topic_id = %s"
        " AND org_id = %s AND state = 'running' AND next_at <= %s FOR UPDATE",
        (move.topic_id, move.org_id, now),
    ).fetchone()
    if held is None:
        return None
    if taken is not None:
        taken.append(Move(move.topic_id, move.org_id, int(held[4])))
    statuses: list[UUID] = list(held[0])
    cursor_status, cursor = cast(UUID | None, held[1]), cast(UUID | None, held[2])
    probes = 0
    while statuses and probes < PROBES_MAX:
        own = cursor_status == statuses[0]
        moving = _move(
            connection,
            (move.topic_id, move.org_id),
            statuses[0],
            cursor if own else None,
            list(held[3]) if own else [],
            now=now,
            moved_tasks=moved_tasks,
        )
        if moving.count or moving.advanced or moving.skipped:
            # the move goes behind every move due before this step (`run`: fair to the other moves); a status with
            # nothing left but held tasks comes back after BUSY_SECONDS
            later = not (moving.count or moving.advanced)
            # the cursor before this step, whose tasks' index entries the next step's read ahead reads (`warm`)
            swept = (cursor if moving.advanced else held[5]) if own else None
            connection.execute(
                "UPDATE hub.topic_move SET statuses = %s::uuid[], cursor_status = %s, cursor = %s, swept = %s,"
                " skipped = %s::uuid[], moved = moved + %s, attempts = 0, next_at = %s WHERE org_id = %s"
                " AND topic_id = %s",
                (
                    statuses,
                    statuses[0],
                    moving.cursor,
                    swept,
                    moving.skipped,
                    moving.count,
                    now + timedelta(seconds=BUSY_SECONDS) if later else now,
                    move.org_id,
                    move.topic_id,
                ),
            )
            if moving.rows:
                append_audits(connection, moving.rows)
            return moving.count
        statuses.pop(0)
        probes += 1
    if statuses:
        connection.execute(
            "UPDATE hub.topic_move SET statuses = %s::uuid[], cursor_status = NULL, cursor = NULL, swept = NULL,"
            " skipped = '{}' WHERE org_id = %s AND topic_id = %s",
            (statuses, move.org_id, move.topic_id),
        )
        return 0
    connection.execute(
        "UPDATE hub.topic_move SET statuses = '{}', cursor_status = NULL, cursor = NULL, swept = NULL, skipped = '{}',"
        " state = 'done', attempts = 0, finished_at = %s WHERE org_id = %s AND topic_id = %s",
        (now, move.org_id, move.topic_id),
    )
    return None


def backoff(attempts: int) -> timedelta:
    """The pause before the next step of a move that failed `attempts` times in a row."""
    return timedelta(seconds=BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1])


def failed(connection: Connection, move: Move, now: datetime) -> None:
    """A step of `move` failed: the move is taken again after its pause, or ends `failed` (`attempts_exhausted`). Only
    the move the step carried out counts the failure (`generation`, `_one_step`): a change that replaced it after the
    step started a new move, which this failure does not touch. The failed steps in a row are read under the row's
    lock."""
    found = connection.execute(
        "SELECT attempts FROM hub.topic_move WHERE topic_id = %s AND org_id = %s AND state = 'running'"
        " AND generation = %s FOR UPDATE",
        (move.topic_id, move.org_id, move.generation),
    ).fetchone()
    if found is None:
        return
    attempts = int(found[0]) + 1
    if attempts < ATTEMPTS_MAX:
        connection.execute(
            "UPDATE hub.topic_move SET attempts = attempts + 1, next_at = %s WHERE org_id = %s AND topic_id = %s",
            (now + backoff(attempts), move.org_id, move.topic_id),
        )
        return
    connection.execute(
        "UPDATE hub.topic_move SET state = 'failed', attempts = %s, finished_at = %s, reason = %s WHERE org_id = %s"
        " AND topic_id = %s",
        (ATTEMPTS_MAX, now, ATTEMPTS_EXHAUSTED, move.org_id, move.topic_id),
    )


def _announce_committed(pool: Any, moved_tasks: Moved) -> None:
    """The frames of a committed step (`announce`), in a read of their own; a failed read is logged and sends none -
    the step's moves stand, and a browser reads the rows on its next load."""
    if not moved_tasks:
        return
    effects = Effects()
    try:
        with pool.connection() as connection:
            announce(connection, moved_tasks, effects)
    except Exception as error:
        LOG.error("workflows.moves: the frames of a step could not be read: %s", type(error).__name__)
        return
    effects.flush()


def busy(connection: Connection, move: Move, now: datetime) -> None:
    """A step of `move` found a lock it needs held by another transaction for longer than `ROW_LOCK_WAIT_MS` (the move's
    row, the audit a request appends to), or a held task while its skipped list was full (`SKIPPED_MAX`, `NOWAIT`): it
    was rolled back whole, and the move is taken again
    after `BUSY_SECONDS` - no failure is counted, because the move is not broken, only waiting. Only the move the step
    carried out is touched (`generation`, `_one_step`)."""
    connection.execute(
        "UPDATE hub.topic_move SET next_at = %s WHERE topic_id = %s AND org_id = %s AND state = 'running'"
        " AND generation = %s",
        (now + timedelta(seconds=BUSY_SECONDS), move.topic_id, move.org_id, move.generation),
    )


def _one_step(context: Any, move: Move) -> int:
    """One step of `move` in a transaction of its own, the pages it will touch read before (`warm`) and its frames after
    the commit; a step that found a row locked too long gives the move back for later (`busy`), any other failed step is
    counted against its move (`failed`) - the move the step took under the row's lock (`step`, `taken`), which a change
    after `due` may have replaced with its next generation, else the one `due` read. The tasks it moved."""
    moved_tasks: Moved = []
    taken: list[Move] = []
    # one time for the read ahead and the step: the audit rows `warm` builds are those the step appends
    now = context.clock()
    try:
        with context.pool.connection() as connection:
            warm(connection, move, now)
    except Exception as error:
        # a read that decides nothing: the step goes on and reads the pages itself
        LOG.warning("workflows.moves: the pages of a step could not be read ahead: %s", type(error).__name__)
    try:
        with transaction(context.pool) as connection:
            count = step(connection, move, now, moved_tasks, taken)
    except psycopg.errors.LockNotAvailable:
        with transaction(context.pool) as connection:
            busy(connection, taken[-1] if taken else move, context.clock())
        return 0
    except Exception as error:
        if not isinstance(error, _TRANSIENT):
            # no failure a step expects: logged without its text, and counted like a transient one
            LOG.error("workflows.moves: a step failed with %s", type(error).__name__)
        with transaction(context.pool) as connection:
            failed(connection, taken[-1] if taken else move, context.clock())
        return 0
    _announce_committed(context.pool, moved_tasks)
    return count or 0


SCAN_TOPICS = 20
"""The topics one pass of the reconciliation looks at (`reconcile`), each in a transaction of its own: a full round of a
hub of `n` topics takes `n / SCAN_TOPICS` passes, one per `INTERVAL_SECONDS`."""
FAILURES_MAX = 3
"""The passes in a row that may fail at the same topic (`reconcile`): the next one passes over it, so a topic whose
reconciliation fails every time - a defect of its data - never stops the round for every other topic. A round that
passed over a topic does not settle; the next round looks at the topic again."""
RECONCILE_SQL = (
    "INSERT INTO hub.topic_move (topic_id, org_id, statuses, requested_by, requested_at, state, attempts, next_at,"
    " moved, generation) SELECT w.topic_id, w.org_id, g.statuses, w.updated_by, %(now)s, 'running', 0, %(now)s, 0, 1"
    " FROM hub.topic_workflow w CROSS JOIN LATERAL (SELECT ARRAY(SELECT s.id FROM hub.workflow_status s"
    " WHERE s.id = ANY(%(candidates)s::uuid[]) AND s.org_id = w.org_id"
    " AND (s.workflow_id IS DISTINCT FROM w.workflow_id OR s.archived_at IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.topic_move m WHERE m.org_id = w.org_id AND m.topic_id = w.topic_id"
    " AND m.state <> 'done' AND (s.id = ANY(m.statuses) OR m.cursor_status = s.id))"
    " AND (SELECT 1 FROM hub.task t WHERE t.org_id = w.org_id AND t.topic_id = w.topic_id AND t.status_id = s.id"
    " LIMIT 1) IS NOT NULL"
    " ORDER BY s.id) AS statuses) g"
    " WHERE w.org_id = %(org)s AND w.topic_id = %(topic)s AND cardinality(g.statuses) > 0" + _UPSERT
)
"""The move of one topic's statuses among `candidates` (what `held` read before, outside every lock) that its
organization's tasks still hold - one probe per status -, that are no live status of the topic's workflow and that no
running or failed move of the topic names, joined into the topic's move as a change does (`_UPSERT`), under the person
who last changed the topic's workflow. No row when there is none. It runs with the topic's configuration rows held
(`_hold_reconciled`), so it decides by the configuration as committed and no write of it commits beside it."""


def _hold_reconciled(connection: Connection, org: UUID, topic: UUID) -> None:
    """Hold the configuration a pass of the reconciliation decides by for `topic` of `org` - the rows a step holds
    (`_hold_configuration`): the topic's row of `hub.topic_workflow` and the row of its workflow, `FOR SHARE` until
    the topic's commit. Every write that changes where a task of the topic goes holds one of them `FOR UPDATE` first,
    so none commits beside the pass's upsert, which therefore reads the configuration as committed rather than as its
    snapshot saw it before such a write. A row a write holds longer than the transaction's `lock_timeout`
    (`ROW_LOCK_WAIT_MS`) ends the pass before the topic, which the next pass looks at again."""
    found = connection.execute(
        "SELECT workflow_id FROM hub.topic_workflow WHERE org_id = %s AND topic_id = %s FOR SHARE", (org, topic)
    ).fetchone()
    if found is not None and found[0] is not None:
        connection.execute("SELECT 1 FROM hub.workflow WHERE id = %s FOR SHARE", (found[0],))


_SCAN_PLACE = (
    "INSERT INTO hub.topic_move_scan (id, org_id, topic_id, at, round_at, settled_at, failures, passed_over)"
    " VALUES (1, %(org)s, %(topic)s, %(at)s, %(round_at)s, %(settled_at)s, %(failures)s, %(passed_over)s)"
    " ON CONFLICT (id) DO UPDATE SET org_id = EXCLUDED.org_id, topic_id = EXCLUDED.topic_id, at = EXCLUDED.at,"
    " round_at = EXCLUDED.round_at, settled_at = EXCLUDED.settled_at, failures = EXCLUDED.failures,"
    " passed_over = EXCLUDED.passed_over"
)
ROUND_START_SQL = (
    "SELECT least(clock_timestamp(), (SELECT min(a.xact_start) FROM pg_catalog.pg_stat_activity a"
    " WHERE a.datname = current_database() AND a.backend_type = 'client backend' AND a.pid <> pg_backend_pid()"
    " AND a.xact_start IS NOT NULL))"
)
"""The start of a round of the reconciliation by the database's clock: now, or the start of the oldest transaction of
the hub's role that is still open, whichever is earlier - so every transaction that began before it had ended when the
round began, and the round's reads see what it wrote (`reconciled`)."""


@dataclass(frozen=True)
class Round:
    """The state of the round of the reconciliation (`hub.topic_move_scan`): the topics of this pass, the place they
    follow, the start of the round and of the last round that went over every topic, the passes in a row that failed
    at the first of them, and whether the round passed over a topic."""

    topics: list[tuple[UUID, UUID]]
    round_at: datetime | None
    settled_at: datetime | None
    place: tuple[UUID | None, UUID | None] = (None, None)
    failures: int = 0
    passed_over: bool = False


def _next_topics(connection: Connection) -> Round:
    """The next `SCAN_TOPICS` topics of the round after its place (`hub.topic_move_scan`), in the order of the key of
    `hub.topic_workflow`; from the first topic when it has none, which starts a round (`ROUND_START_SQL`)."""
    place = connection.execute(
        "SELECT org_id, topic_id, round_at, settled_at, failures, passed_over FROM hub.topic_move_scan WHERE id = 1"
    ).fetchone()
    settled = None if place is None else cast(datetime | None, place[3])
    failures = 0 if place is None else int(place[4])
    if place is None or place[1] is None or place[2] is None:
        (started,) = cast(tuple[datetime], connection.execute(ROUND_START_SQL).fetchone())
        found = connection.execute(
            "SELECT org_id, topic_id FROM hub.topic_workflow ORDER BY org_id, topic_id LIMIT %s", (SCAN_TOPICS,)
        )
        topics = [(cast(UUID, row[0]), cast(UUID, row[1])) for row in found.fetchall()]
        return Round(topics, started, settled, failures=failures)
    found = connection.execute(
        "SELECT org_id, topic_id FROM hub.topic_workflow WHERE (org_id, topic_id) > (%s, %s)"
        " ORDER BY org_id, topic_id LIMIT %s",
        (place[0], place[1], SCAN_TOPICS),
    )
    topics = [(cast(UUID, row[0]), cast(UUID, row[1])) for row in found.fetchall()]
    return Round(
        topics, cast(datetime, place[2]), settled, (place[0], place[1]), failures=failures, passed_over=bool(place[5])
    )


def _reconcile_topic(context: Any, org: UUID, topic: UUID) -> int:
    """The pass of `reconcile` at one topic: the statuses its tasks hold, read outside every lock (`held`, one probe
    per status, each its own statement: a probe may step over the dead index entries of its status), and, when there are
    some, the topic's move recorded in a transaction of its own that holds the topic's configuration rows and waits for
    no lock longer than `ROW_LOCK_WAIT_MS` (`_hold_reconciled`, `RECONCILE_SQL`). The moves it recorded; a failure is
    the caller's."""
    with context.pool.connection() as connection:
        candidates = held(connection, org, topic)
    if not candidates:
        return 0
    with transaction(context.pool) as connection:
        connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (f"{ROW_LOCK_WAIT_MS}ms",))
        _hold_reconciled(connection, org, topic)
        found = connection.execute(
            RECONCILE_SQL + " RETURNING 1",
            {"org": org, "topic": topic, "now": context.clock(), "candidates": candidates},
        )
        return len(found.fetchall())


def _keep_place(context: Any, row: dict[str, Any]) -> None:
    """Write the place of the round (`_SCAN_PLACE`) in a transaction of its own that waits for no lock longer than
    `ROW_LOCK_WAIT_MS`. A failure is logged, never raised: the next pass looks at the same topics again."""
    try:
        with transaction(context.pool) as connection:
            connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (f"{ROW_LOCK_WAIT_MS}ms",))
            connection.execute(_SCAN_PLACE, row)
    except Exception as error:
        level = logging.WARNING if isinstance(error, _TRANSIENT) else logging.ERROR
        LOG.log(level, "workflows.moves: the place of the reconciliation was not kept: %s", type(error).__name__)


def reconcile(context: Any) -> int:
    """One pass of the round over every topic (module docstring, "Statuses no move names"): the next `SCAN_TOPICS`
    topics after its place, each read outside every lock (`held`) and, when it holds a status, recorded in a
    transaction of its own that holds the topic's configuration rows and waits for no lock longer than
    `ROW_LOCK_WAIT_MS` (`_hold_reconciled`, `RECONCILE_SQL`), and then the place of the last topic it looked at - none
    once it reached the last topic, so the next pass starts again at the first. A topic whose read or transaction
    failed ends the pass before it: the place stays at the topic before, and the next pass looks at it again, so no
    topic is lost; a pass a crash ended looks at its topics again, which records nothing twice. The round never ends: a
    status no move names may come up at any time while the previous code runs. The moves it recorded."""
    with context.pool.connection() as connection:
        current = _next_topics(connection)
    topics = current.topics
    recorded = 0
    reached: tuple[UUID | None, UUID | None] | None = None
    passed_over = current.passed_over
    failed = False
    for index, (org, topic) in enumerate(topics):
        if index == 0 and current.failures >= FAILURES_MAX:
            # the topic failed every pass that came to it: passed over, so the round goes on; it does not settle
            LOG.error(
                "workflows.moves: the reconciliation passes over the topic %s of the organization %s after %d failed"
                " passes",
                topic,
                org,
                current.failures,
            )
            passed_over = True
            reached = (org, topic)
            continue
        try:
            recorded += _reconcile_topic(context, org, topic)
        except Exception as error:
            if not isinstance(error, _TRANSIENT):
                LOG.error("workflows.moves: the reconciliation of a topic failed with %s", type(error).__name__)
            else:
                LOG.warning("workflows.moves: the reconciliation of a topic waited too long: %s", type(error).__name__)
            failed = True
            break
        reached = (org, topic)
    else:
        if len(topics) < SCAN_TOPICS:
            reached = (None, None)
    ended = reached == (None, None)
    # the place stays before a failed topic; a pass that failed at the first topic after it counts once more
    place = reached if reached is not None else current.place
    failures = (current.failures + 1 if reached is None else 1) if failed else 0
    # the end of the round: it went over every topic, so it is the last settled round (`reconciled`) - unless it passed
    # over one, which the next round looks at again
    row = {
        "org": place[0],
        "topic": place[1],
        "at": context.clock(),
        "round_at": None if ended else current.round_at,
        "settled_at": current.round_at if ended and not passed_over else current.settled_at,
        "failures": failures,
        "passed_over": False if ended else passed_over,
    }
    _keep_place(context, row)
    if recorded:
        LOG.warning("workflows.moves: the reconciliation recorded the moves of %d topics", recorded)
    return recorded


def run(context: Any) -> int:
    """One pass of the job `workflows.moves` (module docstring): the number of tasks it moved (logged when there were
    some). First one pass of the reconciliation (`reconcile`). Fair to every move: a pass goes in rounds, each round one
    step of every due move in turn (`due_moves`, oldest `next_at` first), at most `PASS_STEPS` steps in all; and a step
    that moved tasks puts its move behind the others (`next_at`), so the next round or pass starts with the moves that
    waited. A small move of another organization ends within its first round, whatever a large one recorded before it
    holds."""
    reconcile(context)
    total = steps = 0
    while steps < PASS_STEPS:
        with context.pool.connection() as connection:
            round_moves = due_moves(connection, context.clock(), PASS_STEPS - steps)
        if not round_moves:
            break
        for move in round_moves:
            total += _one_step(context, move)
            steps += 1
            time.sleep(PAUSE_SECONDS)
    if total:
        LOG.info("workflows.moves moved=%d", total)
    return total


# --- the read ---


def reads_moves(connection: Connection, user: UUID, org: UUID) -> bool:
    """Whether `user` reads the moves of `org`: only an admin of the organization (`org:admin`, one statement), who
    alone changes a workflow or retries a move and reads every workgroup of the organization (ADR-058), so the move
    tells the admin of no task the admin cannot read (`answer`, `visible_state`)."""
    return rights.can(connection, user, rights.ORG_ADMIN, org_id=org)


def visible_state(connection: Connection, user: UUID, org: UUID, topic: UUID) -> str | None:
    """The state of the topic's move (`state`) for `user`: None for a caller who is no admin of the organization
    (`reads_moves`), whether the topic had a move or not - invariant 2 (ADR-906 section 12; `answer`)."""
    if not reads_moves(connection, user, org):
        return None
    return state(connection, org, topic)


def answer(connection: Connection, org: UUID, topic: UUID) -> dict[str, Any] | None:
    """The move of `topic` of `org` as `GET /v1/orgs/{org}/topics/{topic}/workflow/move` answers it, None when the topic
    never had one there: the state, when it was requested and ended, how often a step failed in a row and why it
    failed, the tasks it moved (`moved`, of this generation) and the organization's tasks of the topic still to move
    (`pending`, counted through the index `task_topic_status` up to `PENDING_MAX`; `pending_more`: more are left), and
    whether a round of the reconciliation that began after the move's statuses were last added has gone over every
    topic (`reconciled`; before that a task of the topic may hold a status no move names, a write of the previous
    code, which the round records). A
    topic is the `ref` of an organization's event, which another organization may name too: its move and its tasks are
    another organization's.

    Only for an admin of the organization (`reads_moves`, `read`): a move exists only when a change left a task to
    move, so its existence, its state and its times tell of the topic's tasks in every workgroup as much as its figures
    do - invariant 2 (ADR-906 section 12): nothing tells of a task a person cannot read. An admin reads every workgroup
    (ADR-058) and is the only one who changes a workflow or retries a move; every other member reads null, as for a
    topic that never had a move."""
    found = connection.execute(
        "SELECT m.state, m.requested_at, m.finished_at, m.attempts, m.reason, m.moved,"
        " (SELECT count(*) FROM ("
        # the status the move works on: only above its cursor (`step`), never the entries of the tasks it moved
        "SELECT 1 FROM hub.task t WHERE m.cursor_status = ANY(m.statuses) AND t.topic_id = m.topic_id"
        " AND t.status_id = m.cursor_status AND t.id > m.cursor AND t.org_id = m.org_id"
        # and the tasks of it a step passed over below the cursor (`skipped`), by their keys
        " UNION ALL SELECT 1 FROM hub.task t WHERE m.cursor_status = ANY(m.statuses) AND t.id = ANY(m.skipped)"
        " AND t.topic_id = m.topic_id AND t.status_id = m.cursor_status AND t.org_id = m.org_id"
        " UNION ALL SELECT 1 FROM hub.task t WHERE t.topic_id = m.topic_id"
        " AND t.status_id = ANY(array_remove(m.statuses, m.cursor_status)) AND t.org_id = m.org_id LIMIT %s) p),"
        # whether a round that began after the move's statuses were last added went over every topic (`reconcile`)
        " coalesce((SELECT c.settled_at > m.noted_at FROM hub.topic_move_scan c WHERE c.id = 1), false)"
        " FROM hub.topic_move m WHERE m.topic_id = %s AND m.org_id = %s",
        (PENDING_MAX + 1, topic, org),
    ).fetchone()
    if found is None:
        return None
    current, requested, finished, attempts, reason, moved, pending, reconciled = found
    return {
        "state": current,
        "requested_at": format_time(requested),
        "finished_at": None if finished is None else format_time(finished),
        "attempts": attempts,
        "reason": reason,
        "moved": moved,
        "pending": min(int(pending), PENDING_MAX),
        "pending_more": int(pending) > PENDING_MAX,
        "reconciled": bool(reconciled),
    }


def read(connection: Connection, user: UUID, org: UUID, topic: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/workflow/move` for a member of the organization (`404 not_found` for an
    unknown topic); the move only for an admin of the organization, null for every other member (`answer`)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    if not reads_moves(connection, user, org):
        return {"topic_id": str(topic), "move": None}
    return {"topic_id": str(topic), "move": answer(connection, org, topic)}


# --- the retry ---


MOVE_NOT_FAILED = "move_not_failed"
"""`detail.reason` of `409 conflict` for a retry of a move that did not end `failed`: a running one is being worked by
the job, a done one needs nothing."""
RETRY_ACTION = "topic.move_retry"
"""The audit action of a retry: which admin took which topic's failed move up again (its detail: the reason it had
failed with and the new generation)."""


def retry(connection: Connection, user: UUID, org: UUID, topic: UUID, *, now: datetime) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/topics/{topic}/workflow/move/retry`: the failed move of `topic` taken up again, answered as
    `GET …/workflow/move` answers it.

    The right is the one of the change (`org:admin`), judged before any lock; an unknown topic, and a topic that never
    had a move, is `404 not_found`; a move that did not end `failed` is `409 conflict` with `MOVE_NOT_FAILED`. An admin
    reads every workgroup of the organization (ADR-058), so neither answer tells of a task the caller cannot read
    (invariant 2; `answer`). Under the
    organization's lock of the configuration - which every change takes first - and the move's row, the failed row
    becomes a new running move of the same statuses, due now, the failed steps in a row 0, a new `generation`,
    requested by the admin who retries; then its audit row (`RETRY_ACTION`). No task is written here: the request does
    not grow with the topic. Two retries at once take the move up once; a change that holds the lock first leaves a
    running move, and the retry is refused."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    _lock_org(connection, org)
    done = connection.execute(
        "UPDATE hub.topic_move m SET state = 'running', attempts = 0, reason = NULL, finished_at = NULL, next_at = %s,"
        " requested_at = %s, requested_by = %s, moved = 0, generation = m.generation + 1, noted_at = now()"
        " FROM (SELECT topic_id, reason FROM hub.topic_move WHERE topic_id = %s AND org_id = %s AND state = 'failed'"
        " FOR UPDATE) o WHERE m.org_id = %s AND m.topic_id = o.topic_id RETURNING o.reason, m.generation",
        (now, now, user, topic, org, org),
    ).fetchone()
    if done is None:
        found = connection.execute(
            "SELECT 1 FROM hub.topic_move WHERE topic_id = %s AND org_id = %s", (topic, org)
        ).fetchone()
        if found is None:
            raise HubError("not_found")
        raise HubError("conflict", detail={"reason": MOVE_NOT_FAILED})
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=RETRY_ACTION,
            result="ok",
            org_id=org,
            target_kind="topic",
            target_id=str(topic),
            detail={"reason": done[0], "generation": done[1]},
        ),
    )
    return {"topic_id": str(topic), "move": answer(connection, org, topic)}
