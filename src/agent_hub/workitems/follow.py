"""The sub-tasks that follow their parent to another topic, after the request (ADR-906 section 2; ADR-1191, rule E-87;
inventory V39; owner decision of 2026-12-22).

A move of a task to another topic takes its sub-tasks with it. `PUT /v1/tasks/{task}/fields` answers first: it writes
the parent and records the follow in its own transaction (`defer` before its update, `record` after it, one row of
`hub.task_follow` per parent, migration `20261222125420_task_follow`), so a crash between the request and the job loses
nothing. The job `workitems.follow` (`run`) gives the sub-tasks the parent's topic in steps, each with its audit row as
the request wrote it before; `read` answers its state to a reader of the parent (`GET /v1/tasks/{task}/follow`). A move
of a task under another epic changes the epic its sub-tasks derive when their rows are read: their frames follow the
same way (`frames`, sent by `frame` once nothing is left to move), because 500 of them read and sent in the request
took it over 100 ms (inventory V39).

**A step** (`step`), in one transaction, in the order of `agent_hub.workitems.store.LOCK_ORDER`: `TREE_LOCK` of the
parent's workgroup, `KEY_LOCK` of its organization, the follow's row, then at most `BATCH` sub-tasks whose topic is not
the parent's (their rows in the order of their IDs, `agent_hub.sessions.taskstate.lock_tasks`), their update - each row
runs its triggers as the request's update ran them: the tree, the key it ends and the one it gets, the status of the new
topic's workflow, the sprint it leaves, the history -, one append of their audit rows `task.fields` (`topic_id`, `cause`
`parent_moved` and every other value the triggers changed, under the requester of the move - the person who moved the
parent, or the hub with the rule and the run whose action moved it -, in the order of the sub-tasks' creation), and
their frames after the commit. The topic is the parent's as the step reads it under `TREE_LOCK`, which every change of
a topic takes (the trigger `task_tree`): a step never moves a sub-task to a topic its parent left. A step that finds no
sub-task left ends the follow (`done`). A step is idempotent - a sub-task that has the parent's topic is never moved
again - and a step rolled back by a crash is done again by the next pass.

**Failures.** A step that fails is rolled back whole. A deadlock, a serialization failure, a lock or statement timeout
and a lost connection are transient: the follow is taken again after a pause (`backoff`), at most `ATTEMPTS_MAX` times
in a row, then it ends `failed` with the reason `attempts_exhausted`; a step that moves sub-tasks, or the end of the
follow, sets the failed steps in a row (`attempts`) back to 0, and a failure counts only against the follow it was a
step of, never against a new one a move of the parent started meanwhile. A topic whose key numbers ran out ends it at
once,
`failed` with `keys_exhausted` (the request refuses a move whose sub-tasks do not fit, `room`, so only numbers another
task took meanwhile run out). A failed follow leaves the remaining sub-tasks in their topic; a new move of the parent
starts a new follow, and a retry (`retry`, `POST /v1/tasks/{task}/follow/retry`) takes the failed one up again for the
job, under a new `generation` and the person who retries.

**Bounds** (ADR-1191 section 3: a job holds no lock a call waits for beyond the bound). A step moves at most `BATCH`
sub-tasks, so it holds the workgroup's lock of its trees for the time of `BATCH` rows; the frames go out in chunks of
`FRAMES_CHUNK` without a lock; the job pauses `PAUSE_SECONDS` after each step and chunk, so its work never takes a
core in one stretch from the requests of the same process; a pass makes at most `PASS_STEPS` steps; the job runs every
`INTERVAL_SECONDS`. The job runs whatever the feature `work_management` says:
it finishes a write the hub already answered (ADR-1191 section 6: a repair is never behind a feature switch), and its
rows exist only after a move of a parent with sub-tasks.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import append_audits
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, RULE_RUN, Actor, TaskRow, audit, audit_row, lock_tasks
from agent_hub.tasks.fields import STATUS_KEPT
from agent_hub.tasks.links import readable_task
from agent_hub.workitems import store

LOG = logging.getLogger("agent_hub.workitems")
Connection = psycopg.Connection[Any]

BATCH = 10
"""The sub-tasks one step moves at most: the time the step holds the workgroup's lock of its trees, which a request of
the workgroup's hierarchy waits for. Measured on a work VM of one core with the job beside the requests (inventory
V39): a step of 50 held it up to 137 ms, so 10."""
PASS_STEPS = 50
"""The steps of one pass: at most 500 sub-tasks, one parent of `CHILDREN_MAX`."""
FRAMES_CHUNK = 50
"""The frames of sub-tasks read and sent at once (`frame`)."""
PAUSE_SECONDS = 0.01
"""The pause after each step and each chunk of frames: the job runs in the hub's process, and its work in one stretch
took a share of a core that a request waited for (a request over 100 ms beside 500 frames read at once, measured on a
work VM of one core; inventory V39)."""
INTERVAL_SECONDS = 1.0
"""The time between two passes: the sub-tasks of a move start to follow within a second."""
ATTEMPTS_MAX = 5
"""The failed steps of a follow in a row after which it ends `failed` (`attempts_exhausted`); the CHECK of
`hub.task_follow.attempts` holds the same value."""
BACKOFF_SECONDS = (1, 2, 4, 8)
"""The pause after the first, second, ... failed step of a follow."""
SETTING = "hub.subtask_follow"
"""The setting that names the task whose move the trigger `task_subtask_topic` leaves to this job."""
RUNNING, DONE, FAILED = "running", "done", "failed"
KEYS_EXHAUSTED, ATTEMPTS_EXHAUSTED = store.KEYS_EXHAUSTED, "attempts_exhausted"
PARENT_MOVED = "parent_moved"
"""`cause` of the audit row of a sub-task that followed its parent to another topic."""
FOLLOWED = ("status", "status_id", "resolution_id", "key_number", "sprint_id")
VALUES = (
    "t.status, t.status_id, t.resolution_id,"
    " (SELECT k.number FROM hub.task_key k WHERE k.task_id = t.id AND k.ended_at IS NULL), t.sprint_id"
)
"""The values of `FOLLOWED` of a task `t`, in their order: what the triggers change with a move."""
_SUBTASK = "t.parent_id = %s AND hub.task_level(t.issue_type, t.type_id) = 'subtask'"
_PENDING = f"SELECT t.id FROM hub.task t WHERE {_SUBTASK} AND t.topic_id IS DISTINCT FROM %s ORDER BY t.id LIMIT %s"
"""The next sub-tasks of a step: those whose topic is not the parent's, in the order of their IDs."""
_TRANSIENT = (
    psycopg.errors.DeadlockDetected,
    psycopg.errors.SerializationFailure,
    psycopg.errors.LockNotAvailable,
    psycopg.errors.QueryCanceled,
    psycopg.OperationalError,
)


# --- the request ---


def subtasks_off_topic(connection: Connection, task: UUID, topic: UUID | None) -> int:
    """How many sub-tasks of `task` do not have `topic`: those a move to it leaves to the job."""
    found = connection.execute(
        f"SELECT count(*) FROM hub.task t WHERE {_SUBTASK} AND t.topic_id IS DISTINCT FROM %s", (task, topic)
    ).fetchone()
    return int(cast(tuple[int], found)[0])


def defer(connection: Connection, task: UUID) -> None:
    """The trigger `task_subtask_topic` leaves the sub-tasks of the move of `task` in this transaction to the job."""
    connection.execute("SELECT set_config(%s, %s, true)", (SETTING, str(task)))


def room(connection: Connection, org: UUID, topic: UUID | None, count: int) -> None:
    """A move that leaves `count` sub-tasks to the job is refused like the move of the triggers before it (`409
    conflict`, `keys_exhausted`) when `topic` of the organization `org` has keys and fewer than `count` numbers left
    after the request's own task got its number. The caller holds `KEY_LOCK` (`store.LOCK_ORDER`, step 2), so nothing
    numbers meanwhile."""
    if topic is None or count == 0:
        return
    found = connection.execute(
        "SELECT last FROM hub.topic_key_counter WHERE org_id = %s AND topic_id = %s", (org, topic)
    ).fetchone()
    if found is not None and int(found[0]) + count > store.KEY_NUMBER_MAX:
        raise HubError("conflict", detail={"reason": KEYS_EXHAUSTED})


def record(
    connection: Connection, task: TaskRow, topic: UUID | None, actor: Actor, now: datetime, *, frames: bool
) -> None:
    """The follow of the request's move of `task` (module docstring), whose topic is `topic` now: a new `running`
    follow in place of the parent's earlier one, which a running job step cannot hold now (the request holds
    `TREE_LOCK`); `frames`: the move put the task under another epic, so the job sends the sub-tasks' frames (frames
    an earlier follow still owes stay owed). Each follow has a `generation` one above the follow it replaces: the
    exact identity the job's ends and failures are guarded by (`ended`, `failed`). The setting is cleared, so no later
    update of the transaction leaves sub-tasks behind.

    The requester is the actor of the move (`requester`): a person, or the hub when an automation rule's action moved
    the parent - then with the rule and the run (`RULE_RUN`), which the job writes into the sub-tasks' rows as the
    engine writes them into its own (migration `20261222223457_task_follow_requester`)."""
    kind, person, rule, run = requester(actor)
    connection.execute(
        "INSERT INTO hub.task_follow (task_id, org_id, wg_id, topic_id, requested_kind, requested_by, rule_id, run_id,"
        " requested_at, state, attempts, next_at, finished_at, reason, frames, generation)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'running', 0, %s, NULL, NULL, %s, 1)"
        " ON CONFLICT (task_id) DO UPDATE SET topic_id = EXCLUDED.topic_id,"
        " requested_kind = EXCLUDED.requested_kind, requested_by = EXCLUDED.requested_by,"
        " rule_id = EXCLUDED.rule_id, run_id = EXCLUDED.run_id,"
        " requested_at = EXCLUDED.requested_at, state = 'running', attempts = 0, next_at = EXCLUDED.next_at,"
        " finished_at = NULL, reason = NULL, generation = hub.task_follow.generation + 1,"
        " frames = EXCLUDED.frames OR (hub.task_follow.state = 'running' AND hub.task_follow.frames)",
        (task.id, task.org_id, task.wg_id, topic, kind, person, rule, run, now, now, frames),
    )
    connection.execute("SELECT set_config(%s, '', true)", (SETTING,))


def requester(actor: Actor) -> tuple[str, UUID | None, UUID | None, UUID | None]:
    """`(requested_kind, requested_by, rule_id, run_id)` of a follow the move of `actor` records: the hub with the rule
    and the run whose action moved the parent (a rule is no person, ADR-906 section 8), else the person who moved it."""
    if actor.kind == HUB.kind:
        running = RULE_RUN.get()
        return (HUB.kind, None, *(running if running is not None else (None, None)))
    return ("user", actor.id, None, None)


def has_subtasks(connection: Connection, task: UUID) -> bool:
    """Whether `task` has sub-tasks (the index `task_parent`)."""
    found = connection.execute(f"SELECT 1 FROM hub.task t WHERE {_SUBTASK} LIMIT 1", (task,)).fetchone()
    return found is not None


def running(connection: Connection, task: UUID) -> bool:
    """Whether the sub-tasks of `task` are still following it."""
    found = connection.execute(
        "SELECT 1 FROM hub.task_follow WHERE task_id = %s AND state = 'running'", (task,)
    ).fetchone()
    return found is not None


def unfinished(connection: Connection, task: UUID) -> bool:
    """Whether the last follow of `task` did not end `done`: it runs, or it failed. A move of the task then records a
    new follow even when no sub-task is off its new topic, so a failed one never stays the answer after a move."""
    found = connection.execute(
        "SELECT 1 FROM hub.task_follow WHERE task_id = %s AND state IN ('running', 'failed')", (task,)
    ).fetchone()
    return found is not None


def settled(connection: Connection, task: UUID, now: datetime) -> None:
    """The follow the request just recorded ends `done` at once when nothing is left to move and no frames are owed:
    within the request, one statement, whatever the number of sub-tasks."""
    connection.execute(
        "UPDATE hub.task_follow SET state = 'done', finished_at = %s WHERE task_id = %s AND state = 'running'"
        " AND NOT frames",
        (now, task),
    )


# --- the job ---


@dataclass(frozen=True)
class Follow:
    """A follow the job takes, as `due` read it before any lock: the parent and its place, which never change for a
    task, and `generation`, the exact identity of that follow (a new move of the parent replaces the row with the next
    generation, `record`). Who moved the parent and the failed steps in a row are read under the row's lock (`step`,
    `failed`), never from here: a move that commits between `due` and the lock replaces both."""

    task_id: UUID
    org_id: UUID
    wg_id: UUID
    generation: int


def due(connection: Connection, now: datetime) -> Follow | None:
    """The running follow whose turn it is (the oldest `next_at`), None when none is."""
    found = connection.execute(
        "SELECT task_id, org_id, wg_id, generation FROM hub.task_follow"
        " WHERE state = 'running' AND next_at <= %s ORDER BY next_at, task_id LIMIT 1",
        (now,),
    ).fetchone()
    return None if found is None else Follow(*found)


def step(connection: Connection, follow: Follow, now: datetime, effects: Effects) -> int | None:
    """One step of `follow` (module docstring): the number of sub-tasks it moved, 0 when none is left to move but
    their frames are owed (`frame`), None when the follow ended (or another pass ended it meanwhile, or it is not due
    any more). Everything it acts on is read under its locks: the follow as it is now - who moved the parent last,
    whether frames are owed, the failed steps in a row -, the parent's topic, the sub-tasks; a move that committed
    after `due` read the follow is the one the step carries out, under that move's requester: its person, or the hub
    with the rule and the run whose action moved the parent (`record`). A step that moves sub-tasks or ends the follow
    is a step that did not fail: the failed steps in a row are 0 again."""
    store.lock_tree(connection, follow.wg_id)
    store.lock_keys(connection, follow.org_id)
    held = connection.execute(
        "SELECT frames, requested_kind, requested_by, rule_id, run_id, attempts FROM hub.task_follow"
        " WHERE task_id = %s AND state = 'running' AND next_at <= %s FOR UPDATE",
        (follow.task_id, now),
    ).fetchone()
    if held is None:
        return None
    frames, kind, requested_by, rule, run, attempts = held
    parent = connection.execute("SELECT topic_id FROM hub.task WHERE id = %s", (follow.task_id,)).fetchone()
    topic = cast(UUID | None, cast(tuple[Any], parent)[0])
    batch = [row[0] for row in connection.execute(_PENDING, (follow.task_id, topic, BATCH)).fetchall()]
    if not batch:
        if frames:
            # not yet a success: the frames may still fail (`frame`), and their failures count in a row
            return 0
        connection.execute(
            "UPDATE hub.task_follow SET state = 'done', attempts = 0, finished_at = %s WHERE task_id = %s",
            (now, follow.task_id),
        )
        return None
    if attempts:
        connection.execute("UPDATE hub.task_follow SET attempts = 0 WHERE task_id = %s", (follow.task_id,))
    lock_tasks(connection, batch)
    before = _values(connection, batch)
    settled = _settled(connection, batch)
    connection.execute(
        "UPDATE hub.task t SET topic_id = %s,"
        " status_id = CASE WHEN s.id IS NULL THEN t.status_id ELSE s.target END"
        " FROM unnest(%s::uuid[]) AS b(id) LEFT JOIN unnest(%s::uuid[], %s::uuid[]) AS s(id, target) ON s.id = b.id"
        " WHERE t.id = b.id",
        (topic, batch, list(settled), list(settled.values())),
    )
    moved = connection.execute(
        f"SELECT t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, {VALUES} FROM hub.task t"
        " WHERE t.id = ANY(%s::uuid[]) ORDER BY t.created_at, t.id",
        (batch,),
    ).fetchall()
    actor = Actor(kind, requested_by)
    head: dict[str, Any] = {"topic_id": None if topic is None else str(topic), "cause": PARENT_MOVED}
    if rule is not None:
        # a rule's move: its rows name the rule and the run, as the engine's own rows do (`audit_row`, `RULE_RUN`)
        head |= {"rule_id": str(rule), "run_id": str(run)}
    append_audits(
        connection,
        [
            audit_row(
                actor,
                "task.fields",
                TaskRow(*row[:6]),
                now,
                detail={**head, **changed(before.get(row[0]), tuple(row[6:]), keep_status=True)},
            )
            for row in moved
        ],
    )
    framed = rows.tasks_json(connection, batch)
    for row in moved:
        effects.org_frame(row[1], "task", framed.get(row[0]) or {})
    return len(batch)


def frame(context: Any, follow: Follow) -> None:
    """The frames of the sub-tasks of `follow` whose parent moved under another epic, then its end: their frames in
    chunks of `FRAMES_CHUNK`, each read in one statement and sent at once, with a pause after each, and no lock of the
    trees or of their rows - a frame takes no write -; then the end, only while nothing is left to move (a move of the
    parent meanwhile left work to the next pass, which sends the frames again)."""
    with context.pool.connection() as connection:
        children = connection.execute(
            f"SELECT t.id, t.org_id FROM hub.task t WHERE {_SUBTASK} ORDER BY t.created_at, t.id", (follow.task_id,)
        ).fetchall()
    for start in range(0, len(children), FRAMES_CHUNK):
        chunk = children[start : start + FRAMES_CHUNK]
        effects = Effects()
        with context.pool.connection() as connection:
            framed = rows.tasks_json(connection, [child for child, _org in chunk])
        for child, org in chunk:
            effects.org_frame(org, "task", framed.get(child) or {})
        effects.flush()
        time.sleep(PAUSE_SECONDS)
    with transaction(context.pool) as connection:
        ended(connection, follow, context.clock())


def ended(connection: Connection, follow: Follow, now: datetime) -> None:
    """The end of `follow` once its frames are sent: only while it is still the follow whose frames were sent
    (`generation`), still owes them, and nothing is left to move. Three statements, in this order, in the caller's
    transaction (READ COMMITTED, the hub's default): the follow's row `FOR UPDATE` with its identity - a new move of
    the parent writes that row in its own transaction (`record`), so once the lock is granted every such move has
    committed or waits for this transaction -; then, in a new statement and so on a snapshot taken after the lock, the
    sub-tasks off the parent's topic; then the end. Only one path leaves sub-tasks off their parent's topic: a move of
    the parent that names it in `hub.subtask_follow`, and that move writes the follow's row in the same transaction.
    Every other write keeps a sub-task on its parent's topic - the trigger `task_tree` repairs it for every writer that
    changes a hierarchy column, a plain write of a sub-task changes no topic, a move of the parent by the previous hub
    code takes its sub-tasks along in the same update -, so nothing between the check and the end makes it untrue. It
    takes no lock of the trees, as the frames before it; the row lock lasts two short reads and one write, less than
    a step holds it."""
    held = connection.execute(
        "SELECT 1 FROM hub.task_follow WHERE task_id = %s AND generation = %s AND state = 'running' AND frames"
        " FOR UPDATE",
        (follow.task_id, follow.generation),
    ).fetchone()
    if held is None:
        return
    left = connection.execute(
        f"SELECT 1 FROM hub.task t JOIN hub.task p ON p.id = %s WHERE {_SUBTASK}"
        " AND t.topic_id IS DISTINCT FROM p.topic_id LIMIT 1",
        (follow.task_id, follow.task_id),
    ).fetchone()
    if left is not None:
        # a move left sub-tasks behind: the next pass moves them first, then sends the frames again
        return
    connection.execute(
        "UPDATE hub.task_follow SET state = 'done', frames = false, attempts = 0, finished_at = %s WHERE task_id = %s",
        (now, follow.task_id),
    )


SETTLE_ROUNDS = 3
"""The reads of the sub-tasks' workflows `_settled` makes at most: a change that gave a topic another workflow between
the read and the lock is seen by the next read."""


def _settled(connection: Connection, batch: list[UUID]) -> dict[UUID, UUID | None]:
    """The final status of each sub-task of `batch` whose status a change of configuration left to the job
    `workflows.moves` (an archived status, a status of its topic's earlier workflow), as that job would give it
    (`agent_hub.workflows.store.final_status`): only the sub-tasks whose final status is not their own. The step gives
    them that status in the update that changes their topic, so the trigger `task_workflow_status` judges the final
    status in the new topic - an own, non-default status of the new topic's workflow stays, anything else is the
    default status - and a sub-task ends where a move of both changes in one go takes it, whichever job comes first
    (before, a follow that came first left a sub-task whose status was archived in the default status, the move first
    in the successor).

    The configuration is read under the rows of the workflows the sub-tasks' topics use, `FOR SHARE` as a status
    change and a step of the moves hold them (`agent_hub.workflows.moves`), so no archive of a status of them commits
    meanwhile; the sub-tasks' rows are held already (`lock_tasks`), and no change of configuration waits for a task's
    row, so the order task rows, then workflow rows makes no cycle. A topic given another workflow between the read and
    the lock is read again (`SETTLE_ROUNDS`)."""
    from agent_hub.workflows.store import final_status  # noqa: PLC0415 - the workflows area imports the tasks area

    held: set[UUID] = set()
    found: list[tuple[Any, ...]] = []
    for _ in range(SETTLE_ROUNDS):
        found = connection.execute(
            "SELECT t.id, t.org_id, t.topic_id, t.status_id, w.workflow_id FROM hub.task t"
            " LEFT JOIN hub.topic_workflow w ON w.org_id = t.org_id AND w.topic_id = t.topic_id"
            " WHERE t.id = ANY(%s::uuid[]) AND t.topic_id IS NOT NULL AND t.status_id IS NOT NULL",
            (batch,),
        ).fetchall()
        needed = sorted({cast(UUID, row[4]) for row in found if row[4] is not None} - held)
        if not needed:
            break
        connection.execute(
            "SELECT 1 FROM hub.workflow WHERE id = ANY(%s::uuid[]) ORDER BY id FOR SHARE", (needed,)
        ).fetchall()
        held.update(needed)
    finals: dict[tuple[UUID, UUID, UUID], UUID | None] = {}
    settled: dict[UUID, UUID | None] = {}
    for task, org, topic, status, _workflow in found:
        key = (cast(UUID, org), cast(UUID, topic), cast(UUID, status))
        if key not in finals:
            finals[key] = final_status(connection, *key)
        if finals[key] != status:
            settled[cast(UUID, task)] = finals[key]
    return settled


def _values(connection: Connection, tasks: list[UUID]) -> dict[UUID, tuple[Any, ...]]:
    found = connection.execute(f"SELECT t.id, {VALUES} FROM hub.task t WHERE t.id = ANY(%s::uuid[])", (tasks,))
    return {row[0]: tuple(row[1:]) for row in found.fetchall()}


def changed(before: tuple[Any, ...] | None, after: tuple[Any, ...], *, keep_status: bool = False) -> dict[str, Any]:
    """Each value of `FOLLOWED` - the status code, `status_id`, `resolution_id`, `key_number`, `sprint_id` - that
    differs between `before` and `after`, with its new value (IDs as text). `keep_status`: an own `status_id` also
    when the move kept it, so the audit alone tells the status after the move, then with `status_kept` (as
    `agent_hub.tasks.fields.update` names it for the moved task itself; the reports' projection, ADR-906 section 7,
    WM-12), which tells a kept status from a changed one."""
    found: dict[str, Any] = {}
    for name, old, value in zip(FOLLOWED, before or (None,) * len(FOLLOWED), after, strict=True):
        if old != value or (keep_status and name == "status_id" and value is not None):
            found[name] = value if name in ("status", "key_number") or value is None else str(value)
            if old == value:
                found[STATUS_KEPT] = True
    return found


def backoff(attempts: int) -> timedelta:
    """The pause before the next step of a follow that failed `attempts` times in a row."""
    return timedelta(seconds=BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1])


def failed(connection: Connection, follow: Follow, now: datetime, reason: str | None) -> None:
    """A step of `follow` failed (`reason`: a final reason, None for a transient failure): the follow is taken again
    after its pause, or ends `failed` with its reason. Only the follow `due` read counts the failure (`generation`):
    a move of the parent that replaced it meanwhile started a new follow, which this failure does not touch. The
    failed steps in a row are read under the row's lock and raised in the statement itself."""
    found = connection.execute(
        "SELECT attempts FROM hub.task_follow WHERE task_id = %s AND state = 'running' AND generation = %s FOR UPDATE",
        (follow.task_id, follow.generation),
    ).fetchone()
    if found is None:
        return
    attempts = int(found[0]) + 1
    if reason is None and attempts < ATTEMPTS_MAX:
        connection.execute(
            "UPDATE hub.task_follow SET attempts = attempts + 1, next_at = %s WHERE task_id = %s",
            (now + backoff(attempts), follow.task_id),
        )
        return
    connection.execute(
        "UPDATE hub.task_follow SET state = 'failed', attempts = LEAST(attempts + 1, %s), finished_at = %s,"
        " reason = %s WHERE task_id = %s",
        (ATTEMPTS_MAX, now, reason or ATTEMPTS_EXHAUSTED, follow.task_id),
    )


def _reason(error: Exception) -> str | None:
    """The final reason of a failed step, None for a transient failure."""
    if isinstance(error, psycopg.errors.CheckViolation) and error.diag.constraint_name == "task_key_exhausted":
        return KEYS_EXHAUSTED
    return None


def run(context: Any) -> int:
    """One pass of the job `workitems.follow` (module docstring): the number of sub-tasks it moved (logged when there
    were some)."""
    total = 0
    for _ in range(PASS_STEPS):
        with context.pool.connection() as connection:
            follow = due(connection, context.clock())
        if follow is None:
            break
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                count = step(connection, follow, context.clock(), effects)
            if count == 0:
                # nothing left to move, the frames are owed: after the step, without its locks
                frame(context, follow)
        except Exception as error:
            reason = _reason(error)
            if reason is None and not isinstance(error, _TRANSIENT):
                # no failure a step expects: logged without its text, and counted like a transient one
                LOG.error("workitems.follow: a step failed with %s", type(error).__name__)
            with transaction(context.pool) as connection:
                failed(connection, follow, context.clock(), reason)
            continue
        effects.flush()
        total += count or 0
        time.sleep(PAUSE_SECONDS)
    if total:
        LOG.info("workitems.follow moved=%d", total)
    return total


# --- the read ---


def answer(connection: Connection, task: UUID) -> dict[str, Any] | None:
    """The follow of `task` as `GET /v1/tasks/{task}/follow` answers it, None when its sub-tasks never followed it
    after the request: the state, the topic it was moved to, when, how often a step failed, why it ended `failed`, and
    the sub-tasks of the parent - all of them (`subtasks`) and those without the parent's topic (`pending`). A tree
    lives in one workgroup, so every sub-task counted is one the reader of the parent reads (invariant 2)."""
    found = connection.execute(
        "SELECT f.state, f.topic_id, f.requested_at, f.finished_at, f.attempts, f.reason,"
        f" (SELECT count(*) FROM hub.task t WHERE {_SUBTASK}),"
        f" (SELECT count(*) FROM hub.task t WHERE {_SUBTASK} AND t.topic_id IS DISTINCT FROM p.topic_id)"
        " FROM hub.task_follow f JOIN hub.task p ON p.id = f.task_id WHERE f.task_id = %s",
        (task, task, task),
    ).fetchone()
    if found is None:
        return None
    state, topic, requested, finished, attempts, reason, subtasks, pending = found
    return {
        "state": state,
        "topic_id": None if topic is None else str(topic),
        "requested_at": format_time(requested),
        "finished_at": None if finished is None else format_time(finished),
        "attempts": attempts,
        "reason": reason,
        "subtasks": subtasks,
        "pending": pending,
    }


def read(connection: Connection, user: UUID, task: UUID) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/follow` for a reader of the task (`404 not_found` for anyone else, also for an unknown
    task)."""
    row = readable_task(connection, user, task)
    return {"task_id": str(row.id), "follow": answer(connection, row.id)}


# --- the retry ---


FOLLOW_NOT_FAILED = "follow_not_failed"
"""`detail.reason` of `409 conflict` for a retry of a follow that did not end `failed`: a running one is being worked
by the job, a done one needs nothing."""
RETRY_ACTION = "task.follow_retry"
"""The audit action of a retry: who took which task's failed follow up again (its detail: `retried`)."""
_RETRY = (
    "UPDATE hub.task_follow f SET state = CASE WHEN w.owed THEN 'running' ELSE 'done' END, attempts = 0,"
    " reason = NULL, finished_at = CASE WHEN w.owed THEN NULL ELSE %s END, next_at = %s, requested_at = %s,"
    " requested_kind = 'user', requested_by = %s, rule_id = NULL, run_id = NULL, generation = f.generation + 1"
    " FROM (SELECT o.task_id, o.reason, o.requested_kind, o.rule_id, o.run_id, o.frames OR EXISTS (SELECT 1"
    " FROM hub.task t JOIN hub.task p ON p.id = o.task_id WHERE t.parent_id = o.task_id"
    " AND hub.task_level(t.issue_type, t.type_id) = 'subtask' AND t.topic_id IS DISTINCT FROM p.topic_id) AS owed"
    " FROM hub.task_follow o WHERE o.task_id = %s AND o.state = 'failed' FOR UPDATE OF o) w"
    " WHERE f.task_id = w.task_id RETURNING f.state, w.reason, w.requested_kind, w.rule_id, w.run_id"
)
"""The retry's one write of the follow's row: the failed follow, locked, becomes a new follow of the same move - the
failed steps in a row 0, no reason and no end, due now, a new `generation`, requested by the person who retries
(`user`, no rule, no run; the trigger `task_follow_requester_kind` makes the same of any row that names a person) - or
ends `done` at once when nothing is left to move and no frames are owed (as `settled` ends a follow the request just
recorded). `RETURNING` names the state it left, the reason the follow had failed with and its requester before
(`requested_kind`, and the rule and the run of a rule's follow), which the audit row keeps (`retried`)."""


def retried(state: str, reason: str, kind: str, rule: UUID | None, run: UUID | None) -> dict[str, Any]:
    """The detail of the audit row `task.follow_retry`: the state the retry left, the reason the follow had failed with,
    and who it had been requested by before the person took it over (`from_kind` `user` or `hub`, and for a rule's
    follow the rule and the run, owner's rule: a rule stays traceable when the hub acted for it), IDs and codes only."""
    detail: dict[str, Any] = {"reason": reason, "state": state, "from_kind": kind}
    if rule is not None:
        detail |= {"rule_id": str(rule), "run_id": str(run)}
    return detail


def retry(connection: Connection, user: UUID, task: UUID, *, now: datetime) -> dict[str, Any]:
    """`POST /v1/tasks/{task}/follow/retry` (owner decision: "A retry command of its own for a failed follow job"):
    the failed follow of `task` taken up again, answered as `GET /v1/tasks/{task}/follow` answers it.

    The right is that of a move of the task (`task:write` in its workgroup, which an archived workgroup does not
    give): a caller who does not read the task gets `404 not_found` as for an unknown task (invariant 2), a reader
    without the right `403 forbidden`; both are judged before any lock, so no such caller takes a lock of the
    workgroup. A task whose sub-tasks never followed it answers `404 not_found` alike; a follow that did not end
    `failed` is `409 conflict` with `FOLLOW_NOT_FAILED` (a running one is being worked, a done one needs nothing).

    The order of `agent_hub.workitems.store.LOCK_ORDER`: `TREE_LOCK` of the task's workgroup, then the follow's row in
    the one statement `_RETRY`, then the audit lock with the retry's audit row (`RETRY_ACTION`). `TREE_LOCK` is held
    by every move of the parent until its commit (it records the follow under it) and by every step of the job, and the
    retry reads under it whether any sub-task is still off the parent's topic: the statement's snapshot is taken after
    the lock, so it sees every move that committed, and no move or step commits meanwhile. A move that holds the lock
    first wins - the retry then finds its new `running` follow and is refused -, a retry that holds it first is
    replaced by the move's new follow, and two retries at once take the follow up once. No sub-task is written here:
    the request moves nothing and does not grow with the sub-tasks (ADR-1191 section 3: the job holds `TREE_LOCK` for
    at most `BATCH` sub-tasks, the wait a write of the workgroup's hierarchy has as well).

    A follow failed `keys_exhausted` may be retried as well: unless the topic got numbers back meanwhile, its next step
    fails the same way and it ends `failed` again. Nothing is deleted: the failed follow stays in `hub.row_history`
    (`task_follow_history`, rule E-66), and the audit row names who retried it and who had requested the follow
    before (`retried`: a rule's follow names its rule and run)."""
    row = readable_task(connection, user, task)
    rights.require(connection, user, rights.TASK_WRITE, wg_id=row.wg_id, write=True)
    store.lock_tree(connection, row.wg_id)
    done = connection.execute(_RETRY, (now, now, now, user, row.id)).fetchone()
    if done is None:
        found = connection.execute("SELECT 1 FROM hub.task_follow WHERE task_id = %s", (row.id,)).fetchone()
        if found is None:
            raise HubError("not_found")
        raise HubError("conflict", detail={"reason": FOLLOW_NOT_FAILED})
    audit(connection, Actor("user", user), RETRY_ACTION, row, now, detail=retried(*done))
    return {"task_id": str(row.id), "follow": answer(connection, row.id)}
