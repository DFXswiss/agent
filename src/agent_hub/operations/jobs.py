"""The jobs of the operations area (03-api.md section 12, ADR-027 section 4 `<area>/jobs.py:JOBS`).

`operations.waiting` counts and stores the operations of each device that wait for their start and sends each change to
the open pages (`agent_hub.operations.waiting.run`). What changes the figures wakes it; every `INTERVAL_SECONDS` it
looks for the operations accepted since. It is a job of its own, so a failed pass of the other one never leaves a
backlog unseen.

`operations.expire` runs every `INTERVAL_SECONDS` and ends operations that cannot finish any more:

- `received` for `RECEIVED_LIMIT` (10 min after the session's request time, `created_at`) - `expired` with
  `hub_unreachable` (a registration is decided in its own transaction, so this is a safety net);
- `accepted` for `ACCEPTED_LIMIT` (30 min after the decision) without `executing` - `expired` with `timeout`;
- `executing` for longer than any work of its type takes (ADR-4685) - `expired` with `timeout`: its executor is gone or
  never reported the end, and the task would wait for it forever. The bound is `EXECUTING_LIMIT` (4 h after the hub
  received `executing`; the runner's longest wait, for GitHub's quota, ends within 2 h, and its attempts follow each
  other within seconds), `TEST_LIMIT` (10 h) for a test run (`TEST_TYPES`: the runner attempts it up to four times, each
  with at most 15 min in the queue and 90 min in its VM, beside a wait of 2 h for GitHub's quota, 9 h together), and
  `LONG_LIMIT` (24 h) for the types that wait for a subagent, a person or an ordered machine (`LONG_TYPES`).
  An operation of a task whose working mode has a driver of its own has no such bound, as before (`moded_sql`).

Each expiry wakes the task that waits for the operation (`agent_hub.notifications.steps.operation_ended`). It writes the
operation row (`finished_at`), a transition (`by_id` NULL = the hub), releases the dedupe slot and the review claim
(`reviews.release_ended`, ADR-1145), writes the audit row `operation.expired` (actor: the hub) and, after the commit,
sends the `operation` frame and the signal `operation.finished`. After the expiries of a
transaction the states of their tasks follow (`agent_hub.sessions.taskstate.settle_all`, ADR-4581: a task whose last
running operation expired no longer works) and the attention records of their tasks are refreshed, each once and all
in one pass (`agent_hub.attention.store.refresh_all`, ADR-076): the records depend on the state after all of them, and
one refresh per operation held the audit lock longer than all other writes together (#3049). The task rows are taken
under the audit lock the job holds; only a transaction without that lock can hold one (a job that tries the lock, a
work start, a placement), each for a bounded time and none of them waiting for this job. A later
`operation_transition` of the runner for such an operation is answered by the outbox's state rules
(`agent_hub.outbox.handlers_operation`): `expired` again changes nothing, the real result of one that expired with
`timeout` replaces the expiry and wakes the task once more, and any other step is refused as `rejected`.

After the expiries every pass voids each `pending` Mac booking whose creating `mac.request` ended `expired` or `failed`
(`void_bookings`, ADR-1106: no Mac was booked), so the workgroup can book anew at once and is not blocked until the
booking's end, and ends each open hold of a live booking whose `mac.request` ended so (reason `request_failed`). The
sweep reads the state of the operations, so it is idempotent and catches up after a crash or a failed pass; it runs
after the expiries' commit and their frames and signals, without the audit lock (`agent_hub.macbooking.outbox`
voids the booking of a request the runner ends, in the same outbox item).

Last, every pass compares the stored task states with the derivation (`settle_lagging`, ADR-4581, ADR-4759), of the
tasks that work, wait or are unknown, of those with a running operation, of those with a session that waits or whose
stored meaning is not the one of a resting session and of those with a session on a retired device that is not stored as
ended. The states follow a device or the place of
a test by the signal of that change (`agent_hub.sessions.signals`), at once, also a device whose offline time a
heartbeat cleared (`agent_hub.stream.presence.Heartbeat.returned`); the comparison stands beside that path, settles the
waits whose known end passed, derives again what else it still finds and logs each such task it corrected, once and
after its commit, as a lag it corrected: the signal of the change was still queued, or that path lost it
(`settle_lagging`). It compares the stored task state alone: a resting task
without a running operation whose session is being woken (ADR-4685) changes only its attention record with its device,
is not found here and follows by the signal. It reads without a lock, `PAGE` tasks per statement, and takes the audit
lock with a try only when it found a task. It corrects them in parts, each at once in a transaction of its own with as
many tasks as fit into `HOLD_SECONDS` by the time the part before took, and goes on with the rest after
`RETRY_PAUSE_SECONDS`, so the other writers get the lock in between. A held lock is tried again as below, for at most
`RETRY_SECONDS` since the last part; only then the rest is left to the next pass.

The job searches for overdue operations without any lock (`_due`), served by the partial index `operation_unstarted` of
the operations that wait for their decision or their start and by `operation_executing` of those that execute, and
takes the global audit lock only when it found one (ADR-1191: every audited write of the hub waits for that lock).
Under the lock it reads the found operations again by the same limits (`_expire`), since one may have started or ended
meanwhile.

It takes that lock only with a try (`audit.chain.try_audit_lock`), so the job never waits for the audit lock.
While another transaction holds the lock, the transaction is rolled back (`AuditHeld`) and the job searches and tries
again after `RETRY_PAUSE_SECONDS`, for at most `RETRY_SECONDS` since the pass began or last expired a batch; the pause
is no statement and holds no lock or connection. A pass that still finds the lock held is counted (`HELD`, the log line
`metric agent_operations_expire_held_total`) and leaves the rest to the next pass, `INTERVAL_SECONDS` later.

It takes the audit lock **before** it locks operation rows and skips operation rows another transaction holds
(`FOR UPDATE SKIP LOCKED`), so it never waits for an operation row. The slot of an operation it locked can only
be held by a transaction that holds the audit lock (a registration claiming the slot) or that operation's row (the
outbox base handler), so the job never waits in a cycle. At most `BATCH` operations expire per transaction, so other
writers get the audit lock in between; the job repeats until none is left but those it skipped, which the next pass
finds again.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditHeld, try_audit_lock
from agent_hub.jobs import Job
from agent_hub.macbooking import store as mac_store
from agent_hub.notifications import steps
from agent_hub.operations import reviews, waiting
from agent_hub.operations.steps import FINISHED_SIGNAL, OperationRef, add_transition, audit_step
from agent_hub.outbox.handlers_operation import operation_row
from agent_hub.sessions.derive import ACTIVE_TASK_SQL, CONTINUED_TASK_SQL, moded_sql
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, outdated, settle_all
from agent_hub.sessions.work import RETIRED_SQL, UNSETTLED_SQL

LOG = logging.getLogger("agent_hub.operations")
METRIC = "agent_operations_expire_held_total"
LAGGING_METRIC = "agent_task_state_lagging_total"
"""The log metric of a task whose stored state the comparison of `settle_lagging` had to correct: a lag, whose signal
was still queued or lost."""
INTERVAL_SECONDS = 30.0
RETRY_PAUSE_SECONDS = 0.010
"""The pause before the job tries again while another transaction holds the audit lock (module docstring), and between
two parts of the comparison (`settle_lagging`)."""
RETRY_SECONDS = 1.0
"""How long a pass tries again at most without expiring or comparing anything, more than the longest wait for that lock
seen in production (730 ms, #2705)."""
HOLD_SECONDS = 0.05
"""How long a part of the comparison is to hold the audit lock, its commit included: less than the steps of other jobs
wait for that lock (`agent_hub.audit.chain.BRIEF_WAIT_MS`). The size of a part follows it (`_size`), so a part is
longer only when its tasks take longer than those of the part before, and the next one is smaller then."""
RECEIVED_LIMIT = timedelta(minutes=10)
ACCEPTED_LIMIT = timedelta(minutes=30)
BATCH = 10
"""Operations (bookings) per transaction: every audited writer waits while the job expires them under the audit lock.
Also the most tasks of a part of the comparison, whose size aims at a hold of `HOLD_SECONDS`, a target and no limit."""
HELD = 0
"""The passes of this process that ended because the audit lock stayed held (module docstring)."""
_lock = threading.Lock()
EXECUTING_LIMIT = timedelta(hours=4)
TEST_LIMIT = timedelta(hours=10)
TEST_TYPES = ("test.run",)
"""The type whose attempts together may take longer than `EXECUTING_LIMIT` (`TEST_LIMIT`; a test compares the bound with
the runner's limits)."""
LONG_LIMIT = timedelta(hours=24)
LONG_TYPES = (
    "github.request_connection",
    "human.approval",
    "human.question",
    "mac.request",
    "mail.draft",
    "mail.send",
    "person.request",
    "subagent.instruct",
    "subagent.request",
    "telegram.send",
)
"""The types whose execution waits for a subagent, a person or an ordered machine (`LONG_LIMIT`)."""
CODES = {"received": "hub_unreachable", "accepted": "timeout", "executing": "timeout"}
OVERDUE_SQL = (
    "((state = 'received' AND created_at <= %(received)s) OR (state = 'accepted' AND decided_at <= %(accepted)s))"
)
"""An operation is overdue (`_limits`); the states are literals, so the index `operation_unstarted` serves it."""
LOST_SQL = (
    "(state = 'executing' AND started_at <= %(executing)s AND (started_at <= %(long)s OR type <> ALL(%(long_types)s))"
    " AND (started_at <= %(test)s OR type <> ALL(%(test_types)s))"
    f" AND NOT {moded_sql('hub.operation.task_id')})"
)
"""An operation has been executing for too long (`_limits`); the index `operation_executing` serves it. Not one of a
task whose working mode has a driver of its own (`moded_sql`): it stays as it was."""
DUE_SQL = (
    f"SELECT id FROM hub.operation WHERE {OVERDUE_SQL} AND id <> ALL(%(skipped)s::uuid[])"
    " ORDER BY created_at, id LIMIT %(batch)s"
)
LOST_DUE_SQL = (
    f"SELECT id FROM hub.operation WHERE {LOST_SQL} AND id <> ALL(%(skipped)s::uuid[])"
    " ORDER BY started_at, id LIMIT %(batch)s"
)


def void_bookings(context: Any) -> int:
    """Void every `pending` booking whose creating `mac.request` ended `expired` or `failed`, and end every open hold
    a `mac.request` took that ended so (module docstring); the larger of the two counts, so the caller repeats while
    either filled its batch. A transaction of its own without the audit lock: it writes no audit row and never waits
    for a booking row, since booking rows another transaction holds (every other writer holds the audit lock before such
    a row, "Lock order" of `agent_hub.macbooking.store`) are skipped and found by the next pass; the holds it reads
    itself are skipped the same way. `store.void` of a booking it locked may still wait for the open holder row of that
    booking while another transaction changes it (a member's write or a `mac.request` that holds the audit lock and
    then the holder row, `store.end_holds` of a session or task end): such a wait is short and can form no cycle, since
    that writer either took the booking row before this pass (then this pass skipped the booking) or never takes it."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        rows = connection.execute(
            "SELECT b.id FROM hub.mac_booking b JOIN hub.operation o ON o.id = b.operation_id"
            " WHERE b.state = 'pending' AND o.state IN ('expired', 'failed')"
            " ORDER BY b.created_at, b.id LIMIT %s FOR UPDATE OF b SKIP LOCKED",
            (BATCH,),
        ).fetchall()
        for (booking_id,) in rows:
            booking = mac_store.by_id(connection, booking_id)
            assert booking is not None  # locked above; rows are never deleted
            mac_store.void(connection, booking, now)
        # the open hold a `mac.request` took of a live booking, when that request ended so: the box never reached it;
        # a hold that kept the Mac with the session that held it stays (`NEW_TO_THE_MAC`), and is never read again here
        holds = connection.execute(
            "SELECT h.operation_id FROM hub.mac_booking_holder h JOIN hub.operation o ON o.id = h.operation_id"
            f" WHERE h.unassigned_at IS NULL AND o.state IN ('expired', 'failed') AND {mac_store.NEW_TO_THE_MAC}"
            " ORDER BY h.assigned_at, h.id LIMIT %s FOR UPDATE OF h SKIP LOCKED",
            (BATCH,),
        ).fetchall()
        for (operation_id,) in holds:
            mac_store.end_hold_of_request(connection, operation_id, now)
    return max(len(rows), len(holds))


def _limits(now: datetime) -> dict[str, Any]:
    return {
        "received": now - RECEIVED_LIMIT,
        "accepted": now - ACCEPTED_LIMIT,
        "executing": now - EXECUTING_LIMIT,
        "test": now - TEST_LIMIT,
        "test_types": list(TEST_TYPES),
        "long": now - LONG_LIMIT,
        "long_types": list(LONG_TYPES),
    }


def _due(context: Any, now: datetime, skipped: Collection[UUID]) -> list[UUID]:
    """The oldest `BATCH` overdue operations without those of `skipped`, read without a lock: those that never started
    first, then those that execute for too long, each found by its own partial index."""
    values = {**_limits(now), "skipped": list(skipped)}
    with context.pool.connection() as connection:
        rows = connection.execute(DUE_SQL, {**values, "batch": BATCH}).fetchall()
        if len(rows) < BATCH:
            rows += connection.execute(LOST_DUE_SQL, {**values, "batch": BATCH - len(rows)}).fetchall()
    return [row[0] for row in rows]


def _expire(context: Any, now: datetime, due: list[UUID]) -> set[UUID]:
    """Expire the operations of `due` that are still overdue under the audit lock and that no other transaction holds,
    in one transaction (module docstring); those it expired. `AuditHeld`, with nothing changed, while another
    transaction holds the audit lock."""
    effects = Effects()
    with context.pool.connection() as connection, connection.transaction():
        try_audit_lock(connection)
        found = connection.execute(
            "SELECT id, org_id, wg_id, task_id, session_id, device_id, type, state, github_identity, triggered_by"
            f" FROM hub.operation WHERE id = ANY(%(due)s) AND ({OVERDUE_SQL} OR {LOST_SQL})"
            " ORDER BY created_at, id FOR UPDATE SKIP LOCKED",
            {**_limits(now), "due": due},
        ).fetchall()
        for row in found:
            ref = replace(OperationRef(*row[:7]), github_identity=row[8], triggered_by=row[9])
            code = CODES[row[7]]
            connection.execute(
                "UPDATE hub.operation SET state = 'expired', error_code = %s, finished_at = %s WHERE id = %s",
                (code, now, ref.id),
            )
            add_transition(connection, ref.id, "expired", code, at=now, by_id=None)
            reviews.release_ended(connection, ref.id, now)  # its dedupe slot and its review claim (ADR-1145)
            audit_step(connection, ref, "expired", now, actor_kind="hub", actor_id=None, error_code=code)
            effects.org_frame(ref.org_id, "operation", operation_row(connection, ref.id))
            # no runner tells this end: the task's main session learns it from the hub (ADR-4685)
            steps.operation_ended(connection, ref.id, now, effects, told=False)
            effects.signal(
                FINISHED_SIGNAL,
                operation_id=ref.id,
                session_id=ref.session_id,
                task_id=ref.task_id,
                org_id=ref.org_id,
                state="expired",
            )
        # each task once: its state follows its running operations, then its record is refreshed (ADR-4581)
        settle_all(connection, [row[3] for row in found], now, HUB, effects)
    effects.flush()
    if any(row[7] == "accepted" for row in found):  # it counted as waiting until now
        waiting.left()
    return {row[0] for row in found}


ACTIVE_SQL = (
    f"SELECT x.id FROM (SELECT t.id FROM hub.task t WHERE t.state IN {ACTIVE_TASK_SQL}"
    " UNION SELECT o.task_id FROM hub.operation o WHERE o.state IN ('accepted', 'executing')"
    f" UNION SELECT id FROM hub.task WHERE {CONTINUED_TASK_SQL}"
    f" UNION SELECT task_id FROM hub.session WHERE {UNSETTLED_SQL} UNION {RETIRED_SQL}) x"
    " WHERE %(after)s::uuid IS NULL OR x.id > %(after)s ORDER BY x.id LIMIT %(page)s"
)
"""One page of the tasks whose state can go out of date without a write of theirs (`settle_lagging`): those that work,
wait or are unknown (`task_active`), those with a running operation (`operation_task_running`), those that rest after a
refusal the platform continues after (`task_model_stopped`, ADR-4686), those with a live session that may be more
than at rest or is stored as more (`session_unsettled`): the wait of a resting task no hub derived yet, and a meaning a
writer skipped because another transaction held the session (`agent_hub.sessions.taskstate`) - and those with a live
session on a retired device that is not stored as ended, which a skipped write leaves at rest or without a meaning
(`RETIRED_SQL`). The literal states are those of the partial indexes."""
PAGE = 100
"""The tasks one read of the comparison derives."""
NO_JIT = "SET LOCAL jit = off"
"""A page is read without JIT compilation: with hundreds of retired devices the planner's estimate of `RETIRED_SQL`
passes the server's JIT threshold, and compiling takes longer than the read (as `agent_hub.orchestration.passes`)."""


def _active(connection: Any, after: UUID | None) -> list[UUID]:
    """The page of `ACTIVE_SQL` after the task `after`, in a transaction of its own (`NO_JIT`)."""
    with connection.transaction():
        connection.execute(NO_JIT)
        return [row[0] for row in connection.execute(ACTIVE_SQL, {"after": after, "page": PAGE}).fetchall()]


def _lagging(context: Any, now: datetime) -> dict[UUID, bool]:
    """The tasks whose stored state differs from the derivation (`taskstate.outdated`), read in pages without a
    lock."""
    found: dict[UUID, bool] = {}
    after: UUID | None = None
    while True:
        with context.pool.connection() as connection:
            tasks = _active(connection, after)
            if tasks:
                found.update(outdated(connection, tasks, now))
        if len(tasks) < PAGE:
            return found
        after = tasks[-1]


def settle_lagging(context: Any) -> int:
    """The comparison beside the event path (ADR-4581, ADR-4759): derive again the tasks whose stored state no longer
    follows their parts. A wait for GitHub or for a continued turn whose known end passed (the runner was away then)
    has no event and is settled here without a log entry. Every other change the task state depends on has its writer
    or its signal (`agent_hub.sessions.signals`): a disconnect that ends the device's connection, the sweep that ends a
    connection whose heartbeat stopped (`agent_hub.stream.jobs.expire_presence`), a connect that finds no live
    connection of the device, a retirement, a heartbeat that clears an offline time left on the device row
    (`agent_hub.stream.presence.Heartbeat.returned`) and the place of a test. A connect that takes the place of a live
    connection and the disconnect of a socket the hub refuses while it shuts down emit none: the first changes no
    presence, and what the second leaves this comparison finds in the process that follows. A task corrected
    here for anything but that passed end, also beside one, is therefore a lag and not a proven loss: the signal of
    its change may still wait in the queue of the notification worker (this pass won the audit lock before that work),
    or that path lost it - a hub process that ended before the work ran, a batch that failed, or a state stored before
    ADR-4759. The line says both (`LAGGING_METRIC`, ADR-4581 section 1), and a single line proves neither, with or
    without a restart of the hub: a healthy signal that was still queued gives one too. Only lines that repeat for the
    same task show a defect of that path.

    The search compares the stored task state, so it does not find a resting task without a running operation whose
    session on the device is being woken (ADR-4685): the state of such a task does not depend on the device, only its
    attention record does (`blocked/wake_pending` or `blocked/wake_unknown`), and that record follows by the signal
    alone (`agent_hub.sessions.signals.DEVICE_TASKS`).

    Found without a lock and settled in parts. Before each part the next `BATCH` tasks are compared once more without a
    lock, so the audit lock is taken only for tasks that still differ, not for those another writer settled meanwhile.
    The transaction of a part corrects its tasks at once (`_correct`): the first part has one task, each further one as
    many as fit into `HOLD_SECONDS` by the time the part before took (`_size`). What does not fit stays at the front of
    the next part, after `RETRY_PAUSE_SECONDS`. The audit lock is only tried. A try never passes a writer that waits
    for the lock, so whoever waits gets it between two parts. While another transaction holds it, the pass tries again
    after the same pause, for at most `RETRY_SECONDS` since the search or the last part; then it leaves the rest to
    the next pass and logs nothing of it. How many it corrected.

    Only a task this pass corrected is logged, once, after its commit and so outside the audit lock: `settle_all`
    reads each task again under the lock of its row, so a task the subscriber settled between the search and the lock
    is no finding, and a corrected task is not found again."""
    tasks, settled, size = list(_lagging(context, context.clock())), 0, 1
    until = time.monotonic() + RETRY_SECONDS
    while tasks:
        with context.pool.connection() as connection:
            lagging = outdated(connection, tasks[:BATCH], context.clock())
        found = list(lagging)
        part, rest = found[:size], found[size:]
        if part:
            try:
                held, corrected = _correct(context, part)
            except AuditHeld:
                if time.monotonic() + RETRY_PAUSE_SECONDS > until:
                    break
                time.sleep(RETRY_PAUSE_SECONDS)
                continue
            size = _size(len(part), held)
            settled += len(corrected)
            lost = [task for task in corrected if not lagging[task]]
            if lost:
                LOG.warning(
                    "metric %s tasks=%s: the stored state lagged behind its parts and the comparison corrected it; the"
                    " signal of the change was still queued or the event path lost it (ADR-4581 section 1)",
                    LAGGING_METRIC,
                    ",".join(str(task) for task in lost),
                )
        tasks = rest + tasks[BATCH:]
        until = time.monotonic() + RETRY_SECONDS
        if tasks and lagging:
            time.sleep(RETRY_PAUSE_SECONDS)  # a writer that comes now finds the lock free
    return settled


def _size(tasks: int, held: float) -> int:
    """How many tasks the next part has after one of `tasks` tasks that held the audit lock for `held` seconds: as many
    as fit into `HOLD_SECONDS` at that time per task, at least one, so every part gets on, and at most `BATCH`."""
    return max(1, min(BATCH, int(HOLD_SECONDS * tasks / max(held, 1e-6))))


def _correct(context: Any, tasks: list[UUID]) -> tuple[float, list[UUID]]:
    """Settle `tasks` at once in one transaction under the audit lock: how many seconds it held that lock, its commit
    included, and the tasks it corrected. `AuditHeld`, with nothing changed, while another transaction holds the
    lock."""
    effects = Effects()
    with context.pool.connection() as connection, connection.transaction():
        try_audit_lock(connection)
        began = time.monotonic()
        corrected = settle_all(connection, tasks, context.clock(), HUB, effects)
    held = time.monotonic() - began
    effects.flush()
    return held, corrected


def _held() -> None:
    global HELD  # noqa: PLW0603 - the process's counter of the log metric
    with _lock:
        HELD += 1
    LOG.info("metric %s", METRIC)


def expire(context: Any) -> int:
    """Expire every overdue operation, then void the bookings of the ended `mac.request`s (module docstring); how many
    operations expired."""
    total = 0
    skipped: set[UUID] = set()
    until = time.monotonic() + RETRY_SECONDS
    while True:
        now = context.clock()
        due = _due(context, now, skipped)
        if due:
            try:
                expired = _expire(context, now, due)
            except AuditHeld:
                if time.monotonic() + RETRY_PAUSE_SECONDS > until:
                    _held()
                    break
                time.sleep(RETRY_PAUSE_SECONDS)
                continue
            until = time.monotonic() + RETRY_SECONDS
            total += len(expired)
            skipped.update(set(due) - expired)  # each operation is tried once per pass, so the loop ends
        if len(due) < BATCH:
            break
    while void_bookings(context) == BATCH:
        pass
    settle_lagging(context)
    return total


JOBS = (
    Job("operations.expire", INTERVAL_SECONDS, expire, initial_delay_seconds=30.0),
    Job(waiting.JOB, INTERVAL_SECONDS, waiting.run, initial_delay_seconds=15.0, wakeable=True),
)
