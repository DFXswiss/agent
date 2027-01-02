"""The life of a child session that runs on a current guest: turns, follow-up instructions, end (ADR-088 section 1;
05-runner.md section 13, 03-api.md sections 8.1 and 9).

`Turns` (one per controller, `controller.Subagents.turns`) holds this part of the controller. A child whose VM runs
a guest that knows ADR-088 (`guest_features.current_guest`, read once per child) is **not** ended after its first
turn; a child on an older guest keeps the one-shot end of ADR-038 (`controller.Subagents._finish`) and the former
answers of `get_subagent_result`.

- **Instructions** (`instructions.py`): the `subagent.request` is the first (recorded by `record_request` when the
  start begins, handed over with the start), every `subagent.instruct` another one. `instruct` (the executor) records
  it and waits for its turn: it is handed over only when every earlier live instruction of the child was accepted and
  its turn ended and the child is not working (`HANDABLE`; one instruction per turn, in the order of creation). A
  suspended child is resumed first (`prompts.resume.Resumer`, with the child's limits and harness line,
  `controller.Subagents.resume_request`); while its order waits and names no access the instruction waits with it,
  because a resume without an access ends the child (ADR-4686). The prompt is registered at the child's guest with the
  child's sender line (`speaker.for_child`: written by the parent, which works on an instruction of the operation's
  acting user) and prompt ID = operation ID, so a repeated delivery never types twice (`state_conflict` = registered
  before), also after a restart of the daemon, which takes the operation up again (PR 3021). One that failed for good
  is not handed over and holds back no later one (`hand_over_waiting`). The
  result is `{session_id, instruction_id}` once registered. A child that ended (or is stopping) while the instruction
  waited fails it `not_found`; a guest that cannot be reached, or a resume to try again, fails it retryable
  (`upstream_error`: the pipeline retries); a resume that ended the child fails it `not_found`. An instruction to a
  child the hub placed on another device goes through the hub (`remote.Remote.instruct`); one the hub routed here from
  a parent on another device is handed over the same way (`hand_over_waiting`, from `remote.Remote`).
- **Turn end** (`work`, from `controller.Subagents.tick`): `GRACE_S` after the child became `idle` with its newest
  instruction's turn ended, the turn is handled once per daemon: a turn that ended with `StopFailure` fails the child
  `agent_exited` (as before; a `StopFailure` on a retryable model error does not end the instruction's turn while
  the platform continues it, `model.retry`, `session_state`); otherwise, once settled (`SETTLE_S` after the end was
  first seen and the VM's journal read up to the guest's head of that moment, at the latest `SETTLE_MAX_S`), the
  parent - when it has not ended - gets
  the ping `subagent.finished` with a ping ID stable per child and instruction (`ping_id`; `ref` stays the child). A
  restart pings the last turn again with the same ID, which the guest recognises. An instruction the guest took and
  could not hand to the agent (`Instruction.not_taken`) ends without a turn and is pinged the same way.
- **Idle -> suspend**: a child `idle` for the device's idle time (the hub's `idle.session_s`, ADR-820, as a main
  session) whose newest instruction's turn ended gets the guest control `suspend` and becomes `suspended`; never while
  an instruction is waiting or being handed over (the same per-child lock), and never while a person's terminal is on
  its pane (KONZEPT E-56, `terminal.attached`; the idle time counts from when the last one left,
  `controller.Subagents.on_pane_at`). Opening a window on a suspended child wakes it (`wake_child`).
- **Waiting child** (ADR-4686): a child whose refused turn `model.retry` still continues keeps that turn open, and its
  wait may outlast the 8 hours its unit runs. It is suspended before that (`expires`, `rest_waiting`) and resumed in a
  new unit once its try is due (`wake_child` with `PLATFORM_WAKE`), so neither it nor a queued instruction is lost.
- **End**: `stop` (the executor of `subagent.stop`) stops the child (`sessions.stop.stop_session`) and answers
  `{session_id, state}`; a child whose parent ended (`stopped`/`failed`) is stopped by the tick (`parent_ended`).
  The end of a child pings its parent with the ping ID of its newest instruction (`final_ping_id`).
- **An end that keeps the jobs** (`end_ordered`, ADR-088 amendment PR-5819): a child the hub lists `stopping` with
  `end_keeps_jobs` is ended because its job is done, and that order says that the end ends no running job. The
  reconcile hands such a child here instead of stopping it at once (`controller.Subagents.reconcile`): the look of an
  end for a move (`_ends_with`) and the test runs of the sessions that would go (`_tests_run`) are asked first. While
  one runs the child stays as it is (`end_kept`, said once), its next instruction is refused as for a child that ended,
  and it is asked again as soon as one of them ended (`job_ended`, `controller.Subagents._follow`) and by every later
  reconcile until nothing runs; then it is stopped like every child (`_end`). The hub sees
  the kept end in the heartbeat, which names the child in the state it rests in, and its watchdog waits. The device
  decides nothing by it (KONZEPT E-76): which end keeps the jobs is the hub's word, and a stop without it - by the
  parent, a person, the parent's end or the close of the task - is carried out at once as before.
- **Result** (`view`): the newest live instruction: `working` (or the start state) with its `instruction_id` while it
  waits or its turn runs; `idle`/`suspended` with `final_text`, `finished_at` (the end of the turn) and
  `instruction_id` once its turn ended and settled; `stopped` with the last turn's `final_text` and `instruction_id`;
  `failed`; `stopping` until an end settled. The text is kept with the instruction when the end of its turn is handled
  (`results.keep`), so it is the same at any later time, also after the child ended and the outbox drafts are gone.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from agent_runner.billing import pause
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.model import ordered
from agent_runner.model import pauses as model_pauses
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.orgs.db import session as store_session
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import (
    PLATFORM_WAKE,
    RESUMED,
    RETRY,
    TERMINAL_WAKE,
    Resumer,
    desired_of,
    vm_running,
)
from agent_runner.sessions import records
from agent_runner.sessions.events import fail
from agent_runner.sessions.records import FINAL, START_CHAIN, LocalSession, time_text
from agent_runner.sessions.stop import stop_guest, stop_session
from agent_runner.store.pool import reader
from agent_runner.subagents import instructions, remote, results, retries, store, texts
from agent_runner.subagents import limits as subagent_limits
from agent_runner.subagents.guest_features import current_guest
from agent_runner.subagents.instructions import Instruction
from agent_runner.subagents.rules import child_limits
from agent_runner.terminal import attached

KIND = "subagent.finished"
HANDABLE = frozenset({"idle", "sandbox_ready", "agent_starting", "prompt_delivering"})
"""Child states in which the next instruction is handed over (after a resume the guest queues it until the agent is
ready); `suspended` and `resuming` are resumed first."""
SUSPENDED = frozenset({"suspended", "resuming"})
ENDING = FINAL | {"stopping"}
"""A session that ended or is ending: its children end with it."""
NOT_CHILD = texts.NOT_CHILD
ENDED = texts.ENDED
UNREACHABLE = "The computer of the subagent cannot be reached now."
NO_ROOM = "The computer of the subagent has no free memory right now; try again later."
"""A suspended child whose VM has no room for its resume (`vm_full`, ADR-364 addendum 1): it waits there."""
REFUSED = texts.REFUSED
"""`NOT_CHILD`, `ENDED` and `REFUSED` live in `texts`, shared with a child placed on another device (`remote`, which
cannot import this module: this module imports it)."""
WAIT_S = 1.0
RESTS_AT = 7 / 8
"""The part of its unit's runtime after which a child that waits for the next try of a refused turn is suspended: at
7 of 8 hours, so the wait of a try (at most 30 minutes) always leaves room for the suspension (`Turns.expires`)."""
RESTS_AHEAD_S = 120.0
"""A child whose next try is due sooner is not suspended for its wait: the try would resume it at once."""
JOBS_S = 5.0
"""The bound of the question whether a job runs in a work VM of a resting child before it is ended for a move
(`Turns._ends_with`, as `prompts.release.JOBS_S`), for all its work VMs together: no answer in time counts as a running
job."""
TASK_LOCK = "task:"
"""Prefix of the lock key that serialises resuming children of one task (one resume at a time per task)."""


def ping_id(child_session_id: str, instruction_id: str) -> str:
    """The stable ping ID of the end of one instruction's turn of a child (`pings.send.stable_ping_id`, UUIDv7-shaped
    from the instruction ID, distinct per child and instruction)."""
    return stable_ping_id(f"{KIND}:{child_session_id}", instruction_id)


def released_ping_id(child_session_id: str, ref: str) -> str:
    """The stable ping ID of a child's end when its VM moved (`Turns.release`, ADR-093 addendum PR-540), distinct from
    the pings of its turns (`ref`: its newest instruction, else the child)."""
    return stable_ping_id(f"{KIND}:{child_session_id}:released", ref)


async def kept_parents(conn: Any) -> set[str]:
    """The sessions that are not ended for a VM move, nor their children (addendum PR-540): those a prompt waits to
    resume (`queue.sessions_with_open_rows`, the exception of the idle suspend, `Deliverer.pause`) and those whose turn
    the platform interrupted and continues by itself - an open, `interrupted` credit pause (`billing.pause`) or model
    pause (`model.pauses`), or a continuation after a retryable model error that is still due (`runner.turn_retry`,
    `model.retry`)."""
    return {*await queue.sessions_with_open_rows(conn), *await continued(conn)}


async def continued(conn: Any) -> set[str]:
    """The sessions whose turn the platform interrupted and continues by itself (part of `kept_parents`; also what
    keeps a turn from being cut for a move, ADR-631 section 5): an open, `interrupted` credit or model pause, or a
    continuation after a retryable model error that is still due."""
    rows = await conn.execute(
        "SELECT session_id::text FROM runner.credit_pause WHERE resumed_at IS NULL AND interrupted"
        " UNION SELECT session_id::text FROM runner.turn_retry WHERE continued_at IS NULL"
    )
    model = [pause.session_id for pause in await model_pauses.open_pauses(conn) if pause.interrupted]
    return {*(str(row[0]) for row in await rows.fetchall()), *model}


def own_child(child: LocalSession | None, parent: LocalSession) -> LocalSession:
    """`child` when it is a child of `parent` in the same task that has not ended; `OperationFailed` otherwise."""
    if (
        child is None
        or child.parent_id != parent.id
        or child.task_id != parent.task_id
        or child.state in FINAL
        or child.state == "stopping"
    ):
        raise OperationFailed("not_found", message=NOT_CHILD)
    return child


def passed_on(operation: Any) -> str | None:
    """The person a child's instruction carries (the acting user of its turns and the person its sender line names):
    the person of the parent's turn, but nobody when that turn was typed into the pane - its writer is a guess for the
    audit (ADR-636 point 5) and is not passed on, so a child never names that person, e.g. as the first co-author of a
    commit. Used for every instruction a child gets: the request (`record_request`, `controller` for the first
    prompt's sender line) and every later one (`instruct`, `_hand_over`)."""
    return None if getattr(operation, "actor_typed", False) else operation.actor_id


class Turns:
    def __init__(self, controller: Any) -> None:
        self.c = controller
        self.env = controller.env
        self.resumer = Resumer(controller.env)
        self.locks: dict[str, asyncio.Lock] = {}
        self.current_of: dict[str, bool] = {}
        self.turned: set[str] = set()
        self.seen: dict[str, float] = {}
        self.heads: dict[str, int] = {}
        self.texts: dict[str, str] = {}
        self.resumed: dict[str, float] = {}
        """When this daemon resumed a child last (`controller.Subagents.wall`): its unit runs since then (`expires`)."""
        self.end_waits: set[str] = set()
        """The children whose end the hub ordered and a running job keeps (`end_ordered`): they get no instruction."""
        self.unkept: set[str] = set()
        """The ended children whose result text could not be kept yet (`keep_ended`)."""
        self.changed = asyncio.Event()

    def lock(self, child_id: str) -> asyncio.Lock:
        return self.locks.setdefault(child_id, asyncio.Lock())

    def wake(self) -> None:
        """A child's state changed: waiting instructions look again."""
        self.changed.set()
        self.changed = asyncio.Event()

    async def current(self, child: LocalSession) -> bool:
        """The child's VM runs a guest that knows ADR-088 (read once per child: a child keeps its VM)."""
        found = self.current_of.get(child.id)
        if found is None:
            found = self.current_of[child.id] = await current_guest(reader(self.env.db), child.vm_id)
        return found

    def prune(self, watched: set[str]) -> None:
        for kept in (self.current_of, self.locks, self.resumed):
            for child_id in [key for key in kept if key not in watched]:
                del kept[child_id]
        for keyed in (self.seen, self.heads, self.texts):
            for key in [key for key in keyed if key.split(":")[0] not in watched]:
                del keyed[key]
        self.turned = {key for key in self.turned if key.split(":")[0] in watched}
        self.end_waits &= watched
        self.unkept &= watched

    def ends(self, child_id: str) -> bool:
        """The hub ended the child because its job is done and a job may still keep it (`end_ordered`): as this daemon
        found it, or by the hub's listing alone, which a restarted daemon has before its first look at the jobs. Such a
        child stays as it is: no instruction, no suspension and no resume, whose transitions the hub would refuse."""
        return child_id in self.end_waits or child_id in remote.ends_keeping_jobs(self.env.desired)

    # -- instructions --------------------------------------------------------------------------------------------

    async def record_request(self, operation: Any, child_id: str, parent_id: str, model: str | None = None) -> None:
        """The `subagent.request` as the child's first instruction, handed over with the start; `model`: the model the
        child of a request that named one starts on, the empty text for its program's default
        (`instructions.requested_model`), None for any other."""
        async with store_session(self.env.db) as conn:
            await instructions.add(
                conn,
                operation_id=operation.id,
                child_id=child_id,
                parent_id=parent_id,
                actor_id=passed_on(operation),
                created_at=operation.created_at,
                delivered_at=operation.created_at,
                requested_model=model,
            )

    async def instruct(self, ctx: OperationContext) -> dict[str, Any]:
        op, parent = ctx.operation, ctx.session
        child_id, prompt = str(ctx.params["session_id"]), str(ctx.params["prompt"])
        async with store_session(self.env.db) as conn:
            # the hub's newest attempt of a child a device refused for capacity (`retries`)
            child_id = await retries.current(conn, child_id)
            placed = await remote.get(conn, child_id)
            if placed is None:
                mine = await instructions.get(conn, op.id) if ctx.resumed else None
                if mine is not None and (mine.accepted_at or mine.ended_at):  # handed over before the restart
                    return {"session_id": child_id, "instruction_id": op.id}
                own_child(await records.get(conn, child_id), parent)
                await instructions.add(
                    conn,
                    operation_id=op.id,
                    child_id=child_id,
                    parent_id=parent.id,
                    actor_id=passed_on(op),
                    created_at=op.created_at,
                )
        if placed is not None:
            # ADR-631 section 7: a child on another device gets the instruction through the hub
            routed: dict[str, Any] = await self.c.remote.instruct(ctx, placed, prompt)
            return routed
        return await self.hand_over_waiting(op, parent.id, child_id, prompt, resumed=ctx.resumed, last=ctx.last)

    async def hand_over_waiting(
        self, op: Any, parent_id: str, child_id: str, prompt: str, *, resumed: bool = False, last: bool = False
    ) -> dict[str, Any]:
        """Hand the recorded instruction `op` (its `id` and `actor_id`) over when it is its turn, waiting for it
        (module docstring): of a local parent's `subagent.instruct`, and of a parent on another device whose
        instruction the hub routed here (`remote.Remote`). `resumed`: the operation was found `executing` after a
        restart of the daemon; `last`: no attempt follows this one. An instruction whose operation fails for good is
        not handed over, also when the daemon before this one had marked it so: marked, it would hold back every later
        one, although the child never accepted it. Should its guest have taken the prompt after all, the acceptance
        counts (`instructions.accepted`)."""
        while True:
            changed = self.changed
            async with self.lock(child_id):
                try:
                    handed = await self._hand_over(op, parent_id, child_id, prompt, resumed=resumed)
                except Exception as failed:
                    if last or not (isinstance(failed, OperationFailed) and failed.retryable):
                        await self._undeliver(op.id)
                    raise
            if handed is not None:
                return handed
            await self._wait(changed)

    async def _wait(self, changed: asyncio.Event) -> None:
        waiters = {asyncio.ensure_future(changed.wait()), asyncio.ensure_future(self.c.sleep(WAIT_S))}
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def _hand_over(
        self, op: Any, parent_id: str, child_id: str, prompt: str, *, resumed: bool = False
    ) -> dict[str, Any] | None:
        """Hand the instruction over when it is its turn (module docstring); None: not yet. After a restart
        (`resumed`) one that is `delivered` but that the child has not accepted may never have reached the guest - it
        is written ahead of the registration -, so it is registered again: its prompt ID is the operation's, and a guest
        that has it answers `state_conflict`."""
        result = {"session_id": child_id, "instruction_id": op.id}
        async with store_session(self.env.db) as conn:
            child = await records.get(conn, child_id)
            mine = await instructions.get(conn, op.id)
            blocked = await instructions.ahead(conn, child_id, op.id)
        delivered = mine is not None and mine.delivered_at is not None
        if delivered and (not resumed or (mine is not None and (mine.accepted_at or mine.ended_at))):
            return result
        if child is None or child.state in FINAL or child.state == "stopping" or self.ends(child_id):
            # also one whose end the hub ordered and a job still keeps (`end_ordered`): it ends, it takes no more work
            raise OperationFailed("not_found", message=ENDED)
        # before the first device state of this daemon nothing says whether the hub ends the child: the instruction
        # waits for the hub's word, however long the hub is away (as `controller.Subagents._named_again`)
        unknown = self.env.desired is None
        if unknown or (not delivered and (blocked or child.state not in HANDABLE | SUSPENDED)):
            return None
        if child.state in SUSPENDED:
            order = ordered.current(self.env, desired_of(self.env, child))
            if order is not None and order.kind is None and order.until is not None:
                return None  # the order waits and names no access (ADR-4686): a resume now would end the child
            async with self.lock(TASK_LOCK + child.task_id):
                # without room on its VM the resume waits (`retry`, ADR-364 addendum 1): the instruction is retryable
                outcome = await self.resumer.resume(child, self.c.resume_request)
            self._resumed(child_id, outcome)
            if outcome == RETRY:
                message = NO_ROOM if child.id in self.resumer.waiting else UNREACHABLE
                raise OperationFailed("upstream_error", retryable=True, message=message)
            if outcome != RESUMED:
                raise OperationFailed("not_found", message=ENDED)
            async with store_session(self.env.db) as conn:
                child = await records.get(conn, child_id)
            assert child is not None
        row = await vm_running(self.env, child)
        if row is None:
            raise OperationFailed("upstream_error", retryable=True, message=UNREACHABLE)
        async with store_session(self.env.db) as conn:
            line = await speaker.for_child(
                conn,
                self.env.storage_key,
                org_id=child.org_id,
                parent_id=parent_id,
                actor_id=passed_on(op),
                text=prompt,
            )
        # write-ahead: the child may accept the prompt (journal) before this coroutine sees the guest's answer
        at = datetime.fromtimestamp(self.env.wall(), UTC)
        async with self.env.transaction() as conn:
            await instructions.delivered(conn, op.id, at)
            await records.update(conn, child_id, last_prompt_at=at)
        try:
            async with await self.env.client(row) as guest:
                await speaker.register(
                    self.env, guest, vm_id=row.id, session_id=child_id, prompt_id=op.id, text=prompt, line=line
                )
        except GuestRefused as exc:
            if exc.error != "state_conflict":  # failed for good: `hand_over_waiting` takes the mark back
                raise OperationFailed("upstream_error", message=REFUSED) from None
        except (GuestError, RunnerError):
            if not delivered:  # one from before a restart may be registered already: its state stays until known
                await self._undeliver(op.id)
            raise OperationFailed("upstream_error", retryable=True, message=UNREACHABLE) from None
        self.c.line(f"instructed child_session_id={child_id} operation_id={op.id}")
        return result

    async def _undeliver(self, operation_id: str) -> None:
        """The guest did not take the prompt: the instruction is not handed over (`instructions.undelivered`)."""
        async with self.env.transaction() as conn:
            await instructions.undelivered(conn, operation_id)

    # -- end -----------------------------------------------------------------------------------------------------

    async def stop(self, ctx: OperationContext) -> dict[str, Any]:
        """The executor of `subagent.stop`: `{session_id, state}` with the child's state after the stop."""
        child_id = str(ctx.params["session_id"])
        async with store_session(self.env.db) as conn:
            child_id = await retries.current(conn, child_id)  # the hub's newest attempt of a refused child (`retries`)
            placed = await remote.get(conn, child_id)
        if placed is not None:
            stopped: dict[str, Any] = await self.c.remote.stop(ctx, placed)  # ADR-631 section 7: by the hub
            return stopped
        return await self.stop_here(ctx, child_id)

    async def stop_here(self, ctx: OperationContext, child_id: str) -> dict[str, Any]:
        """`stop` of a child on this device (also from `remote.Remote.stop`: one the hub placed here meanwhile)."""
        async with store_session(self.env.db) as conn:
            child = await records.get(conn, child_id)
        if child is not None and child.state in FINAL and child.parent_id == ctx.session.id:
            return {"session_id": child_id, "state": child.state}
        own_child(child, ctx.session)
        async with self.lock(child_id):
            await stop_session(self.env, child_id)
        self.c.line(f"stop_requested child_session_id={child_id} operation_id={ctx.operation.id}")
        self.c.wake()
        async with store_session(self.env.db) as conn:
            after = await records.get(conn, child_id)
        assert after is not None
        return {"session_id": child_id, "state": after.state if after.state in FINAL else "stopping"}

    async def parent_ended(self, child: LocalSession) -> None:
        stopped = await stop_session(self.env, child.id)
        self.c.line(f"parent_ended child_session_id={child.id} stopped={int(stopped)}")

    async def end_ordered(self, child_id: str) -> None:
        """End a child the hub ended because its job is done, with the order that this end ends no running job
        (`end_keeps_jobs` of its entry of the device state, module docstring): under the child's lock, so an instruction
        being handed over is through first. A job that runs or starts for it or for a session below it (`_ends_with`),
        and a test run of one of them (`_tests_run`), keep it as it is; the controller asks again once one of them
        ended (`job_ended`), and the reconcile does in any case. A child another stop took meanwhile is left to that
        stop."""
        async with self.lock(child_id):
            async with store_session(self.env.db) as conn:
                child = await records.get(conn, child_id)
            if child is None or child.state in ENDING:
                self.end_waits.discard(child_id)
                return
            going = await self._ends_with(child)
            stopped = None if going is None or self._tests_run(going) else await self._end(child, going)
            if stopped is None:  # also a job below it the hub named during the end's first write (`_end`)
                if child_id not in self.end_waits:
                    self.end_waits.add(child_id)
                    self.c.line(f"end_kept child_session_id={child_id} reason=job")
                return
            self.end_waits.discard(child_id)
        self.c.line(f"end_ordered child_session_id={child_id} stopped={int(stopped)}")
        self.c.wake()

    async def job_ended(self, child_id: str) -> bool:
        """Wait until something on this device that may keep the ordered end of the child (`end_ordered`) is over: a test
        run of a session that goes with it, else a job in their work VMs (`WorkVms.job_ended`); at once when nothing of
        the kind runs here. A work VM that does not say it is asked again after `JOBS_S`. True: the caller looks again.
        False: a job runs below the child by the hub's word (`remote.jobs_below`), whose end brings the next device
        state, and with it the next look."""
        if child_id in remote.jobs_below(self.env.desired):
            return False
        async with store_session(reader(self.env.db)) as conn:
            child = await records.get(conn, child_id)
            below = await store.below(conn, child_id)
        if child is None or child.state in ENDING:
            return True
        going = {child_id, *(one.id for one in below)}
        tests = self._test_runs(going)
        if tests:
            await asyncio.wait({active.result for active in tests}, return_when=asyncio.FIRST_COMPLETED)
            return True
        vms = self._work_vms()
        if vms is not None and not await vms.job_ended(going, await vms.ending_with(child, *below)):
            await self.c.sleep(JOBS_S)
        return True

    def _tests_run(self, going: set[str]) -> bool:
        """A test run of one of the sessions `going` has not ended: the end of its session cancels it
        (`workvm.session_state`)."""
        return bool(self._test_runs(going))

    def _test_runs(self, going: set[str]) -> list[Any]:
        """The test runs of the sessions `going` that have not ended (`workvm.testrun.TestRuns.active`); none on a
        device without work VMs."""
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415 - the work VM area is optional here

        runs = getattr(self.env.context, workvm_service.RUNS_ATTRIBUTE, None)
        return [] if runs is None else [active for active in runs.active.values() if active.session_id in going]

    async def rests(self, vm_id: str, child_ids: list[str]) -> dict[str, bool]:
        """Whether nothing of this area keeps each child of `child_ids` on the VM `vm_id`, which moves (the retire hook
        `rests`, `vm.golden_switch`, ADR-093 addendum PR-540; the switch judges the parent's state): `_rests`, its
        lock is free (no instruction is being handed over), and no job runs that its end would end (`_ends_with`, asked
        after the store's connection is given back)."""
        async with store_session(self.env.db) as conn:
            kept = await kept_parents(conn)
            found = {
                child_id: None if self.lock(child_id).locked() else await self._rests(conn, vm_id, child_id, kept)
                for child_id in child_ids
            }
        return {
            child_id: rests is not None and await self._ends_with(rests[0]) is not None
            for child_id, rests in found.items()
        }

    def _work_vms(self) -> Any:
        """The work VMs of this daemon; None on a device without them."""
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415 - the work VM area is optional here

        return workvm_service.existing(self.env.context)

    async def _ends_with(self, child: LocalSession) -> set[str] | None:
        """The sessions of this device that end with the resting child, itself included; None while a job runs or starts
        that this end would end (Review 2 of #4761 and of #5407):

        - a job at any depth below the child on any device, by the hub's word (`remote.jobs_below`);
        - a job of this daemon the child or a session below it here started, and a call of one of them that may start
          one (`WorkVms.under_way`);
        - any job - also one from before a restart of the daemon, or started with `wait_seconds` 0 - in a work VM their
          end deletes (`WorkVms.ending_with`: their session VMs, and the task VM when no other session of the task
          stays).

        The sessions below the child (`store.below`) count because its end ends them as well (`parent_ended`), whatever
        `release` answers for them. Which sessions and VMs go is read again after the VMs answered, and a VM that came
        in meanwhile - another session ended, so the child is now the last one of the task - is asked as well: the
        answer names sessions only when every VM of the newest reading was asked. A VM once asked is not asked again:
        a job that started in it since is one of this daemon, and the look at those comes after the last wait, so the
        caller that goes on without one (`_release`) misses none. All VMs are asked within `JOBS_S` from the first
        question on; no answer in time and an unreadable answer count as a running job (`WorkVms.jobs_running`):
        nothing is ended on a guess."""
        vms = self._work_vms()
        asked: set[str] = set()
        until: float | None = None
        while True:
            async with store_session(self.env.db) as conn:
                below = await store.below(conn, child.id)
            going = {child.id, *(one.id for one in below)}
            if child.id in remote.jobs_below(self.env.desired):
                return None
            if vms is None:
                return going
            ending = await vms.ending_with(child, *below)
            # no wait from here to the answer without a further question
            if vms.under_way(going, ending) or child.id in remote.jobs_below(self.env.desired):
                return None
            new = [vm for vm in ending if vm.id not in asked]
            if not new:
                return going
            until = until or asyncio.get_running_loop().time() + JOBS_S
            try:
                async with asyncio.timeout_at(until):
                    if await vms.jobs_running(new):
                        return None
            except TimeoutError:
                return None
            asked.update(vm.id for vm in new)

    async def _rests(
        self, conn: Any, vm_id: str, child_id: str, kept: set[str]
    ) -> tuple[LocalSession, LocalSession | None, Instruction | None] | None:
        """The child, its parent and its newest instruction when it is `suspended` on `vm_id` - its last turn ended,
        was handled and pinged before it was suspended -, that turn is its newest instruction's (none waits), neither
        it nor its parent is kept (`kept_parents`: a continuation of its own turn, also of one a person typed, would
        be lost with it; the parent's own state is the caller's judgement) and every
        ancestor above the parent rests as well: not kept, and `suspended`, ending or ended (a working
        grandparent may instruct the parent, which may instruct the child; above an ancestor that ends, everything
        ends); None otherwise, also while a person's terminal is connecting to the child (`terminal.attached`: it is
        being woken for that person, KONZEPT E-56). A parent or an ancestor without a row here - it runs on another
        device, or its row is gone - rests only by the hub's word (`_hub_rests`); the parent is None then."""
        child = None if child_id in kept or child_id in attached.sessions() else await records.get(conn, child_id)
        if child is None or child.parent_id is None or child.vm_id != vm_id or child.state != "suspended":
            return None
        parent = await records.get(conn, child.parent_id)
        ancestor = parent
        while ancestor is not None:
            if ancestor.id in kept:
                return None
            if ancestor is not parent and ancestor.state != "suspended" and ancestor.state not in ENDING:
                return None
            if ancestor.parent_id is None or ancestor.state in ENDING:
                break
            ancestor = await records.get(conn, ancestor.parent_id)
        if ancestor is None and not self._hub_rests(child_id):
            return None
        newest = (await instructions.newest(conn, [child_id])).get(child_id)
        if newest is not None and newest.ended_at is None:
            return None
        return child, parent, newest

    def _hub_rests(self, child_id: str) -> bool:
        """The hub's newest device state says that the parent of the child and every ancestor rest (`parent_rests`,
        ADR-093 addendum PR-4761), and nothing routed to the child is on its way: neither an instruction the hub lists
        nor a start or hand-over under way (`remote.Remote.placing`). Without the field - an older hub, no device state
        yet - nothing rests."""
        desired = self.env.desired
        if child_id not in remote.parents_rest(desired) or remote.placed(desired).get(child_id):
            return False
        under_way = self.c.remote.placing.get(child_id)
        return under_way is None or under_way.done()

    async def release(self, vm_id: str, child_ids: list[str]) -> dict[str, bool]:
        """End the children of `child_ids` that rest with their parent on the VM `vm_id`, which moves (the retire hook
        `release`, `vm.golden_switch`, ADR-093 addendum PR-540): True for a child that is `stopped` afterwards. The
        switch calls it under the workgroup's lock, which a resume waits for while it holds the child's lock (an
        instruction is handed over under it): a child whose lock is held is left alone, never waited for."""
        async with store_session(self.env.db) as conn:
            kept = await kept_parents(conn)
        found: dict[str, bool] = {}
        for child_id in child_ids:
            lock = self.lock(child_id)
            if lock.locked():
                found[child_id] = False
                continue
            async with lock:
                found[child_id] = await self._release(vm_id, child_id, kept)
        self.c.wake()
        return found

    async def _release(self, vm_id: str, child_id: str, kept: set[str]) -> bool:
        """Like the end by the parent's end (`parent_ended`), only for a child that rests (`_rests`) and whose parent
        is `suspended`, or ending or ended (its end ends the child anyway; a grandchild whose parent this release ended
        just before). The parent gets a `subagent.finished` ping of its own for this end (`released_ping_id`): its
        last turn's ping, which the end's ping repeats, told it of that turn, not of the end. This ping never wakes the
        suspended parent (`FinishedPing.wake`): the child's turn had ended before. A parent without a row here rests by
        the hub's word (`_rests`); its own device learns the end from the hub and pings it the same way
        (`remote.Remote.released`). A child for which a job runs in a work VM, or for which one runs below it, is not
        ended (`_ends_with`): the end of the session tears its work VM down, and the job with it, and ends its children
        the same way. From that look on no job starts for the sessions that go, and a task VM another session leaves
        meanwhile stays while a job runs in it (`WorkVms.end_begins`)."""
        async with store_session(self.env.db) as conn:
            found = await self._rests(conn, vm_id, child_id, kept)
        if found is None:
            return False
        child, parent, newest = found
        if parent is not None and parent.state != "suspended" and parent.state not in ENDING:
            return False
        going = await self._ends_with(child)  # asked again here, directly before the end: `rests` is older
        stopped = None if going is None else await self._end(child, going)
        if stopped is None:
            self.c.line(f"release_kept child_session_id={child_id} vm_id={vm_id} reason=job")
            return False
        self.c.line(f"released child_session_id={child_id} parent_session_id={child.parent_id} vm_id={vm_id}"
                    f" stopped={int(stopped)}")  # fmt: skip
        if stopped:
            ref = child_id if newest is None else newest.operation_id
            await self.c.notify_parent(child, released_ping_id(child_id, ref), wake=False)
        return stopped

    async def _end(self, child: LocalSession, going: set[str]) -> bool | None:
        """Stop the child while no job starts for the sessions `going` that end with it (`WorkVms.end_begins`, in one
        step with the look of `_ends_with`); they may start one again only once the child's row, locked and read as it
        was committed last, says that it stays (`workvm.records.staying`). The rows of their work VMs say so before the
        stop, for a restart of the daemon (`WorkVms.end_marks`); without that nothing is stopped. The hub's word on a
        job below the child (`remote.jobs_below`) may arrive during that write, so it is read again directly before the
        stop: None when such a job keeps the child, and nothing was stopped. A stop that failed or that its guest did
        not confirm yet leaves the child `stopping`: it ends. When the row could not be read, the slot pass of the work
        VMs reads it (`WorkVms.end_unsure`)."""
        vms = self._work_vms()
        if vms is None:
            return await stop_session(self.env, child.id)
        from agent_runner.workvm import records as workvm_records  # noqa: PLC0415 - the work VM area is optional here

        vms.end_begins(child.task_id, going)
        try:
            await vms.end_marks(child.task_id, going)
            if child.id in remote.jobs_below(self.env.desired):
                return None
            return await stop_session(self.env, child.id)
        finally:
            try:
                async with workvm_records.staying(self.env.db, child.task_id, session_id=child.id) as (_conn, stays):
                    if stays:
                        vms.end_withdrawn(going)
            except BaseException:  # the store failed, or this wait was cancelled
                vms.end_unsure(child.id, going)
                raise

    async def final_ping_id(self, child: LocalSession) -> str | None:
        """The ping ID of a child's end: of its newest instruction; None without one (the former ID per child)."""
        async with store_session(self.env.db) as conn:
            newest = (await instructions.newest(conn, [child.id])).get(child.id)
        return None if newest is None else ping_id(child.id, newest.operation_id)

    # -- turns ---------------------------------------------------------------------------------------------------

    async def survey(self, live: list[LocalSession]) -> tuple[dict[str, Instruction], set[str]]:
        """The newest instruction of each of the `live` children and those whose parent ended."""
        ids = [child.id for child in live]
        async with store_session(self.env.db) as conn:
            return await instructions.newest(conn, ids), await store.parents_ended(conn, ids)

    def surveyor(self, live: list[LocalSession]) -> Callable[[], Awaitable[tuple[dict[str, Instruction], set[str]]]]:
        """`survey(live)` on first use, once per tick (a tick without a full child asks nothing)."""
        found: list[tuple[dict[str, Instruction], set[str]]] = []

        async def survey() -> tuple[dict[str, Instruction], set[str]]:
            if not found:
                found.append(await self.survey(live))
            return found[0]

        return survey

    @staticmethod
    def key(child_id: str, newest: Instruction | None) -> str:
        """The end of a turn in this daemon's memory; an instruction that ended without a turn has one of its own: it
        may be accepted after all (`instructions.accepted`), and that turn's end is handled as well."""
        if newest is None:
            return child_id
        return f"{child_id}:{newest.operation_id}{':not_taken' if newest.not_taken else ''}"

    def due(self, child: LocalSession, newest: Instruction | None, idle_for: float) -> bool:
        """Work for an `idle` child (`GRACE_S` passed): the end of its newest turn to handle, or the suspension (never
        of a child the hub ends, `ends`)."""
        if newest is not None and newest.ended_at is None:
            return False
        if self.key(child.id, newest) not in self.turned:
            return True
        return bool(idle_for >= self.c.idle_seconds) and not self.ends(child.id)

    def ended_unhandled(self, child: LocalSession, newest: Instruction | None) -> bool:
        """A `working` child whose newest instruction's turn ended and was not handled: a person typed into its pane
        before the end was handled (KONZEPT E-56); `work` handles the end at once. Also a `suspended` one whose agent
        did not take the instruction: its VM stopped before it was `idle` (`Resumer.rest`); after a restart of the
        daemon within `store.RECENT_S`, like `ping_earlier`."""
        if newest is None or newest.ended_at is None or self.key(child.id, newest) in self.turned:
            return False
        recent = self.env.wall() - newest.ended_at.timestamp() < store.RECENT_S
        return child.state == "working" or (child.state == "suspended" and newest.not_taken and recent)

    async def work(self, child: LocalSession, newest: Instruction | None) -> None:
        """What `due` found: the end of the newest turn when it was not handled yet, else the suspension."""
        key = self.key(child.id, newest)
        if key not in self.turned:
            await self._turn_ended(child, newest, key)
        else:
            await self._suspend(child)

    async def _turn_ended(self, child: LocalSession, newest: Instruction | None, key: str) -> None:
        if not await self.settled(key, child.vm_id):
            return
        if newest is not None and newest.not_taken:
            self.turned.add(key)
            self.c.line(f"instruction_not_taken child_session_id={child.id} instruction_id={newest.operation_id}")
            await self.c.notify_parent(child, ping_id(child.id, newest.operation_id))
            return
        async with store_session(self.env.db) as conn:
            ended_by = await results.turn_end(conn, self.env.storage_key, child)
        if ended_by == "StopFailure":
            async with self.env.transaction() as conn:
                moved = await fail(conn, self.env.outbox, child.id, "agent_exited", at=self.env.at())
            self.c.line(f"turn_failed child_session_id={child.id}")
            if moved is not None:
                await stop_guest(self.env, child.id)
            return
        self.turned.add(key)
        if newest is not None:
            # the result is kept now, from the instruction's own transcript turn (KONZEPT E-56); its row is read again
            # here, not taken from the tick's survey. A failure leaves the end unhandled, for the next tick.
            try:
                async with self.env.transaction() as conn:
                    text = await self._kept(conn, child, newest)
            except BaseException:
                self.turned.discard(key)
                raise
            self.texts[key] = text
        instruction = "-" if newest is None else newest.operation_id
        self.c.line(f"turn_ended child_session_id={child.id} instruction_id={instruction}")
        await self.c.notify_parent(child, None if newest is None else ping_id(child.id, newest.operation_id))

    async def _kept(self, conn: Any, child: LocalSession, newest: Instruction) -> str:
        """The result text of the instruction whose turn ended, kept with it from now on (`results.keep`): the text kept
        before when there is one - the end is handled again after a restart of the daemon, and the outbox drafts may be
        gone by then -, else the last message of its own turn as the drafts hold it. A turn without a message keeps
        nothing: its answer is read again later, as before."""
        before = await results.kept(conn, child.task_id, newest.operation_id)
        if before is not None:
            return before
        current = await instructions.get(conn, newest.operation_id) or newest
        text, message = await results.final(
            conn,
            self.env.storage_key,
            child,
            current.result_message,
            floor=current.turn_floor,
            ceiling=current.turn_ceiling,
            ceiling_message=current.ceiling_message,
        )
        await instructions.result_message(conn, newest.operation_id, message)
        if message is not None:
            await results.keep(conn, child.task_id, newest.operation_id, text)
        return text

    async def keep_ended(self, child: LocalSession) -> None:
        """Keep the result text of a child that was stopped before the end of its turn was handled (its end settled,
        `controller.Subagents._ended`): the answer `_ended_view` gives, of the newest instruction the child accepted,
        while the outbox drafts still hold it (`_kept`). Nothing for a `failed` child, whose answer has no text, and
        nothing for an instruction it never accepted, which has no turn. A failure holds back neither the end's ping nor
        the other children: the next tick tries again (`unkept`), and the log names a failure once per child until its
        text is kept."""
        if child.state != "stopped":
            return
        try:
            if await self.current(child):
                async with self.env.transaction() as conn:
                    newest = (await instructions.newest_delivered(conn, [child.id])).get(child.id)
                    if newest is not None and newest.accepted_at is not None:
                        await self._kept(conn, child, newest)
        except Exception as exc:
            if child.id not in self.unkept:  # once per child: each tick tries again while the store fails
                self.unkept.add(child.id)
                self.c.line(f"result_not_kept child_session_id={child.id} error={type(exc).__name__}")
            return
        self.unkept.discard(child.id)

    async def ping_earlier(self, live: list[LocalSession]) -> None:
        """The turn ping of every earlier instruction whose turn ended while a later one already followed (the parent
        instructed again before the newest turn's end was handled, `due`): no settling is needed, the child's records
        of that turn came before the later prompt. Once per daemon and instruction; within `store.RECENT_S`."""
        if not live:
            return
        since = datetime.fromtimestamp(self.env.wall() - store.RECENT_S, UTC)
        async with store_session(self.env.db) as conn:
            earlier = await instructions.ended_before_newest(conn, [child.id for child in live], since)
        children = {child.id: child for child in live}
        for row in earlier:
            key = self.key(row.child_session_id, row)
            if key in self.turned:
                continue
            self.turned.add(key)
            self.c.line(f"turn_ended child_session_id={row.child_session_id} instruction_id={row.operation_id}")
            await self.c.notify_parent(children[row.child_session_id], ping_id(row.child_session_id, row.operation_id))

    async def settled(self, key: str, vm_id: str | None) -> bool:
        """The end of a turn whose last records arrived (`controller.Subagents.settled_since`)."""
        return bool(await self.c.settled_since(key, vm_id, self.seen, self.heads))

    def expires(self, child: LocalSession) -> bool:
        """The child's unit has used `RESTS_AT` of its runtime (`RuntimeMaxSec` of `rules.child_limits`), counted from
        its newest resume this daemon made, else from the child's creation: a restarted daemon suspends a waiting child
        at most once too early."""
        limit = child_limits(subagent_limits.of(self.env.desired)).runtime_max_sec
        since = self.resumed.get(child.id, child.created_at.timestamp())
        return bool(self.c.wall() - since >= limit * RESTS_AT)

    async def rest_waiting(self, child: LocalSession) -> None:
        """Suspend a child whose refused turn waits for its next try, before its unit reaches the runtime limit and
        ends it with every queued instruction (ADR-4686); its turn stays open, and `model.retry` resumes it in a new
        unit once the try is due. One whose try is due within `RESTS_AHEAD_S` is left to that try."""
        await self._suspend(child, waits=True)

    async def _waits(self, conn: Any, child_id: str) -> bool:
        """The platform continues the child's refused turn, and not within `RESTS_AHEAD_S` (`runner.turn_retry`)."""
        cursor = await conn.execute(
            "SELECT 1 FROM runner.turn_retry WHERE session_id = %s AND continued_at IS NULL AND due_at > %s",
            (child_id, datetime.fromtimestamp(self.env.wall() + RESTS_AHEAD_S, UTC)),
        )
        return await cursor.fetchone() is not None

    async def _suspend(self, child: LocalSession, *, waits: bool = False) -> None:
        """Suspend an idle child whose newest turn ended, or with `waits` one whose open turn waits (`rest_waiting`)."""
        env = self.env
        async with self.lock(child.id):
            if child.id in attached.sessions() or self.ends(child.id):
                # a person's terminal came onto the pane since the tick looked (KONZEPT E-56), or the hub ends the child
                # and a job keeps it: it stays as it is, also while its refused turn waits
                return
            async with store_session(env.db) as conn:
                current = await records.get(conn, child.id)
                newest = (await instructions.newest(conn, [child.id])).get(child.id)
                rests = await self._waits(conn, child.id) if waits else newest is None or newest.ended_at is not None
            if current is None or current.state != "idle" or not rests:
                return
            row = await vm_running(env, current)
            if row is None:
                return
            try:
                async with await env.client(row) as guest:
                    await guest.control(child.id, "suspend")
            except GuestRefused as exc:
                self.c.idle_since[child.id] = env.clock()  # a turn started meanwhile: count again from now
                self.c.line(f"suspend_refused child_session_id={child.id} error={exc.error}")
                return
            except (GuestError, RunnerError) as exc:
                self.c.line(f"suspend_retry child_session_id={child.id} code={exc.code}")
                return
            async with env.transaction() as conn:
                await records.advance(conn, env.outbox, child.id, "suspended", at=env.at())
            self.c.idle_since.pop(child.id, None)
            self.c.line(f"suspended child_session_id={child.id}")

    def _resumed(self, child_id: str, outcome: str) -> None:
        """The child runs in a new unit from now (`expires`)."""
        if outcome == RESUMED:
            self.resumed[child_id] = self.c.wall()

    async def rest(self, resuming: list[LocalSession], newest: Mapping[str, Instruction]) -> None:
        """The `resuming` children without an open instruction - the guest refused the one they were resumed for, at
        once or later (`session_state`), or its operation ended before the hand-over - leave that state, like a main
        session (`Resumer.rest`)."""
        unneeded = [
            child
            for child in resuming
            if (child.id not in newest or newest[child.id].ended_at is not None) and not self.lock(child.id).locked()
        ]
        await self.resumer.rest(unneeded)

    async def wake_child(
        self, child_id: str, reason: str = TERMINAL_WAKE, *, waits_for_room: bool = False
    ) -> str | None:
        """Resume a suspended child for a person's terminal without an instruction (KONZEPT E-56, change of 2026-12-04;
        `terminal.requests.wake`), or with `PLATFORM_WAKE` for the continuation of its refused turn (`model.retry`,
        which leaves one that is `resuming` already to that resume), as the hand-over of its next instruction would:
        under the child's lock and the
        task's resume lock, with its limits and harness line (`controller.Subagents.resume_request`). Its `resuming`
        transition carries `reason`; once its agent is ready it is `idle` (`sessions.journal`, a resumed agent
        without a prompt) and this controller suspends it again after the idle time once nobody is on it. The resume's
        outcome; None when there is nothing to wake (no child, not `suspended`/`resuming`) or when it must stay paused
        - the organization's credit is used up or a model pause holds it (`billing.pause.deferred`, as for a main
        session, `Deliverer.wake_session`), or the hub ends it (`ends`). A wake that must be tried again puts the
        child back to `suspended` only when this process moved it to `resuming` and no request went to a guest since,
        by any attempt (`Resumer.wake`, the same for a main session)."""
        async with self.lock(child_id):
            async with store_session(self.env.db) as conn:
                child = await records.get(conn, child_id)
            if child is None or child.depth == 0 or child.state not in SUSPENDED:
                return None
            if pause.deferred(self.env, child) or self.ends(child_id):
                return None
            if reason == PLATFORM_WAKE and child.state != "suspended":
                return None
            async with self.lock(TASK_LOCK + child.task_id):
                outcome = await self.resumer.wake(
                    child, self.c.resume_request, reason=reason, waits_for_room=waits_for_room
                )
            self._resumed(child_id, outcome)
        self.c.line(f"woken child_session_id={child_id} outcome={outcome}")
        self.c.wake()
        return outcome

    # -- get_subagent_result -------------------------------------------------------------------------------------

    async def view(self, row: LocalSession) -> dict[str, Any] | None:
        """The answer for a child of the caller on a current guest; None for a child without instructions (the
        former answer applies). Read on the read lane (`store.pool.reader`, HOT-40)."""
        async with store_session(reader(self.env.db)) as conn:
            newest = (await instructions.newest(conn, [row.id])).get(row.id)
        if newest is None:
            return None
        child_id, instruction_id = row.id, newest.operation_id
        if row.state in FINAL or row.state == "stopping":
            return await self._ended_view(row, newest)
        key = self.key(child_id, newest)
        if newest.ended_at is None or not await self.settled(key, row.vm_id):
            state = row.state if row.state in START_CHAIN else "working"
            return {"session_id": child_id, "state": state, "instruction_id": instruction_id}
        return {
            "session_id": child_id,
            "state": "suspended" if row.state in SUSPENDED else "idle",
            "final_text": await self._text(key, row, newest),
            "finished_at": time_text(newest.ended_at.timestamp()),
            "instruction_id": instruction_id,
        }

    async def _ended_view(self, row: LocalSession, newest: Instruction) -> dict[str, Any]:
        if row.state == "stopping" or not await self.c.settled(row):
            return {"session_id": row.id, "state": "stopping"}
        assert row.ended_at is not None
        finished = time_text(row.ended_at.timestamp())
        if row.state == "failed":
            return {"session_id": row.id, "state": "failed", "finished_at": finished}
        # the newest instruction's answer: the last message of its own turn (a turn typed into the pane later is none)
        text = await self._text(row.id, row, newest)
        return {
            "session_id": row.id,
            "state": "stopped",
            "final_text": text,
            "finished_at": finished,
            "instruction_id": newest.operation_id,
        }

    async def _text(self, key: str, row: LocalSession, newest: Instruction) -> str:
        """The final text of `key` (an instruction's turn, or the child's end), read once: at the turn's end
        (`_turn_ended`), else the text kept with the instruction (`results.kept`), else - a turn that ended without a
        message, an instruction from before the text was kept, or a child that ended within its turn - from the
        instruction's kept message or its own transcript turn (`results.final` with its `result_message`, `turn_floor`,
        `turn_ceiling` and `ceiling_message`), so a turn typed into the pane later is not this instruction's result; an
        instruction from before these columns has the child's newest message, as before. One the agent did not take has
        no answer, never the one before it (`texts.NOT_TAKEN`)."""
        if newest.not_taken:
            return texts.NOT_TAKEN if row.state in ENDING else f"{texts.NOT_TAKEN} {texts.AGAIN}"
        text = self.texts.get(key)
        if text is None:
            async with store_session(reader(self.env.db)) as conn:
                text = await results.kept(conn, row.task_id, newest.operation_id)
                if text is None:
                    text = await results.final_text(
                        conn,
                        self.env.storage_key,
                        row,
                        newest.result_message,
                        floor=newest.turn_floor,
                        ceiling=newest.turn_ceiling,
                        ceiling_message=newest.ceiling_message,
                    )
            self.texts[key] = text
        return text
