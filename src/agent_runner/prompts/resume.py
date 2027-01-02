"""Resume of a suspended main session and the harness hint of a restarted one (05-runner.md sections 6.3 and 3.5,
03-api.md sections 4.6.3 and 7.1, ADR-025).

`Resumer.resume(session)` - a follow-up prompt for a `suspended` session (or one left `resuming` by a daemon restart):

1. `resuming` (transition);
2. a VM of the workgroup is made ready again (`VmManager.ensure_vm` preferring the session's own VM, then the task's
   chosen VM, ADR-075 section 6; a VM stopped by the VM idle rule is restarted; its own VM without room is left when
   its checkpoint is complete, `Bond`, HOT-48; else a new VM). A session that may not leave its own VM without room
   (no complete checkpoint, another session of its task working there, a child) is never resumed there (ADR-364
   addendum 1) unless the VM has room for the session itself: the placement - made before step 1 for this reason -
   answers `vm_full`, the resume answers `retry` (`resume_deferred ... reason=vm_full`, not counted as an attempt)
   without any transition, so the session stays `suspended` (not working on the VM) and the prompt waits for room
   while the hub's watchdog of undelivered prompts bounds the wait. A wake that nothing of the hub follows
   (`waits_for_room`) and that finds no room for any VM (`capacity_exhausted`) leaves the session `suspended` the same
   way (`NO_ROOM`), for the next round of its caller. On a VM other than
   the session's (deleted, replaced by a new golden, another VM of the workgroup) the session's directories and
   transcript are not there: the session moves to that VM and is restored there from its newest context checkpoint by
   the request amenders (`contexts.restore`, ADR-072 section 7), or - when that is not possible - takes the reported
   emergency path; it no longer fails `vm_start_failed`. The session's `vm_id` changes only once the guest accepted that
   `POST /v1/sessions` (KOR-33 review no. 4): a retry after a failed create therefore sees the move again and restores
   again instead of sending `--resume` to a VM that never had the transcript. A session whose entry names a guest change
   (`guest_change`: a window of the second program, ADR-544) resumes only on a VM whose guest holds it, as it starts:
   the workgroup's other VMs are left out, and a new VM without it fails the session `combination_unavailable`;
3. guest health assigned to the workgroup, model access and credential as for a start: exactly what the session's
   access order names (`model.ordered.attempt`, ADR-818 section 5; the order of its entry in the desired state, for a
   child not listed yet the one its registration answer named) - a session without an order is not resumed on a
   model access (`access_order_missing`). An order the runner's own check refused is reported, and the resume
   answers `retry` (`resume_deferred ... reason=order_pending`, not counted as an attempt) before anything went to
   the guest: it never waits for the hub's next order - a resume runs inside reconcile steps, and only the next
   device state brings that order -, the next resume takes it, and `model.ordered` fails the session when none
   came in time. A session that was `suspended` goes back to `suspended` with that answer, so every caller that
   resumes suspended sessions tries it again. The model is the entry's (the task's model as a required model when the
   entry marks it, ADR-641 section 2 - so a resume runs a changed task model with `--model`), for a session the hub
   does not list its recorded model; a child the hub does not list that asked for a model at its start keeps the model
   its start took - the one the hub decided for it, also in place of the requested one (`child_model`) - as a required
   model (`Desired.model_required`); the transcript it keeps never moves to an access outside the permitted provider
   families once its task has read production logs (ADR-775 section 3 as amended on 2026-12-23): the hub orders none,
   and the runner's check refuses an order of DFX access for such a task (`model.ordered`, `logs_read`);
4. `POST /v1/sessions` with the same session ID and `resume_claude_session_id` (the guest keeps user, directories and
   transcript and starts `claude --resume <id>`) - on another VM with what the amenders set instead (`restore`) -,
   then `PUT .../credential`, which starts the agent. On its own VM the amenders marked `on_resume` still amend the
   request (the rights profile, ADR-320 §3: before, a resumed session's guest lost its profile, and with it the tool
   lock of the orchestrator after every pause).

A resume is counted in the daemon's queue of starts and resumes (`sessions.gate`; no bound, HOT-42). A store that
gives no connection in time (`PoolTimeout`, a peak) fails nothing: the resume answers `retry` (`resume_deferred ...
reason=store_busy`, not counted as an attempt) and is tried again (HOT-42).

The prompt itself is delivered afterwards by `deliver.Deliverer` through `POST .../prompts`; the guest waits for the
resumed TUI before it types (GST-06). A guest that cannot be reached (or is not healthy for the workgroup) leaves the
session `resuming` and the resume is tried again, at most `MAX_ATTEMPTS` times - so is a claim of an access outside
the permitted provider families the hub did not answer (`claim_unanswered`, ADR-775 section 3; used up, the session
fails
`model_access_unavailable`); any other failure fails the session
with the start's reason (`events.fail`) and stops its guest session. A session that was stopped while its resume
began (`resuming` could not be set) is left alone (`ended`).
A repeated resume of a session the guest already resumed is answered by the guest without a second start.

A hosted orchestrator's main session that comes to another VM is resumed without its prompt (`PLATFORM_WAKE`,
`orchestrator.gate.begins`): it becomes `idle`, its orchestrator is restored there, and only then the prompt follows.
Until then `waking` keeps a caller with a held prompt from resuming it a second time.

A **child session** (`depth` > 0, ADR-088 section 1) is resumed the same way by the subagent area with its parent and
depth (the guest's identity of the session) and the caller's `amend(session, request)`, which adds what a child's
start had (resource limits, harness line). A child has no context checkpoint (ADR-072 takes them of main sessions), so
its conversation and workspace exist only on its own VM - which need not be its parent's (ADR-075 addendum 9) - and a
resumed child is never moved: without room there it waits (`vm_full`, ADR-364 addendum 1), and when that VM cannot
be made ready again, the resume fails `vm_start_failed`.

The steps reuse the start's building blocks (`sessions.start.Starter`: VM and guest checks, model choice, harness
context, guest calls), so a resumed session gets exactly what a started one gets.

`restarted` tells whether a new main session continues a task that had earlier messages (03-api.md section 4.6.3: the
hub names the previous session in `resume_from`, or the session's first prompt is not the task's first prompt).
Such a session continues the original conversation from its context checkpoint (`contexts.restore`, KOR-33, ADR-072;
this replaces decisions/RUN-05.md no. 20); `RESTART_LINE` - read the task's messages - remains only as the reported
emergency path when no checkpoint can be restored.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from psycopg_pool import PoolTimeout

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused, GuestUnreachable
from agent_runner.model import access, orders
from agent_runner.orchestrator import gate
from agent_runner.prompts import queue
from agent_runner.sessions import failure, lifetime, pull_repos, records
from agent_runner.sessions.desired import (
    Desired,
    desired_sessions,
    program_fields,
    vm_choice,
    with_program,
    workgroup_cpus,
)
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.events import fail, reported_refusal, reports_restore
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.start import (
    OrderPending,
    Starter,
    StartFailed,
    boot_key,
    known_model,
    model_body,
    refusal_reason,
)
from agent_runner.sessions.stop import stop_guest
from agent_runner.subagents import instructions
from agent_runner.sync.outbox import order_lock
from agent_runner.vm import records as vm_records
from agent_runner.vm.lifecycle import Bond
from agent_runner.vm.records import VmRow
from agent_runner.vm.refused import refusal_of

Amend = Callable[[LocalSession, dict[str, Any]], Awaitable[None]]
"""Completes the `POST /v1/sessions` request of a resumed child session (module docstring)."""
RESUMED = "resumed"
RETRY = "retry"
TERMINAL_WAKE = records.TERMINAL_WAKE
"""The reason of the `resuming` transition of a session woken for a person's terminal without a prompt, kept as its
`resume_reason` (`sessions.records`)."""
TELEGRAM_WAKE = records.TELEGRAM_WAKE
"""The reason of the `resuming` transition of a hosted orchestrator resumed by the Telegram bridge for a text
(`telegram.inbound._resume`), kept as its `resume_reason`: like `TERMINAL_WAKE`, no prompt of the runner's queue
follows, so the journal makes the session `idle` once its agent is ready (`records.WAKE_REASONS`)."""
PLATFORM_WAKE = records.PLATFORM_WAKE
"""The reason of the `resuming` transition of a session resumed for a monitor run or a prompt of the platform
(`records.PLATFORM_WAKE` names the callers), kept as its `resume_reason`: like `TERMINAL_WAKE`, the journal makes it
`idle` once its agent is ready."""
REST_S = 30.0
"""The grace period of a `resuming` session with nothing to deliver before it rests (`Resumer.rest`), above the 10 s in
which the guest's hook accepts a typed prompt: a continuation of the platform, which is in no queue, as a rule begins
its turn first. One accepted later begins its turn from `idle`."""
ENDED = "ended"
PAUSED = frozenset({"suspended", "resuming"})
"""The states a resume takes a session from (`Resumer._move`)."""
ENDING = records.FINAL | {"stopping"}
MAX_ATTEMPTS = 10
"""Resume attempts of one session that end `guest_unreachable` (unreachable, unhealthy or reassigned guest) or
`claim_unanswered` (the hub did not answer the claim of an access outside the permitted provider
families, ADR-775 section 3) before the
session fails - with `guest_unreachable`, or `model_access_unavailable` for the claim."""
RETRIED = frozenset({"guest_unreachable", access.CLAIM_UNANSWERED})
"""Failures of a resume that a later attempt may not meet (`MAX_ATTEMPTS`)."""
UNEXPECTED = "agent_start_failed"
VM_FULL = "vm_full"
"""The session's own VM has no room and the session may not leave it (`VmManager._stays`): the resume waits."""
NO_ROOM = "capacity_exhausted"
"""The device has no room for any VM of the session, its own stopped one included. The resume fails with it, and the hub
then goes on elsewhere: it places the next attempt for a pending prompt (03-api.md section 4.6), and a new session for a
monitor, a fix order or a conflict notice once the last one ended. Every other resume fails with it too, such as the one
for a person's terminal, a Telegram message, a merge obligation, a working mode or the end of a model pause, which would
hold every prompt and notice back while it waited (`model.fallback`). Only with `waits_for_room` a `suspended` session
is left as it is instead, as with `VM_FULL`, because the failure would end the task: the wake of a ping (`pings.wake`)
and the continuation of a turn that failed (`model.retry`) or was paused for credit (`billing.pause`)."""
VM_REASONS = frozenset({"vm_start_failed", NO_ROOM, "vm_set_aside", VM_FULL})
RESTART_LINE = "- Restarted session: first read the messages of task {task_id} with `get_task_messages`."


class Withdrawn(Exception):
    """A withdrawal ended the session while its resume created the guest session (`Resumer._withdrawn`)."""


def listed(env: SessionEnv, session_id: str) -> Mapping[str, Any] | None:
    """The raw entry of the session in the last desired state, None when it is not listed (`lifetime.entry`)."""
    return lifetime.entry(env.desired, session_id)


def _own_entry(env: SessionEnv, session_id: str, place: tuple[str, str, str]) -> Desired | None:
    """The hub's entry of the session in the last desired state, None when it is not listed, not well-formed or of
    another `place` (task, organization, workgroup)."""
    entry = listed(env, session_id)
    if entry is not None:
        with contextlib.suppress(ValueError):
            for found in desired_sessions({"sessions": [entry]}):
                if (found.task_id, found.org_id, found.wg_id) == place:
                    return found
    return None


def desired_of(env: SessionEnv, session: LocalSession) -> Desired:
    """The session as the start needs it: the hub's entry when it is listed and well-formed, else the local row as
    it is - its recorded access as the preference and its recorded model, with the order its registration answer
    named and the model that order was decided for, required where the hub said so (a subagent the hub does not list
    yet: `orders.remembered`, `orders.model_pref`). No entry of another session stands in for it (ADR-818 section
    10): the access of such a session is what its order says, and a session without one gets none."""
    entry = _own_entry(env, session.id, (session.task_id, session.org_id, session.wg_id))
    if entry is not None:
        return entry
    model, required = orders.model_pref(orders.remembered_model(env.context, session.id), session.model_id)
    found = Desired(
        session_id=session.id,
        task_id=session.task_id,
        org_id=session.org_id,
        wg_id=session.wg_id,
        state=session.state,
        parent_session_id=session.parent_id,
        depth=session.depth,
        owner_id=session.owner_id or "",
        model_access_pref=session.model_access or "auto",
        model_id_pref=model,
        # the size of a new VM: the hub's `child_vm_cpus` of a child's registration answer, else its `vm_cpus` of the
        # listed sessions of the workgroup; None: no new VM for it (`VmManager.ensure_vm`, ADR-1085)
        vm_cpus=_named_cpus(env, session),
        model_required=required,
        # a child the hub does not list yet: the order its registration answer named (ADR-818 section 5)
        access=orders.remembered(env.context, session.id),
    )
    # and the agent program that answer named, with its model (ADR-1027)
    return with_program(found, orders.remembered_program(env.context, session.id))


def _named_cpus(env: SessionEnv, session: LocalSession) -> int | None:
    """The size of a new VM the hub named for a session it does not list (ADR-1085): `child_vm_cpus` of a child's
    registration answer (`orders.remembered_cpus`), else the `vm_cpus` of the listed sessions of its workgroup."""
    named = orders.remembered_cpus(env.context, session.id)
    return named if named is not None else workgroup_cpus(env.desired, session.wg_id)


def requested(desired: Desired, model: str) -> Desired:
    """The child of a `subagent.request` that named a `model_id` with `model`, the model the hub decided for it, as a
    required model (HOT-31): the request's own, or the base's model of Review 2 the hub put in its place (ADR-1882
    amendment of 2026-12-23; `child_model`, `subagents.remote.decided_model`). The binding the hub lists
    is dropped, also one to that very model: a child with a model of its own never takes its parent's binding (ADR-791
    section 2; the hub decides its access for that model and binds it to that model's family with its first order,
    `agent_hub.models.access.BOUND_FAMILY`, ADR-818 section 11). Its own binding stored on this device
    (`runner.session`) still comes first (`model.access.binding`)."""
    return replace(desired, bound_family=None, bound_model_id=None, model_id_pref=model, model_required=True)


async def child_model(env: SessionEnv, desired: Desired) -> Desired:
    """The model of a child at its resume, when a stalled start is set up again (`startguard.reconcile`) and when its
    gateway takes a new order (`model.gateways`). A child the hub lists runs the model of its entry, whatever its
    request named: the hub alone decides whether a model still runs, for every agent program (rule E-76, ADR-1027
    amendment of 2026-12-29).

    A child the hub does not list that asked for a model at its start keeps the model its start took as a required
    model. That is the model the hub decided for it, kept with its first instruction
    (`instructions.requested_model`): the request's own, or the one the hub put in its place (the base's model of
    Review 2, ADR-1882 amendment of 2026-12-23), never the request's when the hub decided another; for a child started
    before the start kept it, its request's `model_id` (HOT-31, ADR-641 section 2). Where the hub named no model for it,
    the start kept the empty text: the program's default, so the request's model never comes back and the child keeps
    what `desired_of` found, no model of its own. One that asked for none keeps what `desired_of` found too: the task's
    model as a required model (ADR-641 section 2), else its parent's model for a child whose parent runs on another
    device (ADR-631 section 7), or the owner's default - and the binding the hub lists, for such a child its parent's
    (ADR-791 section 2; `requested` drops it for a child with a model of its own)."""
    if desired.depth == 0:
        return desired
    entry = _own_entry(env, desired.session_id, (desired.task_id, desired.org_id, desired.wg_id))
    if entry is not None:
        return replace(
            desired,
            bound_family=entry.bound_family,
            bound_model_id=entry.bound_model_id,
            model_id_pref=entry.model_id_pref,
            model_required=entry.model_required,
            agent_program=entry.agent_program,
            program=entry.program,
        )
    async with env.transaction() as conn:
        model = await instructions.requested_model(conn, desired.session_id)
    return desired if not model else requested(desired, model)


class Resumer:
    def __init__(self, env: SessionEnv) -> None:
        self.env = env
        self.starter = Starter(env)
        self.attempts: dict[str, int] = {}
        self.unsent: set[str] = set()
        """Sessions whose last resume answered `retry` before its request went to a guest: no guest session was
        created or changed by it."""
        self.opened: set[str] = set()
        """Sessions this process moved to `resuming` and for which no request went to a guest since, by any attempt:
        only such a session may be put back to `suspended` (`_put_back`)."""
        self.locks: dict[str, asyncio.Lock] = {}
        """Per session: one attempt at a time, and none during a `_put_back`; callers with and without the deliverer's
        lock resume a session (`prompts.wake.wake_aside`)."""
        self.brought: dict[str, int] = {}
        """How often this process resumed a session: an attempt that waited for another one sees that one's success."""
        self.taken: set[str] = set()
        """Sessions whose last attempt answered `resumed` since this process moved them to `resuming`: a caller that
        read one `suspended` before sends its guest no second request (`_taken`)."""
        self.resting: dict[str, float] = {}
        """Since when (`env.clock`) a `resuming` session could rest (`rest`)."""
        self.waiting: set[str] = set()
        """Sessions whose last resume waited for room (`vm_full`): their caller names that cause (`subagents.turns`)."""

    async def resume(
        self,
        session: LocalSession,
        amend: Amend | None = None,
        reason: str | None = None,
        *,
        waits_for_room: bool = False,
    ) -> str:
        """`resumed`, `retry` (guest or VM not reachable now, or the store too busy) or the failure reason the session
        ended with; `amend` completes the request of a child session (module docstring), `reason` is the reason of its
        `resuming` transition (`TERMINAL_WAKE`: woken for a person's terminal; `TELEGRAM_WAKE`: resumed by the Telegram
        bridge for a text; `PLATFORM_WAKE`: for a monitor run or a prompt of the platform; None: for a prompt of the
        queue, an instruction or the continuation of a paused turn, whose caller tries again while `resuming`). It runs
        in its turn of the daemon's queue of starts and resumes (`sessions.gate`, HOT-42). A `retry` whose request
        never went out is noted in `unsent`; one whose request went out may have reached the guest with only its answer
        lost. One attempt per session runs at a time: a second one waits, and it is `resumed` without doing anything
        when the session came back meanwhile (`_came_back`, `_move`), so it never disturbs a live session. So is one
        whose caller read the session `suspended` before another attempt resumed it, also while its agent is not ready
        yet (`_taken`): the guest gets one request. A caller that read it `resuming` asks for another request on
        purpose (a prompt the guest lost). A session on its way back without the prompt it was resumed for answers
        `retry` (`waking`), also to one that waited or read an outdated state. `waits_for_room`: a device without room
        for the session's VM answers `retry` and leaves a `suspended` session as it is (`NO_ROOM`)."""
        if reason is None and await self.waking(session):
            return RETRY
        before = self.brought.get(session.id, 0)
        async with self._lock(session.id), self.env.turn("resume", session.id):
            self.waiting.discard(session.id)
            waited = self.brought.get(session.id, 0) != before
            if (waited and await self._came_back(session.id)) or await self._taken(session):
                return RETRY if reason is None and await gate.waking(self.env, session.id) else RESUMED
            if await self._gone(session.id):
                return ENDED
            made: list[str] = []
            try:
                outcome = await self._resume_once(session, amend, made, reason, waits_for_room)
            except PoolTimeout:
                outcome = await self._store_busy(session.id, made)
            if outcome == RESUMED:
                self.brought[session.id] = self.brought.get(session.id, 0) + 1
                self.taken.add(session.id)
            else:
                self.taken.discard(session.id)
            if outcome == RETRY and not made:
                self.unsent.add(session.id)
            else:
                self.unsent.discard(session.id)
            return outcome

    async def waking(self, session: LocalSession) -> bool:
        """An earlier resume already brings the hosted orchestrator's session back without its prompt, which waits for
        the orchestrator's tools (`gate.waking`); False after an attempt that must be made again (`attempts`)."""
        return (
            session.state == "resuming" and session.id not in self.attempts and await gate.waking(self.env, session.id)
        )

    async def wake(
        self,
        session: LocalSession,
        amend: Amend | None = None,
        reason: str = TERMINAL_WAKE,
        *,
        waits_for_room: bool = False,
    ) -> str:
        """Resume `session` - read under its caller's lock - for a wake without a prompt of the queue, with `reason`
        as its `resuming` reason: a person's terminal (`TERMINAL_WAKE`, the default; `Deliverer.wake_session` for a main
        session, `Turns.wake_child` for a subagent) or the platform (`records.PLATFORM_WAKE`, `prompts.wake.wake_vm`
        for a monitor run, a working mode's or a ping's wake, ADR-1495 section 7); the resume's outcome. A wake
        that must be tried again (`RETRY`) before any request went to a guest puts the session back to `suspended`
        (`_put_back`): a session left `resuming` would wait for the hub's
        watchdog to end it, while a suspended one is resumed by the next window, prompt or instruction, and by the next
        round of the platform's wake (`pings.wake`, `modes.drivers`, `monitor.runs`, whose candidates are `idle` or
        `suspended` sessions). A `RETRY` after the request went out keeps `resuming` - the
        guest may have taken it with only its answer lost, and its agent's ready report then makes the session `idle`
        (`sessions.journal`) -, and so does a request of an earlier attempt (another wake, a delivery), also when this
        attempt's request never went out. `waits_for_room` is for a wake nothing of the hub follows once the session
        failed (`NO_ROOM` names them)."""
        outcome = await self.resume(session, amend, reason, waits_for_room=waits_for_room)
        if outcome == RETRY and session.id in self.unsent:
            async with self._lock(session.id):
                await self._put_back(session.id)
        return outcome

    def _lock(self, sid: str) -> asyncio.Lock:
        return self.locks.setdefault(sid, asyncio.Lock())

    async def _put_back(self, sid: str) -> None:
        """After an attempt that must be tried again: the session goes from `resuming` back to `suspended`, but only
        when this process moved it to `resuming` and no attempt sent a request to a guest since (`opened`), so a failed
        resume never undoes another one's success. A session left `resuming` by a restart of the daemon is not put
        back: its guest may have taken a request. One that is not `resuming` any more (stopped, failed, or back
        already) is left alone. The caller holds the session's lock (`_lock`)."""
        if sid not in self.opened:
            return
        async with self.env.transaction() as conn:
            current = await records.get(conn, sid)
            if current is not None and current.state == "resuming":
                fields = {"resume_reason": None}
                await records.advance(conn, self.env.outbox, sid, "suspended", at=self.env.at(), fields=fields)
        self.opened.discard(sid)

    async def rest(self, unneeded: Sequence[LocalSession]) -> None:
        """Let the `resuming` sessions rest whose prompt fell away. `unneeded`: every session of the caller's area that
        is `resuming` with nothing to deliver, read just now (`Deliverer.rest_resuming`, `Turns.rest`); one that stays
        in that list for `REST_S` leaves `resuming`: `idle` when its agent is ready (`_ready_to_rest`), `suspended` when
        no request went to a guest (`_put_back`). One whose request went out and whose agent never got ready is left to
        the hub's watchdog. No session is waited for: one that is being resumed is left for a later call. A
        prompt handed over meanwhile is not lost: the guest types it into an `idle` session as well, and a resume finds
        the session `idle` or `suspended` under the row's lock (`_move`)."""
        env = self.env
        now = env.clock()
        due = {
            session.id
            for session in unneeded
            if (session.resume_reason == records.AGENT_READY or session.id in self.opened)
            and not self._lock(session.id).locked()
        }
        self.resting = {sid: self.resting.get(sid, now) for sid in due}
        for sid in sorted(sid for sid, since in self.resting.items() if now - since >= REST_S):
            if self._lock(sid).locked():
                continue  # a resume of it began while this call let another session rest
            async with self._lock(sid):
                await self._put_back(sid)
                current = await self._ready_to_rest(sid)
            self.resting.pop(sid, None)
            env.line(f"resume_rested session_id={sid} state={'unknown' if current is None else current.state}")

    async def _ready_to_rest(self, sid: str) -> LocalSession | None:
        """`idle` for a session that is `resuming` with its agent ready (`records.AGENT_READY`), `suspended` when its VM
        stopped since (no agent runs there any more); decided under the row's lock, the session as it is then."""
        env = self.env
        async with env.transaction() as conn:
            found = await records.get(conn, sid)
        runs = found is not None and await vm_running(env, found) is not None
        async with env.transaction() as conn:
            await order_lock(conn)  # before the row lock, as `records.advance` takes them
            current = await records.get(conn, sid, lock=True)
            if current is None or (current.state, current.resume_reason) != ("resuming", records.AGENT_READY):
                return current
            return await records.advance(conn, env.outbox, sid, "idle" if runs else "suspended", at=env.at())

    async def _taken(self, session: LocalSession) -> bool:
        """The caller read the session `suspended`, but another attempt of this process resumed it since (`taken`) and
        its agent is not ready yet: its guest has the request."""
        if session.state != "suspended" or session.id not in self.taken:
            return False
        async with self.env.transaction() as conn:
            current = await records.get(conn, session.id)
        if current is None or current.state != "resuming":
            return False
        self.env.line(f"resume_not_needed session_id={session.id} state={current.state}")
        return True

    async def _move(
        self, sid: str, reason: str | None, vm_id: str | None, *, restarted: bool = False
    ) -> LocalSession | None:
        """Step 1: a `suspended` session to `resuming` with `reason` (noted in `opened`); the session as it is then.
        One that is `resuming` already only takes the reason - unless its agent was reported ready on the VM it stays on
        (`vm_id`, None: not known): the guest does not report that again, so the note stays (`records.AGENT_READY`); in
        a VM `restarted` for this resume no agent runs yet, and the new one reports ready itself.
        Any other state is left as it is, read under the row's lock: the session came back or ended after its caller
        read it."""
        env = self.env
        async with env.transaction() as conn:
            await order_lock(conn)  # before the row lock, as `records.advance` takes them
            current = await records.get(conn, sid, lock=True)
            if current is None or current.state not in PAUSED:
                return current
            # the reason stays on the row until the next resume: the journal reads it when the agent is ready
            ready = (current.state, current.resume_reason) == ("resuming", records.AGENT_READY)
            stays = ready and not restarted and vm_id in {None, current.vm_id}
            fields = {"resume_reason": records.AGENT_READY if stays else reason}
            moved = await records.advance(conn, env.outbox, sid, "resuming", at=env.at(), reason=reason, fields=fields)
            current = await records.get(conn, sid)
        if moved is not None:
            self.opened.add(sid)
            self.taken.discard(sid)  # what an earlier resume was answered no longer counts, also if this one is cut off
        return current

    def _not_moved(self, sid: str, current: LocalSession | None) -> str:
        """The outcome for a session `_move` left alone; no guest session is started again and nothing is sent to its
        guest: `ended` when it was stopped or failed meanwhile, else `resumed` - it came back and is live."""
        if current is None or current.state in ENDING:
            self.env.line(f"resume_ended session_id={sid}")
            return ENDED
        self.env.line(f"resume_not_needed session_id={sid} state={current.state}")
        return RESUMED

    async def _came_back(self, sid: str) -> bool:
        """The session another attempt resumed while this one waited is still up, or on its way (`resuming`)."""
        async with self.env.transaction() as conn:
            found = await records.get(conn, sid)
        return found is not None and found.state not in ENDING and found.state != "suspended"

    async def _gone(self, sid: str) -> bool:
        """The session ended or is stopping before its resume began: no VM is restarted or cloned for it."""
        async with self.env.transaction() as conn:
            found = await records.get(conn, sid)
        if found is not None and found.state not in ENDING:
            return False
        self.env.line(f"resume_ended session_id={sid}")
        return True

    async def _store_busy(self, sid: str, made: list[str]) -> str:
        """The store gave no connection in time. A guest session the attempt already created (`made`: its VM) is
        stopped first, so the next attempt finds nothing half done on any VM (review of HOT-42); then the resume is
        tried again, `MAX_ATTEMPTS` times in all (counted with the other retries), before the session fails."""
        env = self.env
        for vm_id in made:
            with contextlib.suppress(Exception):
                await stop_guest(env, sid, vm_id)
        attempts = self.attempts.get(sid, 0) + 1
        self.attempts[sid] = attempts
        if attempts >= MAX_ATTEMPTS:
            self.attempts.pop(sid, None)
            env.line(f"resume_error session_id={sid} error=PoolTimeout")
            return await self._fail(sid, UNEXPECTED)
        env.line(f"resume_deferred session_id={sid} reason=store_busy attempt={attempts} guest_stopped={len(made)}")
        return RETRY

    async def _resume_once(
        self,
        session: LocalSession,
        amend: Amend | None,
        made: list[str],
        reason: str | None = None,
        waits_for_room: bool = False,
    ) -> str:
        env = self.env
        sid = session.id
        desired = await child_model(env, desired_of(env, session))
        placed: VmRow | Exception
        ran = False
        try:
            ran = await vm_running(env, session) is not None
            placed = await self._place(session, desired)
        except StartFailed as exc:
            if self._stays_for_room(session, exc.reason, waits_for_room):
                return RETRY
            placed = exc
        except PoolTimeout:
            raise  # a busy store fails nothing (`resume`)
        except Exception as exc:
            placed = exc  # failed below like any other failure of the resume
        try:
            if reason is None and isinstance(placed, VmRow) and await gate.begins(env, session, placed.id):
                reason = PLATFORM_WAKE  # its prompt waits for the orchestrator's tools: `idle` comes first
            vm_id = None if isinstance(placed, Exception) else placed.id
            current = await self._move(sid, reason, vm_id, restarted=vm_id is not None and not ran)
            if current is None or current.state != "resuming":
                return self._not_moved(sid, current)
            # an earlier attempt's request may have reached the guest, whatever state the caller read (`_create`)
            session = replace(session, state=session.state if sid in self.opened else "resuming")
            try:
                if isinstance(placed, Exception):
                    raise placed
                # the proposal `_resume` resolves lives only for this attempt (`access.attempt`): a failure before the
                # delivery, a retry the session waits for in `resuming` and a cancellation leave none
                with access.attempt(env.context, sid):
                    await self._resume(session, desired, placed, amend, made)
            except Withdrawn:
                # the withdrawal failed the session with its cause (`model_access_unavailable`) and stopped its guest;
                # that cause is never overwritten
                env.line(f"resume_withdrawn session_id={sid}")
                self.attempts.pop(sid, None)
                return ENDED
            except (StartFailed, OrderPending) as exc:
                return await self._not_resumed(session, exc)
            except PoolTimeout:
                raise  # a busy store fails nothing (`resume`)
            except Exception as exc:
                env.line(f"resume_error session_id={sid} error={type(exc).__name__}")
                return await self._fail(sid, UNEXPECTED)
        finally:  # no cycle with the traceback of a failed choice (`GitHubClient._ask`)
            del placed
        self.attempts.pop(sid, None)
        env.line(f"resumed session_id={sid}")
        return RESUMED

    def _stays_for_room(self, session: LocalSession, reason: str, waits_for_room: bool) -> bool:
        """Whether a resume whose VM was not placed for `reason` waits for room before any transition: the session stays
        as it is (`suspended`, not counted as working on the VM), nothing is reported to the hub, and the wait is not
        counted as an attempt. So does every resume on a VM below its reserve (`VM_FULL`, ADR-364 addendum 1; the hub's
        watchdog of undelivered prompts keeps bounding the wait of a prompt), and one on a device without room whose
        failure would be final (`NO_ROOM` with `waits_for_room`)."""
        if reason == VM_FULL:
            self.waiting.add(session.id)
        elif not (reason == NO_ROOM and waits_for_room and session.state == "suspended"):
            return False
        self.env.line(f"resume_deferred session_id={session.id} reason={reason}")
        return True

    async def _not_resumed(self, session: LocalSession, exc: StartFailed | OrderPending) -> str:
        """The outcome of a resume whose steps 3-4 ended early. `OrderPending`: the runner's check refused the
        session's order and the hub's next one is not here yet - nothing went to the guest, and the resume answers
        `retry`. It is never waited for here - a resume runs inside reconcile steps, and only the next device state
        brings the order - and it is not counted as an attempt: `model.ordered` bounds it (`NEXT_S`, `TRIES`). A
        session this process took out of `suspended` goes back to `suspended` (`_put_back`): the callers that
        resume a `suspended` session only - the continuation after a rate limit (`model.retry`), the conflict watch,
        the next prompt - try again with the hub's next order, where a session left `resuming` would be tried by
        none of them. A failed step: `retry` for a guest that cannot be reached, `MAX_ATTEMPTS` times, else the
        session fails with the step's reason."""
        env = self.env
        sid = session.id
        if isinstance(exc, OrderPending):
            env.line(f"resume_deferred session_id={sid} reason=order_pending")
            await self._put_back(sid)
            return RETRY
        attempts = self.attempts.get(sid, 0) + 1
        self.attempts[sid] = attempts
        if exc.reason in RETRIED and attempts < MAX_ATTEMPTS:
            env.line(f"resume_retry session_id={sid} attempt={attempts} reason={exc.reason}")
            return RETRY
        self.attempts.pop(sid, None)
        # an unanswered claim (ADR-775 section 3) is never reported: used up, the session has no access
        reason = access.UNAVAILABLE if exc.reason == access.CLAIM_UNANSWERED else exc.reason
        return await self._fail(sid, reason, exc.details, exc.refusal)

    async def _place(self, session: LocalSession, desired: Desired) -> VmRow:
        """Step 2: the VM the session resumes on (module docstring); `vm_full` when it must wait for room. The VMs whose
        guest lacks the guest change the hub named are left out, and a VM without it fails the resume, as a start's
        (`Starter._ensure_vm`)."""
        prefer = [vm for vm in (session.vm_id, desired.vm_id_pref) if vm is not None]
        avoid: list[str] = []
        if desired.guest_change is not None:
            rows = await vm_records.of_workgroup(self.env.db, session.wg_id)
            avoid = await self.starter._lacking(desired, [row.id for row in rows])
        try:
            bond = Bond(session.id, session.task_id, session.depth, session.vm_id)  # leaves a full VM when safe
            row = await self.env.vms.ensure_vm(
                session.org_id,
                session.wg_id,
                prefer=prefer,
                avoid=avoid,
                bond=bond,
                task_id=session.task_id,
                **vm_choice(desired),
            )
        except RunnerError as exc:
            reason = exc.code if exc.code in VM_REASONS else "vm_start_failed"
            raise StartFailed(reason, failure.vm_details(reason, exc.name), refusal_of(exc)) from None
        await self.starter._holds_change(desired, row.id)
        return row

    async def _resume(
        self, session: LocalSession, desired: Desired, row: VmRow, amend: Amend | None, made: list[str]
    ) -> None:
        """Steps 3-4 on `row` (`_place`). `made` gets the VM on which the guest session is created, before the request
        goes out (its side effects may follow even when the answer is lost)."""
        env = self.env
        moved = row.id != session.vm_id
        if moved and session.depth > 0:
            raise StartFailed("vm_start_failed")  # a child's conversation exists only on its own VM
        if moved:
            # another VM: the session's directories and transcript are not there; it is restored there (KOR-33). The
            # row keeps the old VM until the guest took the request (a retry restores again).
            session = replace(session, vm_id=row.id, state="resuming")
            env.line(f"resume_moved session_id={session.id} vm_id={row.id}")
        env.watch(row)  # a restarted VM: its journal is read at once
        try:
            guest = await env.client(row)
        except RunnerError:
            raise StartFailed("guest_unreachable") from None
        async with guest:
            await self.starter._check_guest(guest, desired)
            # never waiting for an order: a resume runs inside reconcile steps (`model.fallback`, `billing`)
            choice, credential = await self.starter._model(desired, wait=False)
            # the model as the guest of the VM it resumes on may run it (the hub's rule, CLI-355 decision 9)
            choice = await known_model(env, desired, choice, row.id)
            request: dict[str, Any] = {
                "session_id": session.id,
                "task_id": session.task_id,
                "parent_session_id": session.parent_id,
                "depth": session.depth,
                "harness": {"context_markdown": await self.starter._context(desired, row.id)},
                # the first program's default models the hub decided, for the guest of the VM it resumes on
                # (decisions/CLI-355.md decision 9)
                "model": await model_body(env, desired, choice, row.id),
                # on the VM it resumes on: the hosted orchestrator's main session keeps no lifetime across a pause,
                # a golden switch and a move (`sessions.lifetime`, ADR-320 section 4)
                "limits": await lifetime.limits(env, session.id, session.depth, row.id),
                **program_fields(desired),  # the pinned program on every resume (ADR-1027)
                # the task's open pull requests the hub knows, for the guest of the VM it resumes on
                **await pull_repos.fields(env, session.id, session.depth, row.id),
            }
            if amend is not None:
                await amend(session, request)
            # moved: nothing to resume there, the amenders restore the conversation (or take the emergency path);
            # on its own VM only those that hold for every start (the rights profile, ADR-320 §3)
            for amender in env.amenders:
                if moved or amender.on_resume:
                    await amender.amend(env.context, session, request)
            if not moved and session.claude_session_id is not None:
                request["resume_claude_session_id"] = session.claude_session_id
            # the chosen access before the guest session exists, as a start does: every transition from here on names
            # it, so the hub reads the session by its new access - also the one that answers a claim (ADR-775 3)
            # the boot key of the former start is not the one of this guest any more (ADR-538 section 3): none is known
            # until this resume's answer names one
            async with env.transaction() as conn:
                await records.update(
                    conn, session.id, model_access=choice.access, model_id=choice.model_id, boot_key=None
                )
            made.append(row.id)
            self.opened.discard(session.id)
            reported = await self._create(guest, session, request)
            # the check and the delivery under the session's lock (`Provisions.lock`, the lock of `gateways._withdraw`):
            # a withdrawal that ended the session while `_create` ran (its login deleted, `gateways.on_purge`) is seen
            # here, and none can end it between the check and the delivery
            async with access.provisions(env.context).lock(session.id):
                if not await self._withdrawn(session.id) and not await self._record_present(session.id, desired):
                    await self._record_gone(session.id)
                if await self._withdrawn(session.id):
                    # nothing is delivered: the new guest session is stopped, and the cause the withdrawal set stays
                    access.provisions(env.context).proposed.pop(session.id, None)
                    with contextlib.suppress(Exception):
                        await stop_guest(env, session.id, row.id)
                    raise Withdrawn
                fields: dict[str, object] = {"boot_key": reported, **({"vm_id": row.id} if moved else {})}
                async with env.transaction() as conn:
                    await records.update(conn, session.id, **fields)
                await self.starter._provision(guest, session.id, credential, reported, vm_id=row.id)
        await env.vms.touch(row.id)

    async def _record_present(self, session_id: str, desired: Desired) -> bool:
        """The record the resume's provisioning was opened from is still the one this device caches
        (`access.record_present`, read under the session's lock): a purge of it between its opening and here may have
        found the session without that stamp and left it alone (`model.gateways.on_purge`), so the resume checks it
        itself before it delivers anything. The stamp is the one the resume proposed (`access.Provisions.proposed`),
        not yet installed."""
        stamp = access.provisions(self.env.context).proposed.get(session_id)
        return await access.record_present(self.env, stamp, getattr(desired, "agent_program", None))

    async def _record_gone(self, session_id: str) -> None:
        """End a resume whose record was deleted meanwhile (`_record_present`) as the purge's withdrawal ends a session
        that may hold nothing yet: `failed` with `model_access_unavailable`, its stamp dropped and the session marked
        withdrawn (`access.Provisions.withdrawn`), so `_withdrawn` stops the new guest session and nothing is
        delivered. The caller holds the session's lock."""
        env = self.env
        found = access.provisions(env.context)
        found.stamps.pop(session_id, None)
        found.proposed.pop(session_id, None)
        found.withdrawn.add(session_id)
        async with env.transaction() as conn:
            await fail(conn, env.outbox, session_id, access.UNAVAILABLE, at=env.at())
        env.line(f"resume_record_gone session_id={session_id}")

    async def _withdrawn(self, session_id: str) -> bool:
        """A withdrawal ended the session while its resume created the guest session (`gateways._withdraw`: the
        session's mark in `Provisions.withdrawn`, or its state no longer `resuming`)."""
        if session_id in access.provisions(self.env.context).withdrawn:
            return True
        async with self.env.transaction() as conn:
            current = await records.get(conn, session_id)
        return current is None or current.state != "resuming"

    @staticmethod
    async def _create(guest: Any, session: LocalSession, request: Mapping[str, Any]) -> str | None:
        """`POST /v1/sessions` of the resume; the boot key its answer names (`sessions.bootkey`, None for a guest
        without one). A session left `resuming` by an earlier attempt whose request the guest already took may be
        answered `id_conflict` (a name in the context changed meanwhile): the credential that follows still starts
        it, and no boot key is known for it (that answer was lost), so it keeps the former path."""
        try:
            answer = await guest.create_session(request)
        except GuestUnreachable:
            raise StartFailed("guest_unreachable") from None
        except GuestRefused as exc:
            if exc.error == "id_conflict" and session.state == "resuming":
                return None
            details = failure.guest_details("create_session", exc, restore=failure.restored_object(request))
            raise StartFailed(refusal_reason(exc), details) from None
        except GuestError as exc:
            details = failure.guest_details("create_session", exc, restore=failure.restored_object(request))
            raise StartFailed("sandbox_failed", details) from None
        if answer.get("state") != "sandbox_ready":
            raise StartFailed("sandbox_failed")
        return boot_key(answer)

    async def _fail(
        self,
        session_id: str,
        reason: str,
        details: Mapping[str, object] | None = None,
        refusal: Mapping[str, str | int] | None = None,
    ) -> str:
        env = self.env
        env.line(f"resume_failed session_id={session_id} reason={reason}{failure.log_text(details)}")
        async with env.transaction() as conn:
            await fail(
                conn,
                env.outbox,
                session_id,
                reason,
                at=env.at(),
                details=details,
                report_restore=reports_restore(env),
                refusal=reported_refusal(env, refusal),
            )
        with contextlib.suppress(Exception):
            await stop_guest(env, session_id)
        return reason


async def restarted(env: SessionEnv, session: LocalSession, request: Mapping[str, Any]) -> bool:
    """Whether a new main session continues a task that had an earlier session (see the module docstring)."""
    if session.depth != 0:
        return False
    entry = listed(env, session.id)
    if entry is not None and entry.get("resume_from") is not None:
        return True
    initial = request.get("initial_prompt")
    if not isinstance(initial, Mapping):
        return False
    async with env.transaction() as conn:
        prompt = await queue.event(conn, str(initial.get("prompt_id")))
        return prompt is not None and await queue.earlier_of_task(conn, prompt.task_id, prompt.scope_seq)


async def vm_running(env: SessionEnv, session: LocalSession) -> vm_records.VmRow | None:
    """The session's VM when it runs."""
    row = None if session.vm_id is None else await vm_records.get(env.db, session.vm_id)
    return row if row is not None and row.state == "running" else None
