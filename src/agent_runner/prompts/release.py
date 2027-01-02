"""The release of a main session for a move off this device, and the cut of a turn that waits for a work VM (ADR-631
sections 3 and 6, implementation step 2; contracts/changes/ADR-631.md).

The hub asks with `release {reason, within_s, cut, prompt_event_id?}` on a main session of the device state - only a
hub that sends `capacity_move`, or `queue_move` (ADR-953: a move of a task whose work VM start is stuck in the queue,
without the rest of ADR-631); before that the device answers nothing and sends nothing new
(`parse_requests`).
Reconcile step 62 (`apply`) answers each request once with the outbox item `session_release {session_id, outcome,
at}`, in the order of the desired sessions:

- **Locks** (`_take`): the `Deliverer.lock` of the main session (prompt delivery), the `Turns.lock` of every live
  subagent of the task on this device (an instruction is handed over under it) and the per-VM lock of every work VM of
  the task (`WorkVms.vm_lock`), in this order, never the device's admission lock. None is waited for: a lock that is
  held, or that a waiter is about to take, is `busy` at once. Taking a free `asyncio.Lock` does not yield, so
  the checks and the taking are one step of the event loop.
- **Between turns** (`cut` false, section 3 step 2): `releasing` only when, at that moment, `within_s` has not passed
  since this daemon read the request; the main session is `idle` or `suspended`; it is not the main orchestrator's;
  no terminal is attached to it and none attached since the request was read (`terminal.attached.attaches`: the
  record of the idle suspension is not consumed); it has no open delivery row and accepted no prompt since the
  request was read; no subagent of the task is working, resuming or starting, has an instruction waiting or accepted
  one since; the runner holds no continuation of it (`subagents.turns.kept_parents`); no operation of the task is
  open; no work VM start of the task is in flight, no call runs in its VMs (`Calls.running`, `WorkVms.calls`), none
  ended while the decision read the task's scope (`Moves.calls_ended`, read before and under the locks), no job
  runs (also one started with `wait_seconds` 0) and, read last with no `await` before the leaving mark, no browser
  action of the task is in flight (`Moves.acting_of`). Otherwise `busy`.
- **The cut** (`cut` true, section 6 step 3): the gate of the task closes first (`sessions.moving`, no `await` before
  it), so no work VM call, browser action or operation of the task begins during the decision. `cutting` only when
  `within_s` has not passed; the main session is `working` on the turn that the queue prompt `prompt_event_id` started
  (not a `platform_prompt`, not a `typed_prompt`, not a later turn; a turn this daemon did not see begin is not known);
  a work VM start of the task waits in the queue and none clones or boots (the waiting start's own start in flight is
  no reason); no call of the task's sessions is in progress (`Calls.running`) and none that reached a VM ended since
  the turn began (`Moves.effects` counted against `Turn.effects`, no clock compared; `moving.effect_of`: the call
  answered `starting` whose implicit start waits, and a call that failed before it reached a VM, are set aside); no
  delivery row of the session is open and no queue prompt other than
  `prompt_event_id` was handed to it in the turn; no job runs in a work VM of the task or of a subagent; no
  operation of the task of a class other than `read` (`contracts/ops/classes.json`, `READ_TYPES`: no effect outside
  the platform, never a reason, whatever its age) is open (`received`, `accepted`, `executing`), also when it was
  recorded before the turn began (a `browser.open` of an earlier turn whose start is granted during the decision),
  or was recorded since the turn began in any state but `rejected` and `denied` - in both cases the executing
  `workvm.request` or `browser.open` of the main session whose own queue request still waits
  (`Waiter.operation_id`, read after the rows) aside, and those the gate refused; the navigation of a
  `browser.open` to its `url` is an effect as well (`Moves.effects`); no other session of the task works, resumes or
  starts; none of the cases of section 5 (orchestrator, a terminal, a held continuation); and, read last with no
  `await` before the leaving mark, no browser action of the task is in flight (`Moves.acting_of`, from the action's
  leaving check to its end, whatever call or operation it belongs to). Otherwise `busy`, and the gate opens again.
- **`releasing` / `cutting`**: still under the locks, the leaving mark goes on the task's sessions first (their calls
  and operations are refused from now on), the main session moves to `stopping` with `device_short` - only while its
  row, locked in that transaction, is still `idle`/`suspended` (a release) or `working` (a cut) and its turn is the one
  judged (`Moves.turns`: a typed turn accepted meanwhile is not stopped; otherwise `busy` and the marks go again) -
  and, in the same transaction, gets its durable mark (`moving.mark`, with the cut: the refusal and the end's fields
  hold after a restart of the daemon; a mark goes once its session is no longer `stopping`, `moving.drop_marks` in
  `apply`) - the Deliverer refuses a session in that state, a child's instruction is an operation and refused, and a
  typed turn needs the pane, which `stopping` does not have (`terminal.requests.PANE_STATES`) -, and the item is
  written in that transaction too (the stop and its answer commit together); then the locks are let go. From the
  closed gate of a cut on no start of the task is granted (`WorkVms._held`), and from the leaving mark on no browser
  action or navigation goes out (`Browsers._act`; one that passed its leaving check before is counted in flight, so
  the decision answered `busy` and the action goes on). Only after that, without any of them, a
  cut takes the task's starts out of the queue (`WorkVms.withdraw`: an implicit start is cancelled - `_cancel_starts`
  waits for its end and may delete its VM
  under that VM's lock, which the decision may have held -, a `workvm.request` or `browser.open` ends `failed`
  `device_short`; the slot goes to the others) and interrupts the turn (`Deliverer.control`); the gate of a cut
  stays closed until the session ended. The `stopping`/`device_short` transition of the cut session names the cut
  (`cut`, `prompt_event_id`), `cutting` names its prompt, and so does the `stopped`/`device_short` end (`Moves.ends`,
  also when the guest reports the end first), so the hub repeats the turn also after a late answer or a device
  failure right after the cut. The repeat of a cut turn on the next session
  (section 6 step 4) is the hub's
  `failovers` entry with `cut` (`sessions.failover`): the prompt delivery reopens the accepted row of the cut session
  for it, and the restore waits for the cut session's final checkpoint. The session then ends
  `stopped` with `device_short` (`sessions.stop.stop_session`, in the background), its subagents with it (the
  controller ends the children of an ended parent), its work VMs as `session_ended` and its final checkpoint as at
  every end (the observers of the guest's `stopped`). The leaving mark of a session goes once it ended.

**Files git does not hold** (`saved`, `contexts.leaving.holds`): a checkpoint holds no workspace (ADR-072 addendum
2026-12-12), so a move would lose them. Before either decision, without any lock and with no gate closed, the session's
due checkpoint is taken - for a cut always a new one, its turn has worked since the last - within `SAVE_S`; unless it is
complete the answer is `busy` with the hold reason of the switch to a new golden (`workspace_incomplete`,
`checkpoint_due`, ...; ADR-093 section 1), and the task stays where its files are. An export takes seconds, so the
answer is worked out beside the reconcile step (`deciding`): no other session waits for it. Under the locks both
decisions look again (`_stays`, `kept`, `contexts.leaving.kept`: a read, no export): a turn that ended since the
checkpoint made a new one due, and its files are in none yet. A subagent has no checkpoint at all, and its files and its
conversation end with it: while a subagent of the task that worked here (`LocalSession.prompt_turn`) has not ended, the
answer is `subagent_files` - before any export, and again under the locks.
What a cut turn writes between its export and the locks (`_scope` asks the work VMs for their jobs, at most `JOBS_S`) is
in no checkpoint and is not looked for: an export under the locks would hold them for seconds, and the turn is delivered
again from its prompt on the next session, which does those last seconds of its work anew.

Each request is answered once (`answered`, keyed by the session and the request's `requested_at`, its identity: a
request the hub asks again after `busy` or a timeout is a new one and is answered again); a request whose
session this daemon does not run, or that ended or is ending, gets no answer (the hub's `RELEASE_TIMEOUT` ends it).
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast

from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.prompts import queue
from agent_runner.reconcile import wire
from agent_runner.sessions import moving, records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.moving import Moves, moves_of
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.stop import stop_session
from agent_runner.subagents import instructions
from agent_runner.subagents.turns import continued, kept_parents
from agent_runner.terminal import attached

ATTRIBUTE = "prompt_releaser"
ITEM = "session_release"
REASON = "device_short"
MOVE_REASONS = frozenset({REASON})
"""`contracts/common.json#/$defs/move_reason`."""
RELEASING, CUTTING, BUSY = "releasing", "cutting", "busy"
RELEASE_KEYS = frozenset({"reason", "within_s", "cut", "prompt_event_id", "requested_at"})
_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
WITHIN_MAX = 3600
RELEASABLE = frozenset({"idle", "suspended"})
"""States of a main session that is between its turns."""
ENDING = frozenset({"stopping", *records.FINAL})
TURNING = frozenset({"working", "resuming", *records.START_CHAIN})
"""States of a subagent that has, or is about to begin, a turn."""
START_TYPES = frozenset({"workvm.request", "browser.open"})
"""The operations whose start may be the one a cut turn waits for."""
READ_TYPES = frozenset(
    {
        "dfx.debug",
        "github.bundle",
        "github.checkout",
        "github.get_checks",
        "github.get_issue",
        "github.get_job_logs",
        "github.get_pull_request",
        "github.list_commits",
        "github.list_identities",
        "github.list_issues",
        "github.list_pull_requests",
        "github.list_repositories",
        "github.list_reviews",
        "github.request_connection",
        "loki.query",
        "mail.find",
        "milestone.list",
        "milestone.show",
        "monitor.result",
        "pull.note_list",
        "task.todo_list",
        "telegram.find",
    }
)
"""The operation types of class `read` (`contracts/ops/classes.json`; `tests/platform/runner/prompts/test_release.py`
compares them, `test_the_read_types_are_the_types_of_class_read_of_the_contract`): no effect outside the platform.
Every other type - also one this list does not know - is an effect."""
JOBS_S = 5.0
"""How long the decision asks the task's work VMs for their jobs before it takes its locks; no answer in time is
`busy` (nothing is ended on a guess)."""
SAVE_S = 20.0
"""How long a decision waits for the session's checkpoint before it takes its locks; none in time is `busy`."""
WITHDRAW_S = 10.0
"""How long a cut waits for the withdrawn requests to leave the queue (they leave at their next look, at once)."""


@dataclass(frozen=True)
class Request:
    """One `release` of the device state."""

    session_id: str
    reason: str
    within_s: int
    cut: bool
    prompt_event_id: str | None
    requested_at: str
    """The hub's time of the request: its identity. The hub asks again after `busy` or a timeout with a new one."""

    @property
    def key(self) -> tuple[str, str]:
        """Which request this is: the session and the hub's time of the request (answered once each)."""
        return (self.session_id, self.requested_at)


@dataclass(frozen=True)
class Seen:
    """When this daemon first read a request: its clock (for `within_s`), the store's time (Unix seconds; every time it
    is compared with is a store time as well) and the attaches of the session then."""

    clock: float
    store_at: float
    attaches: int


@dataclass(frozen=True)
class Scope:
    """What the decision reads before it takes its locks: the other live sessions of the task here, the task's work
    VMs and whether a job runs in one of them (read with a bound, `JOBS_S`; no lock is held meanwhile)."""

    children: list[LocalSession]
    vms: list[Any]
    jobs: bool


class Locks(Protocol):
    def lock(self, session_id: str) -> asyncio.Lock: ...


class Saved(Protocol):
    """Why the session must stay for what a move would lose, None when nothing holds it (`contexts.leaving.holds`)."""

    async def __call__(self, session: LocalSession, *, fresh: bool) -> str | None: ...


class Kept(Protocol):
    """The same as the checkpoint stands now, without taking one (`contexts.leaving.kept`): asked under the locks."""

    async def __call__(self, session: LocalSession) -> str | None: ...


class Interrupts(Locks, Protocol):
    async def control(self, session_id: str, action: str) -> bool: ...


def answers(desired: Mapping[str, Any]) -> bool:
    """The hub takes the answers to release requests: it sends `capacity_move` (ADR-631) or `queue_move` (ADR-953: it
    moves only a task whose work VM start is stuck in the queue; nothing else of ADR-631)."""
    return desired.get("capacity_move") is not None or desired.get("queue_move") is not None


def parse_requests(desired: Mapping[str, Any]) -> list[Request]:
    """The release requests of the desired sessions - none from a hub that sends neither `capacity_move` nor
    `queue_move` (`answers`); a malformed one fails the step like any malformed field of the device state."""
    if not answers(desired):
        return []
    found = []
    for item in wire.array(desired.get("sessions", []), "sessions"):
        data = wire.obj(item, "sessions")
        if data.get("release") is None:
            continue
        body = wire.obj(data["release"], "sessions")
        reason, within, cut, prompt, requested = (
            body.get(key) for key in ("reason", "within_s", "cut", "prompt_event_id", "requested_at")
        )
        valid = (
            set(body) <= RELEASE_KEYS
            and reason in MOVE_REASONS
            and type(within) is int
            and 1 <= within <= WITHIN_MAX
            and type(cut) is bool
            and (prompt is None) != cut
            and isinstance(requested, str)
            and _TIME_RE.fullmatch(requested) is not None
        )
        if not valid:
            raise wire.ResponseInvalid("sessions")
        found.append(
            Request(
                session_id=wire.uuid_text(data.get("session_id"), "sessions"),
                reason=str(reason),
                within_s=cast(int, within),
                cut=bool(cut),
                prompt_event_id=None if prompt is None else wire.uuid_text(prompt, "sessions"),
                requested_at=cast(str, requested),
            )
        )
    return found


async def _store_now(conn: Any) -> float:
    """The store's time (Unix seconds): the clock of `accepted_at` and the delivery rows the decision compares with."""
    cur = await conn.execute("SELECT extract(epoch FROM clock_timestamp())::float8")
    row = await cur.fetchone()
    assert row is not None
    return float(row[0])


WAITERS = "_waiters"
"""The attribute of `asyncio.Lock` that holds its waiters (CPython 3.11-3.14, `asyncio.mixins`/`locks`). asyncio has no
public way to ask whether a released lock is already promised to a waiter; `_free` reads it, and
`tests/platform/runner/prompts/test_release.py` fails loudly when a Python version drops or renames it."""


def _free(lock: asyncio.Lock) -> bool:
    """Neither held nor about to be taken by a waiter: `acquire` takes it without yielding. A lock without the
    attribute `WAITERS` (a Python that changed it) counts as busy - the decision never waits on a guess."""
    if not hasattr(lock, WAITERS):
        return False
    waiters = getattr(lock, WAITERS) or ()
    return not lock.locked() and all(waiter.cancelled() for waiter in waiters)


class Releaser:
    def __init__(
        self,
        env: SessionEnv,
        *,
        deliverer: Interrupts,
        turns: Locks | None,
        workvms: Any,
        calls: Any,
        end: Callable[[str], Awaitable[bool]] | None = None,
        saved: Saved | None = None,
        kept: Kept | None = None,
    ) -> None:
        self.env = env
        self.moves: Moves = moves_of(env.context)
        self.deliverer = deliverer
        self.turns = turns
        """The subagent controller's turns (`Turns.lock`); None on a device without subagents."""
        self.workvms = workvms
        """The device's `WorkVms`; None without work VMs."""
        self.calls = calls
        """The daemon's `workvm.journal.Calls` (`running` per session)."""
        self.end = end or self._stop
        self.saved = saved
        """What a move would lose (module docstring); None on a device without checkpoints."""
        self.kept = kept
        """`saved` as it stands under the locks, None like it."""
        self.deciding: dict[tuple[str, str], asyncio.Task[None]] = {}
        """The requests (`Request.key`) whose decision waits for a checkpoint, beside the reconcile step."""
        self.seen: dict[tuple[str, str], Seen] = {}
        """Per request (`Request.key`) when this daemon first read it."""
        self.answered: set[tuple[str, str]] = set()
        """The requests answered (`Request.key`): a request the hub asks again after `busy` or a timeout is a new
        one and is answered again."""
        self.ending: set[asyncio.Task[None]] = set()

    def line(self, text: str) -> None:
        self.env.log(f"runner.prompts {text}")

    async def _stop(self, session_id: str) -> bool:
        """`stopping` and `stopped` with `device_short`; the end of a cut session names `cut` and `prompt_event_id`
        (`sessions.stop` looks them up, `moving.move_end`)."""
        return await stop_session(self.env, session_id, REASON)

    # -- the step ------------------------------------------------------------------------------------------------

    async def apply(self, desired: Mapping[str, Any]) -> None:
        """Reconcile step 62: every request of the device state once, then the marks of ended sessions go."""
        requests = parse_requests(desired)
        wanted = {request.key for request in requests}
        for key in [known for known in self.seen if known not in wanted]:
            del self.seen[key]
        self.answered &= wanted
        for request in requests:
            await self.handle(request)
        await self.prune()
        async with self.env.transaction() as conn:  # the marks of sessions that ended go
            await moving.drop_marks(conn)

    async def handle(self, request: Request) -> str | None:
        """Answer one request (module docstring); the outcome, None when it gets no answer (now or again)."""
        if request.key in self.answered or request.key in self.deciding:
            return None
        async with self.env.transaction() as conn:
            session = await records.get(conn, request.session_id)
            if session is None or session.depth != 0 or session.state in ENDING:
                return None
            if request.key not in self.seen:  # a new request: read now, on the store's clock
                self.seen[request.key] = Seen(self.env.clock(), await _store_now(conn), attached.attaches(session.id))
        seen = self.seen[request.key]
        if self.saved is None:
            return await self._decide(session, request, seen)
        task = asyncio.ensure_future(self._decide_saved(self.saved, session, request, seen))
        self.deciding[request.key] = task
        task.add_done_callback(lambda _task: self.deciding.pop(request.key, None))
        return None

    async def _decide(self, session: LocalSession, request: Request, seen: Seen) -> str:
        outcome = await (self._cut(session, request, seen) if request.cut else self._release(session, request, seen))
        self.answered.add(request.key)
        return outcome

    async def _decide_saved(self, saved: Saved, session: LocalSession, request: Request, seen: Seen) -> None:
        """The decision after the session's checkpoint (module docstring, "Files git does not hold"). A failure leaves
        the request unanswered: the next reconcile step decides again."""
        try:
            why = self._child_files(await self._others(session))  # no export for a task that stays anyway
            if why is None:
                try:
                    why = await asyncio.wait_for(saved(session, fresh=request.cut), SAVE_S)
                except TimeoutError:
                    why = "checkpoint_due"
            if why is None:
                await self._decide(session, request, seen)
                return
            await self._answer(session, BUSY, why, requested_at=request.requested_at)
            self.answered.add(request.key)
        except Exception as exc:
            self.line(f"release_failed session_id={session.id} error={type(exc).__name__}")

    async def prune(self) -> None:
        """What moves keep per session goes when the session ended here (or is gone from the store): the leaving
        marks, turns and end fields."""
        known = set(self.moves.leaving) | set(self.moves.turns) | set(self.moves.ends)
        if not known:
            return
        async with self.env.transaction() as conn:
            live = {session.id for session in await records.listed(conn)}
        self.moves.forget([session_id for session_id in known if session_id not in live])

    async def settle(self) -> None:
        """Until every decision and every end begun here finished (tests, shutdown)."""
        while self.deciding:
            await asyncio.gather(*list(self.deciding.values()), return_exceptions=True)
            await asyncio.sleep(0)  # the done callbacks take them out
        while self.ending:
            await asyncio.gather(*list(self.ending), return_exceptions=True)

    # -- between turns -------------------------------------------------------------------------------------------

    async def _release(self, session: LocalSession, request: Request, seen: Seen) -> str:
        ended = self.moves.calls_ended(session.task_id)  # a call that begins and ends while `_scope` reads is seen
        scope = await self._scope(session)
        locks = await self._take(session, scope.children, scope.vms)
        if locks is None:
            return await self._answer(session, BUSY, "locked", requested_at=request.requested_at)
        try:
            fresh = await self._fresh(session, scope.children)
            if isinstance(fresh, str):
                return await self._answer(session, BUSY, fresh, requested_at=request.requested_at)
            session, children = fresh
            if self.moves.calls_ended(session.task_id) != ended:
                return await self._answer(session, BUSY, "workvm", requested_at=request.requested_at)
            why = await self._stays(session, children)
            judged = self.moves.turns.get(session.id)  # `_between_turns` judges the session with it, no await between
            why = why or await self._between_turns(session, request, seen, children, scope) or self._acting(session)
            if why is not None:
                return await self._answer(session, BUSY, why, requested_at=request.requested_at)
            answer = self._body(session, RELEASING, requested_at=request.requested_at)
            if not await self._leave(session, children, answer, states=RELEASABLE, turn=judged):
                return await self._answer(session, BUSY, "state", requested_at=request.requested_at)
            return self._said(session, RELEASING)
        finally:
            for lock in reversed(locks):
                lock.release()
            self._end_later(session)

    async def _between_turns(  # noqa: PLR0911 - one return per reason
        self, session: LocalSession, request: Request, seen: Seen, children: list[LocalSession], scope: Scope
    ) -> str | None:
        """Why the session cannot be released now (module docstring), None when it can; `session` and `children` as
        read again under the locks (`_fresh`)."""
        sid, ids = session.id, [child.id for child in children]
        if (why := self._common(session, request, seen)) is not None:
            return why
        if session.state not in RELEASABLE:
            return "state"
        async with self.env.transaction() as conn:
            if sid in await orchestrator_store.session_ids(conn):
                return "orchestrator"
            if sid in await queue.sessions_with_open_rows(conn):
                return "prompt"
            accepted = await queue.last_accepted(conn, sid)  # a store time, as `seen.store_at`
            if accepted is not None and accepted.timestamp() >= seen.store_at:
                return "prompt"
            if any(child.state in TURNING for child in children) or await self._instructed(conn, ids, seen):
                return "subagent"
            if sid in await kept_parents(conn):
                return "kept"
            if await self._open_operations(conn, session.task_id):
                return "operation"
        return await self._workvm_busy(session, ids, scope, cut=False)

    # -- the cut -------------------------------------------------------------------------------------------------

    async def _cut(self, session: LocalSession, request: Request, seen: Seen) -> str:
        self.moves.gated.add(session.task_id)  # the gate first: no await before it
        cut = False
        try:
            scope = await self._scope(session)
            locks = await self._take(session, scope.children, scope.vms)
            if locks is None:
                return await self._answer(session, BUSY, "locked", requested_at=request.requested_at)
            try:
                fresh = await self._fresh(session, scope.children)
                if isinstance(fresh, str):
                    return await self._answer(session, BUSY, fresh, requested_at=request.requested_at)
                session, children = fresh
                why = await self._stays(session, children)
                judged = self.moves.turns.get(session.id)  # the turn `_cuttable` reads first, no await between
                why = why or await self._cuttable(session, request, seen, children, scope) or self._acting(session)
                if why is not None:
                    return await self._answer(session, BUSY, why, requested_at=request.requested_at)
                # under the locks only `stopping` and `cutting`: the start is withdrawn after they are let go; the
                # answer and the end name the cut prompt, so the hub repeats it also after a late answer
                assert request.prompt_event_id is not None  # `parse_requests`: a cut always names it
                ends = {"cut": True, "prompt_event_id": request.prompt_event_id}
                answer = self._body(
                    session, CUTTING, prompt_event_id=request.prompt_event_id, requested_at=request.requested_at
                )
                if not await self._leave(session, children, answer, ends, states=frozenset({"working"}), turn=judged):
                    return await self._answer(session, BUSY, "state", requested_at=request.requested_at)
                cut = True
                return self._said(session, CUTTING)
            finally:
                for lock in reversed(locks):
                    lock.release()
                self._end_later(session, cut=cut)
        finally:
            if not cut:
                self.moves.gated.discard(session.task_id)  # `busy`: the task's calls and operations go on
                if self.workvms is not None:
                    self.workvms.wake()  # and its starts the gate held (`WorkVms._held`) look again at once

    async def _cuttable(  # noqa: PLR0911 - one return per reason
        self, session: LocalSession, request: Request, seen: Seen, children: list[LocalSession], scope: Scope
    ) -> str | None:
        """Why the turn cannot be cut now (module docstring), None when it can; `session` and `children` as read again
        under the locks (`_fresh`)."""
        sid, task_id, ids = session.id, session.task_id, [child.id for child in children]
        if (why := self._common(session, request, seen)) is not None:
            return why
        if session.state != "working":
            return "state"
        turn = self.moves.turns.get(sid)
        if turn is None or turn.prompt_id != request.prompt_event_id:
            return "turn"
        if turn.reason is not None:
            return turn.reason  # `platform_prompt` or `typed_prompt`: the hub has no prompt event to deliver again
        if any(child.state in TURNING for child in children):
            return "subagent"
        async with self.env.transaction() as conn:
            if sid in await orchestrator_store.session_ids(conn):
                return "orchestrator"
            if sid in await continued(conn):
                return "kept"
            if sid in await queue.sessions_with_open_rows(conn) or await self._handed(
                conn, sid, turn.prompt_id, turn.at
            ):
                return "prompt"  # a follow-up handed over would be typed after the interrupt and never repeated
            if await self._effect_operations(conn, session, turn.at):
                return "operation"
        if self.moves.effects_of(task_id) != turn.effects:  # counted, never compared across clocks
            return "effect"
        # only a start of the main session's running turn waits: its task scope, its own scope, its executing
        # `workvm.request`/`browser.open` (a subagent's start is never the reason of a cut)
        if self.workvms is None or not self.workvms.waiting(task_id, sid) or self.workvms.booting(task_id):
            return "no_start"
        return await self._workvm_busy(session, ids, scope, cut=True)

    async def _cutting(self, session: LocalSession, session_ids: set[str]) -> None:
        """The cut after the decision's locks were let go (the session is `stopping`, `cutting` is written, the gate
        is closed): the task's starts out of the queue - an implicit start is cancelled, also one that already left
        the queue and boots (`_cancel_starts` waits for its end and may delete its VM under that VM's lock, which the
        decision held), a request ends `device_short` -, then the turn is interrupted."""
        waiting = await self.workvms.withdraw(session.task_id, session_ids)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.gather(*(waiter.left.wait() for waiter in waiting)), WITHDRAW_S)
        await self.deliverer.control(session.id, "interrupt")

    # -- shared --------------------------------------------------------------------------------------------------

    @staticmethod
    def _child_files(children: Sequence[LocalSession]) -> str | None:
        """`subagent_files` while a subagent that worked here has not ended (module docstring, "Files git does not
        hold"): every accepted prompt of a subagent counts its turn (`subagents.session_state`)."""
        return "subagent_files" if any(child.prompt_turn is not None for child in children) else None

    async def _stays(self, session: LocalSession, children: Sequence[LocalSession]) -> str | None:
        """Under the locks, before the other checks of either decision: why a move would lose files as things stand
        now (module docstring, "Files git does not hold"), None when it would not. It reads and never exports. A prompt
        accepted after it is still seen by those checks."""
        found = self._child_files(children)
        return found if found is not None or self.kept is None else await self.kept(session)

    async def _others(self, session: LocalSession) -> list[LocalSession]:
        """The other live sessions of the task on this device."""
        async with self.env.transaction() as conn:
            local = await records.listed(conn, task_id=session.task_id)
        return [other for other in local if other.id != session.id]

    def _acting(self, session: LocalSession) -> str | None:
        """`browser` while a browser action of the task is in flight (`Moves.acting_of`). Read last, with no `await`
        between it and `_leave`'s leaving mark: an action that passes its leaving check after it is counted here,
        one that comes later is refused by the mark (`Browsers._act`)."""
        return "browser" if self.moves.acting_of(session.task_id) else None

    def _common(self, session: LocalSession, request: Request, seen: Seen) -> str | None:
        """The checks of both kinds that need no store: the time, and a person's terminal."""
        if self.env.clock() - seen.clock > request.within_s:
            return "late"
        if session.id in attached.sessions() or attached.attaches(session.id) != seen.attaches:
            return "terminal"
        return None

    async def _scope(self, session: LocalSession) -> Scope:
        """Before the locks (`Scope`): the other live sessions of the task here, the task's work VMs (also those of its
        subagents) and their jobs - asked with the bound `JOBS_S`, no answer in time counts as a running job."""
        children = await self._others(session)
        vms = [] if self.workvms is None else await self.workvms.task_vms(session.task_id)
        jobs = False
        if vms:
            try:
                jobs = await asyncio.wait_for(self.workvms.jobs_running(vms), JOBS_S)
            except TimeoutError:
                jobs = True
        return Scope(children, vms, jobs)

    async def _fresh(
        self, session: LocalSession, children: list[LocalSession]
    ) -> tuple[LocalSession, list[LocalSession]] | str:
        """Under the locks: the main session and the task's other sessions read again, in one transaction, so the
        decision judges their states as they are now - a turn that began or a subagent that started since `_scope`.
        A session that ended meanwhile is `state`; a subagent the locks do not cover (it started since) is `scope`."""
        async with self.env.transaction() as conn:
            current = await records.get(conn, session.id)
            local = await records.listed(conn, task_id=session.task_id)
        if current is None or current.state in ENDING:
            return "state"
        others = [other for other in local if other.id != session.id]
        if {other.id for other in others} != {child.id for child in children}:
            return "scope"
        return current, others

    async def _take(
        self, session: LocalSession, children: list[LocalSession], vms: list[Any]
    ) -> list[asyncio.Lock] | None:
        """Every lock of the decision when all are free (module docstring), else None; nothing is waited for: a free
        lock's `acquire` returns without yielding, so no other task runs between the look and the last one taken."""
        locks = [self.deliverer.lock(session.id)]
        if self.turns is not None:
            locks += [self.turns.lock(child.id) for child in children]
        if self.workvms is not None:
            locks += [self.workvms.vm_lock(vm.id) for vm in vms]
        if not all(_free(lock) for lock in locks):
            return None
        for lock in locks:
            await lock.acquire()
        return locks

    async def _workvm_busy(self, session: LocalSession, ids: Sequence[str], scope: Scope, *, cut: bool) -> str | None:
        """Calls, starts and jobs of the task's work VMs: the calls in progress checked again under the locks, the jobs
        as `_scope` read them (also one started with `wait_seconds` 0, also in a subagent's VM); a cut's own waiting
        start is no reason (`_cuttable`)."""
        if any(self.calls.running.get(sid, 0) for sid in (session.id, *ids)):
            return "workvm"
        if self.workvms is None:
            return None
        if self.workvms.calls_in(scope.vms):
            return "workvm"
        if not cut and self.workvms.in_flight(session.task_id, {session.id, *ids}):
            return "workvm"
        return "workvm" if scope.jobs else None

    async def _instructed(self, conn: Any, child_ids: list[str], seen: Seen) -> bool:
        """An instruction to a subagent waits to be handed over or to be accepted, or was accepted since the request
        was read; one the agent did not take (`Instruction.not_taken`) waits for nothing."""
        if not child_ids:
            return False
        cur = await conn.execute(
            "SELECT 1 FROM runner.subagent_instruction i WHERE i.child_session_id = ANY(%s::uuid[])"
            f" AND ((i.accepted_at IS NULL AND i.ended_at IS NULL AND {instructions.LIVE})"
            " OR i.accepted_at >= %s) LIMIT 1",
            (child_ids, datetime.fromtimestamp(seen.store_at, UTC)),
        )
        return await cur.fetchone() is not None

    @staticmethod
    async def _handed(conn: Any, session_id: str, prompt_id: str | None, since: float) -> bool:
        """A queue prompt other than the one that started the turn was handed to the session since the turn began."""
        cur = await conn.execute(
            "SELECT 1 FROM runner.prompt_delivery WHERE session_id = %s AND event_id::text IS DISTINCT FROM %s"
            " AND state IN ('registered', 'typed', 'accepted') AND updated_at >= to_timestamp(%s) LIMIT 1",
            (session_id, prompt_id, since),
        )
        return await cur.fetchone() is not None

    async def _open_operations(self, conn: Any, task_id: str) -> bool:
        cur = await conn.execute(
            "SELECT id::text FROM runner.operation WHERE task_id = %s"
            " AND state IN ('received', 'accepted', 'executing')",
            (task_id,),
        )
        return any(str(row[0]) not in self.moves.refused for row in await cur.fetchall())

    async def _effect_operations(self, conn: Any, session: LocalSession, since: float) -> bool:
        """An operation of the task of a class other than `read` that keeps the turn (module docstring): every open one
        (`received`, `accepted`, `executing`) whatever its time - also one recorded before the turn began, such as a
        `browser.open` of an earlier turn whose start is granted during the decision -, and every one recorded since
        the turn began in any state but `rejected` and `denied`. An operation of class `read` (`READ_TYPES`) has no
        effect outside the platform and never keeps it, whatever its age or state. Set aside are also those the gate
        refused and the executing `workvm.request` or `browser.open` of the main session whose own start still waits in
        the queue (`Waiter.operation_id`, read after the rows, so a start granted meanwhile counts): the cut
        withdraws it."""
        cur = await conn.execute(
            "SELECT id::text, type, state FROM runner.operation WHERE task_id = %s"
            " AND (state IN ('received', 'accepted', 'executing')"
            " OR (created_at >= to_timestamp(%s) AND state NOT IN ('rejected', 'denied')))",
            (session.task_id, since),
        )
        found = await cur.fetchall()
        waits: set[str | None] = (
            set()
            if self.workvms is None
            else {waiter.operation_id for waiter in self.workvms.waiting(session.task_id, session.id)}
        )
        for operation_id, op_type, state in found:
            if op_type in READ_TYPES or str(operation_id) in self.moves.refused:
                continue
            if op_type in START_TYPES and state == "executing" and str(operation_id) in waits:
                continue  # the main session's request whose own start waits: the cut withdraws it
            return True
        return False

    async def _leave(
        self,
        session: LocalSession,
        children: list[LocalSession],
        answer: Mapping[str, object],
        ends: dict[str, object] | None = None,
        *,
        states: frozenset[str],
        turn: moving.Turn | None,
    ) -> bool:
        """The leaving mark on the task's sessions here and the fields of the main session's end (`Moves.ends`: none
        after a release, `cut` and `prompt_event_id` after a cut), then the main session `stopping` with
        `device_short` - only while it is still as the decision judged it: its row, locked in this transaction, in
        `states`, and its turn (`Moves.turns`) the one judged (a typed turn accepted since, or a turn that began, is
        not stopped). Its durable mark and the answer `answer` (`releasing` or `cutting`, `_body`) are written in the
        same transaction, so the stop and its answer commit together or not at all (the outbox items of the
        transaction are written at its end, after the row lock and the mark: the lock order of `sync.outbox.deferred`).
        False, and the marks taken back, otherwise - also when a write fails."""
        for leaving in (session, *children):
            self.moves.leaving[leaving.id] = leaving.task_id
        self.moves.ends[session.id] = dict(ends or {})
        left = unchanged = False
        try:
            async with self.env.transaction() as conn:
                current = await records.get(conn, session.id, lock=True)
                same_turn = self.moves.turns.get(session.id) is turn
                unchanged = current is not None and current.state in states and same_turn
                if unchanged:
                    # the `stopping` of a cut session names the cut as well: the first the hub learns of it (a device
                    # failure right after it still repeats the prompt, ADR-631 section 3 step 4)
                    await records.advance(
                        conn, self.env.outbox, session.id, "stopping", at=self.env.at(), reason=REASON,
                        extra=ends or None,
                    )  # fmt: skip
                    await moving.mark(conn, session.id, session.task_id, ends)  # its refusals and end survive a restart
                    await self.env.outbox.enqueue(conn, ITEM, answer)  # the answer commits with the stop
            left = unchanged  # committed
        finally:
            if not left:
                for leaving in (session, *children):
                    self.moves.leaving.pop(leaving.id, None)
                self.moves.ends.pop(session.id, None)
        return left

    async def _answer(self, session: LocalSession, outcome: str, why: str | None = None, *, requested_at: str) -> str:
        """The item `session_release` of a `busy` in its own transaction (`releasing` and `cutting` are written with the
        stop, `_leave`) and its log line."""
        async with self.env.transaction() as conn:
            await self.env.outbox.enqueue(conn, ITEM, self._body(session, outcome, requested_at=requested_at))
        return self._said(session, outcome, why)

    def _body(
        self, session: LocalSession, outcome: str, *, requested_at: str, prompt_event_id: str | None = None
    ) -> dict[str, str]:
        """The body of the item `session_release` (once per request; it echoes the request's `requested_at`, so the hub
        matches a late answer to its request; `cutting` names the cut prompt)."""
        body = {"session_id": session.id, "outcome": outcome, "at": self.env.at(), "requested_at": requested_at}
        if prompt_event_id is not None:
            body["prompt_event_id"] = prompt_event_id
        return body

    def _said(self, session: LocalSession, outcome: str, why: str | None = None) -> str:
        """The log line of an answer written; the outcome."""
        self.line(f"release session_id={session.id} outcome={outcome}" + ("" if why is None else f" why={why}"))
        return outcome

    def _end_later(self, session: LocalSession, *, cut: bool = False) -> None:
        """After `releasing` or `cutting` (the session is leaving), with the decision's locks let go: end it in the
        background - after a cut first the start and the turn (`_cutting`)."""
        if self.moves.leaving.get(session.id) is None:
            return
        task = asyncio.ensure_future(self._ended(session, cut=cut))
        self.ending.add(task)
        task.add_done_callback(self.ending.discard)

    async def _ended(self, session: LocalSession, *, cut: bool) -> None:
        session_id = session.id
        try:
            if cut:
                leaving = {sid for sid, task_id in self.moves.leaving.items() if task_id == session.task_id}
                await self._cutting(session, leaving)
            stopped = await self.end(session_id)
        except Exception as exc:  # the session stays `stopping`: the session area's reconcile ends it
            self.line(f"release_end_failed session_id={session_id} error={type(exc).__name__}")
            return
        finally:
            if cut:
                self.moves.gated.discard(session.task_id)  # its sessions are refused by the leaving mark from now on
                self.workvms.wake()
        self.line(f"release_ended session_id={session_id} stopped={int(stopped)}")


def existing(context: Any) -> Releaser | None:
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, Releaser) else None


def install(context: Any, releaser: Releaser) -> Releaser:
    setattr(context, ATTRIBUTE, releaser)
    return releaser


def releaser_for(context: Any) -> Releaser | None:
    """The daemon's releaser over the prompt delivery, the subagent controller and the work VMs; None while the
    device is not enrolled."""
    found = existing(context)
    if found is not None:
        return found
    from agent_runner.contexts import leaving  # noqa: PLC0415 - the checkpoints import the prompt area
    from agent_runner.prompts.deliver import deliverer_for  # noqa: PLC0415 - the delivery imports this area
    from agent_runner.subagents.controller import controller_for  # noqa: PLC0415
    from agent_runner.workvm.journal import calls_for  # noqa: PLC0415
    from agent_runner.workvm.service import workvms_for  # noqa: PLC0415

    deliverer = deliverer_for(context)
    if deliverer is None:
        return None
    controller = controller_for(context)

    async def saved(session: LocalSession, *, fresh: bool) -> str | None:
        return await leaving.holds(context, session, fresh=fresh)

    async def kept(session: LocalSession) -> str | None:
        return await leaving.kept(context, session)

    built = Releaser(
        deliverer.env,
        deliverer=deliverer,
        turns=None if controller is None else controller.turns,
        workvms=workvms_for(context),
        calls=calls_for(context),
        saved=saved,
        kept=kept,
    )
    return install(context, built)
