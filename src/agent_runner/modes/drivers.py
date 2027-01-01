"""The frame of the drivers of working modes (ADR-098 section 4; runner migration `0053_task_modes`).

A **driver** is the deterministic part of a mode: platform code in the runner of the device that serves the task. It
watches, advances a step machine and requests the same operations a session would; it never runs a model in place of
the session and never runs repository code (everything that executes repository code is a `test.run` in a fresh VM;
a structural test keeps this package free of process and shell calls). `DRIVERS` maps a mode to its driver; catalogue
v1 has only the driver of the test mode (`TestDriver`).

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
   step (None: none until the mode changes), the operations to request and whether to wake the session.
4. **Operations**: every request is recorded as an operation of the task's main session in state `received` with the
   chooser of the mode as acting user (for the audit only; the operation acts with the task's access, ADR-636) and goes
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

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.modes import state
from agent_runner.modes.state import TaskMode
from agent_runner.operations import records as operations
from agent_runner.operations.journal import CHANNEL
from agent_runner.orchestrator import gate
from agent_runner.orgs.db import session as store_session
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.wake import instruction_waits, running_vm, wake_vm
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession, time_text
from agent_runner.subagents.guest_features import CONTINUATION_AGAIN, CONTINUATION_TURN, current_guest
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

START = "start"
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
WAKE_KIND = "mode.wake"


def wake_id(ref: str) -> str:
    """The stable prompt ID of the wake for the driver's operation `ref` (module docstring, step 5)."""
    return stable_ping_id(WAKE_KIND, ref)


@dataclass(frozen=True)
class Current:
    """What a driver step sees: the task, the mode, its chooser and the driver's state."""

    task_id: str
    mode: str
    chosen_by: str
    step: str
    counters: Mapping[str, int]


@dataclass(frozen=True)
class Step:
    """The outcome of one step (module docstring, step 3)."""

    step: str
    counters: Mapping[str, int]
    next_in: float | None
    requests: Sequence[tuple[str, Mapping[str, Any]]] = ()
    wake: bool = False


class Driver(Protocol):
    @property
    def reads_github(self) -> bool: ...

    async def step(self, current: Current) -> Step: ...


@dataclass(frozen=True)
class TestDriver:
    """The driver of the test mode: one step that requests a read without side effects (the GitHub identities the
    session may use) and wakes the session with it; then it rests until the mode changes."""

    reads_github: bool = False

    async def step(self, current: Current) -> Step:
        if current.step != START:
            return Step(current.step, current.counters, None)
        runs = int(current.counters.get("runs", 0)) + 1
        return Step("woken", {"runs": runs}, None, (("github.list_identities", {}),), wake=True)


DRIVERS: Mapping[str, Driver] = {"test": TestDriver()}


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
    return await deliver(context, session_id, wake_id(ref), WAKE.format(ref=ref), line=WAKE_LINE, actor=actor)


async def _may_go_on(deliverer: Any, session_id: str, still: Callable[[], Awaitable[bool]] | None) -> bool:
    """Before the session's lock (`deliver`): with `still` the prompt goes on only while no instruction of a person
    waits (it is not handed first, the prompt waits instead), else after a waiting instruction was handed first
    (`_instruction_first`). It also waits while the platform still continues a turn the model provider refused
    (`queue.continuation_due`)."""
    async with deliverer.env.transaction() as conn:
        refused = await queue.continuation_due(conn, session_id)
    if still is not None:
        return not refused and not await instruction_waits(deliverer, session_id)
    return await _instruction_first(deliverer, session_id) and not refused


async def deliver(
    context: Any,
    session_id: str,
    prompt_id: str,
    text: str,
    *,
    line: str,
    actor: str | None = None,
    cause: str = CAUSE,
    still: Callable[[], Awaitable[bool]] | None = None,
    turn: int | None = None,
    attempt: str | None = None,
    bind: Callable[[AsyncConnection[Any], str], Awaitable[bool]] | None = None,
    again: bool = False,
    retry: bool = False,
    registered: Callable[[AsyncConnection[Any], str], Awaitable[None]] | None = None,
    sending: Callable[[AsyncConnection[Any], str], Awaitable[str | None]] | None = None,
    sent: Callable[[], None] | None = None,
    answered: Callable[[AsyncConnection[Any], str | None], Awaitable[None]] | None = None,
) -> bool:
    """The wake of a working mode with its own prompt ID, text and sender line (`wake`; the monitor's wake with the
    hits as its prompt, `agent_runner.monitor.wakes`, ADR-940 section 4); `cause` the cause of the stored platform
    prompt (`monitor` for a monitor's notice to the hosted orchestrator, `agent_runner.notices`). `sending` runs in a
    transaction of its own right before the registration goes to the guest, and never when none goes: the caller keeps
    what the prompt holds, so a restart after the hand-over still knows it (`notices.delivery.taken`, #4699). It gets
    the ID of the VM and answers the identity of this attempt the registration names, None for none. `sent` runs
    once that transaction is committed and before the registration goes, so what it does holds whatever becomes of the
    answer, also when storing that answer fails (#5236). `answered`
    runs in a further one once the guest answered definitively (`_refused`): with None for `2xx`, else with the code of
    the refusal, which tells the caller whether the guest holds this text or an earlier one; never while the answer is
    unknown.

    With `still` (the hub's continuation of an early stop, `notices.delivery.IDLE_ONLY`) the prompt belongs to one turn
    end: it never goes after an instruction of a person - a waiting one is not handed first, the prompt waits instead -
    it is stored and handed only while `still()` answers True under the session's lock, and a session that is not
    running is never resumed for it. With `turn` as well, a guest of `guest_features.CONTINUATION_TURN` gets the turn
    with the registration and accepts the prompt only while that turn is still the session's newest (#2335), and the
    identity of this attempt (`attempt`) the caller bound, which the guest names in its refusal. `bind`
    runs when the turn goes with it, in the transaction that checked the guest and before the registration is sent, so
    the caller keeps what it needs to learn the outcome from the acceptance, not from the registration (#2335,
    Review 2 of #2335 finding 4), or checks that what it keeps is still undecided; when it answers False nothing is
    sent (Review 2 of #2335 at 80407f6, finding 6). With `bind`, a registration whose answer is unknown - the guest
    unreachable, a lost answer, a server error - counts as handed: the guest may hold it, and its acceptance decides;
    only a definitive answer of the guest below `500` (`_refused`, also `401`) and the refusal of `orchestrator.gate`,
    which sends nothing, are no hand-over. With `again` (a
    registration again of a bound continuation the guest confirmed, `notices.delivery.again`) it goes only to a
    guest of `guest_features.CONTINUATION_AGAIN`, marked `again`, and nothing is sent to any other guest (Review 1 of
    #2335 at 820195a, finding 3). With `retry` (a registration once more that is not marked,
    `notices.delivery.again` while the guest of the session's VM never confirmed it) it goes only with its turn to a
    guest of `guest_features.CONTINUATION_TURN`. `bind` and `registered` get the ID of the VM the registration goes
    to; `registered` runs once its guest answered the registration with its turn with `2xx`, in a transaction of its
    own: the caller keeps which guest took it (Review 2 of #2335 at 4872965, finding 2; Review 1 of #2335 at 50aa2f6,
    finding 1)."""
    deliverer = deliverer_for(context)
    if deliverer is None or not await _may_go_on(deliverer, session_id, still):
        return False
    env = deliverer.env
    async with deliverer.lock(session_id):
        if still is not None and not await still():
            return False  # a newer turn, a waiting instruction or a pause came after the turn end it answers
        async with env.transaction() as conn:
            acts = None if actor is None else await acting.still_acting(context, conn, session_id, actor)
            holds = sending is not None  # a new row begins with an empty list of jobs (`notices.delivery._keeping`)
            await acting.continuation(
                conn, session_id=session_id, prompt_id=prompt_id, actor_id=acts, cause=cause, holds_jobs=holds
            )
            if acts != actor:
                return False  # held: stored for nobody, also a wake stored for the chooser at an earlier pass
        row = await (running_vm(deliverer, session_id) if still is not None else wake_vm(deliverer, session_id))
        if row is not None and await gate.holds(env, session_id, row.id):
            row = None  # a hosted orchestrator's tools are not back in its VM: a later pass hands it (`_with_turn`)
        goes, turn = await _with_turn(env, row, turn, bind, again=again, retry=retry)
        if not goes:
            return False
        named = None if turn is None else attempt
        if sending is not None:
            async with env.transaction() as conn:
                named = await sending(conn, row.id)
        if sent is not None:
            sent()
        try:
            async with await env.client(row) as guest:
                await speaker.register(
                    env,
                    guest,
                    vm_id=row.id,
                    session_id=session_id,
                    prompt_id=prompt_id,
                    text=text,
                    line=line,
                    turn=turn,
                    again=again,
                    attempt=named,
                )
        except (GuestError, RunnerError) as failed:
            if _refused(failed):
                await _tell(env, answered, getattr(failed, "error", failed.code))
            # unknown unless refused: the guest may hold the registration, its acceptance decides (`notices.delivery`)
            return not (bind is None or turn is None or _refused(failed))
        await _tell(env, answered, None)
        if registered is not None and turn is not None:
            async with env.transaction() as conn:
                await registered(conn, row.id)
    return True


async def _tell(
    env: Any, answered: Callable[[AsyncConnection[Any], str | None], Awaitable[None]] | None, refusal: str | None
) -> None:
    """Tell the caller of `deliver` the guest's definitive answer, in a transaction of its own."""
    if answered is not None:
        async with env.transaction() as conn:
            await answered(conn, refusal)


async def _with_turn(
    env: Any,
    row: Any,
    turn: int | None,
    bind: Callable[[AsyncConnection[Any], str], Awaitable[bool]] | None,
    *,
    again: bool = False,
    retry: bool = False,
) -> tuple[bool, int | None]:
    """Whether the registration goes to the session's VM `row` (`deliver`; never without a VM), and the turn it carries:
    only for a guest of `CONTINUATION_TURN` - an older guest's registration is the outcome, as before
    (`notices.delivery`) - after `bind`, asked with the VM's ID, answered True in the transaction that checked the
    guest. A registration `again` goes only to a guest of `CONTINUATION_AGAIN`, never without its turn and its mark,
    and one `retry` only to a guest of `CONTINUATION_TURN`, never without its turn: to any other guest nothing is sent
    and `bind` is not asked, so the binding is left for the acceptance or a newer turn."""
    once_more = again or retry
    if row is None:
        return False, turn
    if turn is None:
        return not once_more, None
    async with env.transaction() as conn:
        if not await current_guest(conn, row.id, CONTINUATION_AGAIN if again else CONTINUATION_TURN):
            return not once_more, None
        if bind is not None and not await bind(conn, row.id):
            return False, turn  # decided meanwhile (`notices.delivery.again`): nothing is sent
    return True, turn


def _refused(failed: RunnerError) -> bool:
    """The guest answered the registration definitively (`deliver`): any HTTP answer below `500`, whatever class the
    client raises for it - `GuestRefused`, and `GuestUnauthorized` for `401` (`guestlink.errors`) -, so it holds nothing
    of it. Every failure without such a status - unreachable, a server error, an answer out of form - leaves the answer
    unknown (Review 2 of #2335 at 80407f6, finding 5). `gate.RESTORING` refuses the prompt before anything is sent, also
    when the hold began only after `deliver` asked `gate.holds`."""
    if failed.code == gate.RESTORING:
        return True
    status = failed.status if isinstance(failed, GuestError) else None
    return status is not None and status < 500


async def _instruction_first(deliverer: Any, session_id: str) -> bool:
    """True when no instruction of a person waits for the session any longer (`prompts.wake.instruction_waits`): a
    waiting one is handed over first (the delivery resumes the session for it), so the wake follows it at the guest;
    else the wake waits (`wake_deferred`)."""
    if not await instruction_waits(deliverer, session_id):
        return True
    await deliverer.advance(session_id)
    if not await instruction_waits(deliverer, session_id):
        return True
    deliverer.env.log(f"runner.modes wake_deferred session_id={session_id}")
    return False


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


async def _one(context: Any, mode: TaskMode, driver: Driver, at: datetime, budget: Budget) -> bool:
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
        outcome = await driver.step(Current(mode.task_id, mode.mode, mode.chosen_by, step_name, counters))
        if outcome.step == step_name and dict(outcome.counters) == counters and not outcome.requests:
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
