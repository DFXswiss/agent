"""The frame of the drivers of working modes (ADR-098 section 4; runner migration `0053_task_modes`).

A **driver** is the deterministic part of a mode: platform code in the runner of the device that serves the task. It
watches, advances a step machine and requests the same operations a session would; it never runs a model in place of
the session and never runs repository code (everything that executes repository code is a `test.run` in a fresh VM;
a structural test keeps this package free of process and shell calls). `DRIVERS` maps a mode to its driver: the test
mode's (`TestDriver`) and the coordinator's (`modes.coordinator`, ADR-840). What a step sees and returns is kept in
`modes.steps`.

`run_once(context)` (reconcile step `mode_drivers`) works every mode of the stored section (`state.listed`) that has a
driver and a live main session of its task on this device, one step each when it is due:

1. **State** (`runner.mode_driver`): the driver's step name, counters and the time of its next step. A device that has
   no row for a mode **takes it over** from the state the hub reported last (`driver` of the section, ADR-087: the
   task moved here) or starts at `START`. A mode that is no longer in the section is off: its row is deleted - the
   driver stops at this step boundary (operations it already requested stay, waiting ones run out as the session's).
   While the verified log no longer gives the chooser `wg:write` on the session's workgroup
   (`credentials.acting.still_acting`), the mode is **held**: no step, no operation, no wake and no change of its state,
   until the hub switches it off (`chooser_left`, ADR-098 section 3) and its row is deleted.
2. **Rate budget**: a step that reads GitHub (`Step.github` of the driver's declaration `reads_github`) takes one unit
   of the budget of the GitHub identity it acts for (`Budget`: `BUDGET_PER_HOUR` per identity and hour, shared by
   every driver of the device); without a unit the step waits for the next window.
3. **Step**: `driver.step(current)` returns the next `Step`: the new step name and counters, the delay until its next
   step (None: none until the mode changes), the operations to request and whether to wake the session. `current`
   carries the time of the pass, `turn_ended` (the main session is `idle` or `suspended`), the task's operations of the
   types the driver `watches` (`_records`: at most `RECORDS_PER_TYPE` per type, newest first) and, for a driver with
   `pulls`, the task's pull requests (`_pulls`, `results.task_pulls`: this device's, and when it knows none the hub's
   registration of another device - read before the step's transaction and only when the step is due). A step that
   changes nothing but names a delay keeps the time of its next step, without a report.
4. **Operations**: every request is recorded as an operation of the task's main session in state `received` with the
   chooser of the mode as acting user (A15: drivers act with the rights of the person who chose the mode) and goes
   through the ordinary pipeline - formal checks, pre-checks, registration at the hub, audit, execution, result.
5. **Wake-up**: when the step has work for the model, the session is resumed if it is paused and gets a content-free
   platform sentence naming the operation (`wake`; the path of the continuation after a model or credit pause,
   ADR-081 section 5, with a stable prompt ID per operation). Models never poll and never wait. The wake is a prompt
   of the platform (PROMPT-UNDELIVERED, migration `0064_mode_wake`): it is stored with the person who chose the mode
   (`acting.continuation`, cause `mode`), so its turn is reported as the platform's and the hub never counts it as a
   delivered instruction; an instruction of a person that waits for the session is handed over first (the delivery
   resumes the session for it), and a wake that must wait stays in `runner.mode_driver.wake_ref` and goes out at a
   later pass (`wake_deferred` in the log) - it is never lost.
6. **Report**: the new state goes to the hub (`PUT /v1/device/tasks/{task}/modes/{mode}/driver`, metadata only); an
   answer `{on: false}` (switched off meanwhile) deletes the row at once. An unreachable hub is reported at the next
   run.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.modes import state
from agent_runner.modes.coordinator import CoordinatorDriver
from agent_runner.modes.state import TaskMode
from agent_runner.modes.steps import START, TURN_ENDED, Current, Driver, Record, Step
from agent_runner.operations import records as operations
from agent_runner.operations import results
from agent_runner.operations.journal import CHANNEL
from agent_runner.orgs.db import session as store_session
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import HOLD_S, deliverer_for
from agent_runner.prompts.resume import RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession, time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

BUDGET_PER_HOUR = 600
"""Requests per GitHub identity and hour for all drivers of the device (GitHub allows 5000; sessions keep the rest)."""
WINDOW = timedelta(hours=1)
CAUSE = "mode"
"""The cause of the wake as a prompt of the platform (`credentials.acting.continuation`, migration `0064_mode_wake`)."""
WAKE = (
    "A working mode of this task has new work for you: operation {ref} finished. Read its result with get_operation"
    " and continue as the section of the mode in your rules says."
)
WAKE_LINE = speaker.check(speaker.PLATFORM + "a driver of a working mode of this task has work for the session.")


@dataclass(frozen=True)
class TestDriver:
    """The driver of the test mode: one step that requests a read without side effects (the GitHub identities the
    session may use) and wakes the session with it; then it rests until the mode changes."""

    reads_github: bool = False
    watches: frozenset[str] = frozenset()
    pulls: bool = False

    async def step(self, current: Current) -> Step:
        if current.step != START:
            return Step(current.step, current.counters, None)
        runs = int(current.counters.get("runs", 0)) + 1
        return Step("woken", {"runs": runs}, None, (("github.list_identities", {}),), wake=True)


DRIVERS: Mapping[str, Driver] = {"test": TestDriver(), "coordinator": CoordinatorDriver()}
RECORDS_PER_TYPE = 100
"""The newest records per watched operation type a step sees (module docstring, step 3)."""


@dataclass
class Budget:
    """The rate budget per GitHub identity (module docstring, step 2), kept in `runner.mode_rate`."""

    per_hour: int = BUDGET_PER_HOUR
    window: timedelta = field(default=WINDOW)

    async def take(self, conn: AsyncConnection[Any], identity: str, now: datetime) -> datetime | None:
        """None when a unit was taken, else the start of the next window."""
        cursor = await conn.execute(
            "SELECT window_start, used FROM runner.mode_rate WHERE identity = %s FOR UPDATE", (identity,)
        )
        row = await cursor.fetchone()
        if row is None or row[0] + self.window <= now:
            start, used = now, 0
        else:
            start, used = row[0], int(row[1])
        if used >= self.per_hour:
            return start + self.window
        await conn.execute(
            "INSERT INTO runner.mode_rate (identity, window_start, used) VALUES (%s, %s, %s) ON CONFLICT (identity)"
            " DO UPDATE SET window_start = EXCLUDED.window_start, used = EXCLUDED.used",
            (identity, start, used + 1),
        )
        return None


async def _main_session(conn: AsyncConnection[Any], task_id: str) -> LocalSession | None:
    live = [
        found
        for found in await records.listed(conn)
        if found.task_id == task_id and found.depth == 0 and found.vm_id is not None
    ]
    return live[-1] if live else None


async def _current(conn: AsyncConnection[Any], mode: TaskMode) -> tuple[str, dict[str, int], datetime | None]:
    cursor = await conn.execute(
        "SELECT step, counters, next_at FROM runner.mode_driver WHERE task_id = %s AND mode = %s",
        (mode.task_id, mode.mode),
    )
    row = await cursor.fetchone()
    if row is not None:
        return str(row[0]), dict(row[1]), row[2]
    reported = mode.driver or {}
    step = reported.get("step")
    counters = reported.get("counters")
    next_at = reported.get("next_at")
    return (
        step if isinstance(step, str) else START,
        dict(counters) if isinstance(counters, Mapping) else {},
        datetime.fromisoformat(next_at) if isinstance(next_at, str) else None,
    )


async def _records(conn: AsyncConnection[Any], task_id: str, watches: frozenset[str]) -> list[Record]:
    """The task's operations of the watched types, at most `RECORDS_PER_TYPE` of each type, newest first (module
    docstring, step 3); none for a driver that watches nothing."""
    if not watches:
        return []
    cursor = await conn.execute(
        "SELECT id::text, type, state, params, result, created_at, updated_at FROM (SELECT *, row_number() OVER"
        " (PARTITION BY type ORDER BY created_at DESC, id DESC) AS place FROM runner.operation WHERE task_id = %s"
        " AND type = ANY(%s::text[])) AS watched WHERE place <= %s ORDER BY created_at DESC, id DESC",
        (task_id, sorted(watches), RECORDS_PER_TYPE),
    )
    return [Record(*row) for row in await cursor.fetchall()]


async def request(conn: AsyncConnection[Any], session: LocalSession, chooser: str, op_type: str, params: Any) -> str:
    """Record one operation of the driver as an operation of the task's main session (module docstring, step 4)."""
    operation_id = uuid7()
    await operations.insert(
        conn,
        operation_id=operation_id,
        session_id=session.id,
        task_id=session.task_id,
        wg_id=session.wg_id,
        org_id=session.org_id,
        vm_id=str(session.vm_id),
        pending_id=uuid7(),
        op_type=op_type,
        params=dict(params),
        requested_at=time_text(datetime.now(UTC).timestamp()),
        idempotency_key=None,
        local_error=None,
        actor_id=chooser,
    )
    await conn.execute("SELECT pg_notify(%s, '')", (CHANNEL,))
    return operation_id


async def wake(context: Any, session_id: str, ref: str, actor: str | None = None) -> bool:
    """Resume a paused session and hand it the platform sentence of the operation (module docstring, step 5); False
    when it must wait for a later pass. `actor`: the person who chose the mode, stored with the wake; while that person
    no longer writes in the session's workgroup the wake is held (module docstring, step 1). The person is checked in
    the transaction that stores the wake, under the session's lock, before the session is resumed for it; a hold
    stores the wake for nobody (`acting.continuation` clears the person of a wake an earlier pass stored but could not
    hand over, and stores the chooser again once they write again), leaves the session as it is and hands nothing
    over."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return False
    env = deliverer.env
    if not await _instruction_first(deliverer, session_id):
        return False
    prompt_id = stable_ping_id("mode.wake", ref)
    async with deliverer.lock(session_id):
        async with env.transaction() as conn:
            acts = None if actor is None else await acting.still_acting(context, conn, session_id, actor)
            await acting.continuation(conn, session_id=session_id, prompt_id=prompt_id, actor_id=acts, cause=CAUSE)
            if acts != actor:
                return False  # held: stored for nobody, also a wake stored for the chooser at an earlier pass
        row = await _wake_vm(deliverer, session_id)
        if row is None:
            return False
        try:
            async with await env.client(row) as guest:
                await speaker.register(
                    env,
                    guest,
                    vm_id=row.id,
                    session_id=session_id,
                    prompt_id=prompt_id,
                    text=WAKE.format(ref=ref),
                    line=WAKE_LINE,
                )
        except (GuestError, RunnerError):
            return False
    return True


async def _instruction_waits(deliverer: Any, session_id: str) -> bool:
    """An instruction of a person waits for the session: its delivery waits for the lock, a delivery row was not handed
    to the guest yet, or a prompt of the task is stored and its routing still on its way (`deliver.HOLD_S`)."""
    if session_id in deliverer.wanted:
        return True
    async with deliverer.env.transaction() as conn:
        session = await records.get(conn, session_id)
        if session is None:
            return False
        if any(row.state == "pending" for row in await queue.open_rows(conn, session_id)):
            return True
        return await queue.unrouted_recent(conn, session.task_id, HOLD_S)


async def _instruction_first(deliverer: Any, session_id: str) -> bool:
    """True when no instruction of a person waits for the session any longer: a waiting one is handed over first (the
    delivery resumes the session for it), so the wake follows it at the guest; else the wake waits (`wake_deferred`)."""
    if not await _instruction_waits(deliverer, session_id):
        return True
    await deliverer.advance(session_id)
    if not await _instruction_waits(deliverer, session_id):
        return True
    deliverer.env.log(f"runner.modes wake_deferred session_id={session_id}")
    return False


async def _wake_vm(deliverer: Any, session_id: str) -> Any:
    """The running VM of the session, resumed for the wake when it was paused; None when it cannot take it now. A
    session already `resuming` (the delivery resumed it for an instruction just now) is not resumed a second time."""
    env = deliverer.env
    async with env.transaction() as conn:
        found = await records.get(conn, session_id)
    if found is None or found.state in records.FINAL:
        return None
    if found.state == "suspended" and await deliverer.resumer.resume(found) != RESUMED:
        return None
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
    return None if current is None else await vm_running(env, current)


async def _wake_due(context: Any, mode: TaskMode) -> bool:
    """Hand over the wake a step of the mode left (`runner.mode_driver.wake_ref`); True when it went out now. A wake
    that must wait (an instruction of a person comes first, no VM, an unreachable guest) stays for the next pass."""
    async with store_session(context.pool) as conn:
        cursor = await conn.execute(
            "SELECT wake_ref::text FROM runner.mode_driver WHERE task_id = %s AND mode = %s AND wake_ref IS NOT NULL",
            (mode.task_id, mode.mode),
        )
        found = await cursor.fetchone()
        session = None if found is None else await _main_session(conn, mode.task_id)
    if found is None or session is None or not await wake(context, session.id, str(found[0]), mode.chosen_by):
        return False
    async with store_session(context.pool) as conn:
        await conn.execute(
            "UPDATE runner.mode_driver SET wake_ref = NULL WHERE task_id = %s AND mode = %s AND wake_ref = %s::uuid",
            (mode.task_id, mode.mode, str(found[0])),
        )
    return True


async def _report(context: Any, mode: TaskMode, step: Step, at: datetime) -> bool:
    """The state to the hub (module docstring, step 6); whether the mode is still on (True when unreachable)."""
    sync = runtime(context)
    if sync is None:
        return True
    next_at = None if step.next_in is None else time_text((at + timedelta(seconds=step.next_in)).timestamp())
    driver = {"step": step.step, "counters": dict(step.counters), "next_at": next_at, "at": time_text(at.timestamp())}
    body = {"driver": driver}
    try:
        answer = await sync.client.request("PUT", f"/v1/device/tasks/{mode.task_id}/modes/{mode.mode}/driver", body)
    except (HubRefusal, HubTransportError):
        return True
    return answer.get("on") is not False


async def _stop_others(conn: AsyncConnection[Any], modes: Sequence[TaskMode]) -> None:
    keep = [f"{mode.task_id}:{mode.mode}" for mode in modes]
    await conn.execute(
        "DELETE FROM runner.mode_driver WHERE NOT (task_id::text || ':' || mode = ANY(%s::text[]))", (keep,)
    )


async def run_once(context: Any, *, now: datetime | None = None, budget: Budget | None = None) -> int:
    """One pass over the modes (module docstring); the number of steps taken."""
    at = now or datetime.now(UTC)
    limits = budget or Budget()
    async with store_session(context.pool) as conn:
        modes = await state.listed(conn)
        await _stop_others(conn, modes)
    taken = 0
    for mode in modes:
        driver = DRIVERS.get(mode.mode)
        if driver is None:
            continue
        await _wake_due(context, mode)  # a wake an earlier pass could not hand over
        if await _one(context, mode, driver, at, limits):
            taken += 1
    return taken


async def _due(context: Any, mode: TaskMode, at: datetime) -> LocalSession | None:
    """The task's main session when a step of the mode is due at `at`, else None."""
    async with store_session(context.pool) as conn:
        _step, _counters, next_at = await _current(conn, mode)
        session = await _main_session(conn, mode.task_id)
    return session if next_at is None or next_at <= at else None


async def _pulls(context: Any, session: LocalSession) -> frozenset[tuple[str, int]]:
    """The task's pull requests (`results.task_pulls`, module docstring step 3): this device's, and when it knows none,
    those the hub registered for the task on another device; none without the sync runtime."""
    sync = runtime(context)
    if sync is None:
        return frozenset()
    task, wg, key = session.task_id, session.wg_id, sync.storage_key
    found = await results.task_pulls(context, context.pool, task, wg_id=wg, storage_key=key)
    if not found:
        found = await results.task_pulls(context, context.pool, task, wg_id=wg, storage_key=key, hub=True)
    return frozenset(found)


async def _one(context: Any, mode: TaskMode, driver: Driver, at: datetime, budget: Budget) -> bool:
    pulls: frozenset[tuple[str, int]] = frozenset()
    if driver.pulls:  # read before the step's transaction: it may ask the hub (module docstring, step 3)
        due = await _due(context, mode, at)
        if due is None:
            return False
        pulls = await _pulls(context, due)
    async with store_session(context.pool) as conn, conn.transaction():
        step_name, counters, next_at = await _current(conn, mode)
        session = await _main_session(conn, mode.task_id)
        if session is None or (next_at is not None and next_at > at):
            return False
        if await acting.still_acting(context, conn, session.id, mode.chosen_by) is None:
            return False  # held: the hub switches the mode off (`chooser_left`), the state stays as it is
        if driver.reads_github:
            waiting = await budget.take(conn, f"github:{mode.chosen_by}", at)
            if waiting is not None:
                await _save(conn, mode, step=step_name, counters=counters, next_at=waiting, at=at)
                return False
        watched = await _records(conn, mode.task_id, driver.watches)
        current = Current(
            mode.task_id,
            mode.mode,
            mode.chosen_by,
            step_name,
            counters,
            at=at,
            turn_ended=session.state in TURN_ENDED,
            records=watched,
            pulls=pulls,
        )
        outcome = await driver.step(current)
        if outcome.step == step_name and dict(outcome.counters) == counters and not outcome.requests:
            if outcome.next_in is not None:  # a driver that rests keeps the time of its next look (no report)
                later = at + timedelta(seconds=outcome.next_in)
                await _save(conn, mode, step=step_name, counters=counters, next_at=later, at=at)
            return False
        refs = [await request(conn, session, mode.chosen_by, op_type, params) for op_type, params in outcome.requests]
        later = None if outcome.next_in is None else at + timedelta(seconds=outcome.next_in)
        ref = refs[-1] if outcome.wake and refs else None
        await _save(conn, mode, step=outcome.step, counters=dict(outcome.counters), next_at=later, at=at, wake_ref=ref)
    if ref is not None:
        await _wake_due(context, mode)
    if not await _report(context, mode, outcome, at):
        async with store_session(context.pool) as conn:
            await conn.execute(
                "DELETE FROM runner.mode_driver WHERE task_id = %s AND mode = %s", (mode.task_id, mode.mode)
            )
    return True


async def _save(
    conn: AsyncConnection[Any],
    mode: TaskMode,
    *,
    step: str,
    counters: dict[str, int],
    next_at: datetime | None,
    at: datetime,
    wake_ref: str | None = None,
) -> None:
    """The driver's state; `wake_ref` names a new wake to hand over (an earlier one still waiting is kept)."""
    await conn.execute(
        "INSERT INTO runner.mode_driver (task_id, mode, step, counters, next_at, updated_at, wake_ref) VALUES (%s, %s,"
        " %s, %s, %s, %s, %s) ON CONFLICT (task_id, mode) DO UPDATE SET step = EXCLUDED.step, counters ="
        " EXCLUDED.counters, next_at = EXCLUDED.next_at, updated_at = EXCLUDED.updated_at,"
        " wake_ref = COALESCE(EXCLUDED.wake_ref, runner.mode_driver.wake_ref)",
        (mode.task_id, mode.mode, step, Jsonb(counters), next_at, at, wake_ref),
    )
