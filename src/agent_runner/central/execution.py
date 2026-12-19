"""The central executor's execution of the operations the hub routed to it (rule E-62, ADR-538 section 4b, step P4
part 6; 03-api.md sections 4.16a, 6.1 and 8.3; 04-crypto.md sections 4.15f and 4.15g; the protocol loop
`agent_runner.central.operations`, the hub side `agent_hub.central.device_state`).

Every entry of `central.operations` that names the hand-over (`handover`, `boot_key`, `boot_sig`; `operations.routed`)
is an operation the hub accepted and routed to this executor at its registration: this executor - not the session's
device - ends it and reports its result event and its steps in its own outbox (`operation_transition`, 03-api.md
section 8.3). Each round (`Execution.round`, which `run` calls after the protocol's round of pre-checks, re-deliveries
and due posts) takes every such entry and, in this order:

1. skips it while this executor keeps a copy of its result (the protocol loop posts and serves it) or already ended it
   here (`runner.central_ended`, below);
2. waits while its own verified platform log does not certify the registering device (`device_unknown`, nothing is
   written);
3. fails it `params_invalid` when the registering device's `boot_sig` over the session's boot key does not verify with
   that device's key (`handover.verify_boot`): nothing is ever sealed to such a key (04-crypto.md section 4.15f);
4. fails it `params_lost`, retryable, when it keeps no items of a pre-check of that operation (`Kept.params`): it
   executes only parameters it kept from a pre-check request of exactly that operation (03-api.md section 8.3), so an
   operation whose items it never received or whose items ended (`KEEP_S` after they came) ran nowhere;
5. fails it `params_invalid` when the kept items belong to another session or type, or do not open as the items of
   exactly this operation, session, executor and certification (`Executor._opened`, the same check as its pre-check);
6. fails it `upstream_error`, retryable, when the items name an upward transfer (`NO_CHANNEL`: the archive channel of
   sessions is not built);
7. fails it `upstream_error`, retryable, with `NOT_EXECUTED` otherwise: no type is executed centrally yet.

**Why no type runs yet** (the cut of this part, named in the pull request): the execution of a type through the
session device's own executors (`<area>/executors.py:EXECUTORS`, reused, never copied - E-67) needs two things this
executor does not have. The first is the task owner, whose records alone an operation may open (`credentials.acting`,
KONZEPT E-72, ADR-636): no field the hub lists to an executor names the owner, and the GitHub identity of an entry alone
would let the hub name anybody's record. The second is the `operation.params` event whose stored form the kept
parameters must equal (04-crypto.md section 4.15g), which binds the workgroup, task and session to the registering
device's signature. And the workspace types (`github.checkout`,
`github.merge_base`, `github.commit`, `github.bundle`) need the archive channel of sessions in both directions. No
session is handed over before that channel exists (ADR-538 section 4b point 1), so until those parts follow nothing
reaches step 7 with a type that could run, and the step ends every routed operation at once and visibly, instead of
leaving it `accepted` until the session's device reports it `expired`.

**What it reports.** An ended operation is one transaction of this installation's store: the row of
`runner.central_ended` (operation, session, code, time; runner migration `20261219180336_central_ended`), the outbox
`event` `operation.result` (content-free:
`{operation_id, status: "failed", error: {code, retryable, message}}`, in the workgroup scope of the session the hub
named, the session and task in its header, `ref` the operation) and the outbox `operation_transition` `failed` naming
that event - the order of the session device's pipeline (05-runner.md section 12 step 5). It writes no `executing`
step: nothing ran. The row makes the end exactly once, across a restart of the daemon: while the hub still lists the
operation (its outbox not pushed yet) the next round skips it. The kept items of the operation are dropped in the same
transaction: nothing needs them any more. A row goes `KEEP_S` after it was written once a whole list of
`central.operations` no longer names its operation (`Ended.prune`), as the copies go (`Kept.mark`).

The workgroup, task and session of the result event are the hub's entry: until the `operation.params` event is read
(above) a hub that names another workgroup gets a content-free failure written there, which it could write as the
operation's end anyway; the kept items bind only the operation and the session. The event names no `connection_of`
(no connection was used or could be: nothing ran) and no `dedupe_tag` (the session's device holds it; a failed
operation frees its dedupe slot at the hub, so no duplicate reads its result).

Nothing here decides: the hub routes, the root's certificate makes this installation an executor
(`operations.executor_for`, `role.acting`), and every key of another device comes from its own verified platform log
(rule E-76, ADR-820 section 3). Only IDs, kinds and codes are logged, never a value.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.central import handover, operations, role
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.orgs.db import session
from agent_runner.reconcile import wire
from agent_runner.sessions.records import time_text
from agent_runner.sync.outbox import event_draft
from agent_runner.sync.runtime import runtime

Enqueue = Callable[[Any, str, Mapping[str, object]], Awaitable[int]]
"""An outbox item in the caller's transaction (`sync.runtime.SyncRuntime.enqueue`)."""

RESULT_KIND = "operation.result"
TRANSITION = "operation_transition"
EVENT = "event"
OPEN_STATES = frozenset({"accepted", "executing"})
"""The states of an entry of `central.operations` (`agent_hub.central.device_state.OPEN`)."""

PARAMS_LOST = "The central executor keeps no parameters of this operation's pre-check; nothing ran, ask for it again."
PARAMS_INVALID = "The kept parameters do not belong to this operation; nothing ran."
BOOT_INVALID = "The boot key of the hand-over does not verify against the session's device; nothing ran."
NOT_EXECUTED = "This operation is not executed centrally yet; nothing ran, ask for it again."


@dataclass(frozen=True)
class Ending:
    """Why the executor ends an operation without running it: the error of its result event and transition."""

    code: str
    message: str
    retryable: bool

    def error(self) -> dict[str, object]:
        return {"code": self.code, "retryable": self.retryable, "message": self.message}


LOST = Ending("params_lost", PARAMS_LOST, True)
INVALID = Ending("params_invalid", PARAMS_INVALID, False)
BOOT = Ending("params_invalid", BOOT_INVALID, False)
CHANNEL = Ending("upstream_error", operations.NO_CHANNEL, True)
UNSUPPORTED = Ending("upstream_error", NOT_EXECUTED, True)


@dataclass(frozen=True)
class Assigned:
    """One entry of `central.operations` with its hand-over: the routed operation and the scope the hub named for it
    (the result event's header)."""

    routed: operations.Routed
    org: str
    wg: str
    task: str


def assigned(item: object) -> Assigned | None:
    """An entry with its hand-over, None for one without (`wire.ResponseInvalid` for a malformed one)."""
    found = operations.routed(item)
    if found is None:
        return None
    what = "central.operations"
    data = wire.obj(item, what)
    if data.get("state") not in OPEN_STATES:
        raise wire.ResponseInvalid(what)
    return Assigned(
        routed=found,
        org=wire.uuid_text(data.get("org_id"), what),
        wg=wire.uuid_text(data.get("wg_id"), what),
        task=wire.uuid_text(data.get("task_id"), what),
    )


def listed(desired: Mapping[str, Any] | None) -> list[Assigned]:
    """The well-formed entries of `central.operations` with a hand-over; a malformed one is skipped (the hub's next
    list counts), one without a hand-over is not this part's (module docstring)."""
    entries = role.section(desired).get("operations")
    found: list[Assigned] = []
    for item in entries if isinstance(entries, list) else []:
        try:
            entry = assigned(item)
        except wire.ResponseInvalid:
            continue
        if entry is not None:
            found.append(entry)
    return found


@dataclass
class Ended:
    """The operations this executor ended without running them (`runner.central_ended`, module docstring)."""

    pool: Any

    async def known(self, operation: str) -> bool:
        async with session(self.pool) as conn:
            cur = await conn.execute("SELECT 1 FROM runner.central_ended WHERE operation_id = %s", (operation,))
            return await cur.fetchone() is not None

    async def end(self, entry: Assigned, ending: Ending, now: float, enqueue: Enqueue) -> bool:
        """Write the end of the operation once: the row, the result event and the transition in one transaction, and
        drop its kept items. False when another round wrote it first (nothing is written again)."""
        routed = entry.routed
        at, event_id = time_text(now), uuid7()
        body = {"operation_id": routed.operation, "status": "failed", "error": ending.error()}
        draft = event_draft(
            id=event_id,
            org=entry.org,
            scope="wg",
            scope_id=entry.wg,
            wg=entry.wg,
            task=entry.task,
            session=routed.session,
            kind=RESULT_KIND,
            ref=routed.operation,
            ts=at,
            body=body,
        )
        transition = {
            "operation_id": routed.operation,
            "state": "failed",
            "error_code": ending.code,
            "retryable": ending.retryable,
            "result_event_id": event_id,
            "at": at,
        }
        async with session(self.pool) as conn, conn.transaction():
            cur = await conn.execute(
                "INSERT INTO runner.central_ended (operation_id, session_id, error_code, ended_at)"
                " VALUES (%s, %s, %s, to_timestamp(%s)) ON CONFLICT (operation_id) DO NOTHING",
                (routed.operation, routed.session, ending.code, now),
            )
            if cur.rowcount != 1:
                return False
            await enqueue(conn, EVENT, draft)
            await enqueue(conn, TRANSITION, transition)
            await conn.execute("DELETE FROM runner.central_kept_params WHERE operation_id = %s", (routed.operation,))
        return True

    async def prune(self, listed: frozenset[str] | None, now: float) -> int:
        """Drop the rows written `KEEP_S` ago or earlier whose operation a whole list no longer names; nothing without
        a whole list (`operations._operation_ids`)."""
        if listed is None:
            return 0
        async with session(self.pool) as conn:
            cur = await conn.execute(
                "DELETE FROM runner.central_ended WHERE ended_at <= to_timestamp(%s)"
                " AND NOT operation_id::text = ANY(%s::text[])",
                (now - operations.KEEP_S, sorted(listed)),
            )
        return cur.rowcount


@dataclass
class Execution:
    """The execution part of this executor: the protocol loop's executor, its record of ended operations and the
    outbox of this installation."""

    executor: operations.Executor
    ended: Ended
    enqueue: Enqueue
    notify: Callable[[], None]

    async def round(self, desired: Mapping[str, Any] | None) -> None:
        """Take every routed operation of the desired state (module docstring), then prune the rows nobody needs."""
        executor = self.executor
        wrote = False
        for entry in listed(desired):
            wrote = await self.take(entry) or wrote
        if wrote:
            self.notify()
        dropped = await self.ended.prune(operations.operation_ids(desired), executor.wall())
        if dropped:
            executor.log(f"ended_pruned count={dropped}")

    async def take(self, entry: Assigned) -> bool:
        """End one routed operation (module docstring, steps 1 to 7); True when its end was written now."""
        executor, routed = self.executor, entry.routed
        if await executor.kept.copy(routed.operation) is not None or await self.ended.known(routed.operation):
            return False
        ending = await self.judge(routed)
        if ending is None:
            return False
        if not await self.ended.end(entry, ending, executor.wall(), self.enqueue):
            return False
        executor.log(f"operation_ended operation={routed.operation} type={routed.type} code={ending.code}")
        return True

    async def judge(self, routed: operations.Routed) -> Ending | None:
        """Why the operation ends here, None while its device is unknown (steps 2 to 7)."""
        executor = self.executor
        device = executor.devices(routed.device)
        if device is None:
            executor.log(f"operation_waiting operation={routed.operation} reason=device_unknown")
            return None
        try:
            handover.verify_boot(
                device.sig,
                boot_key=routed.boot_key,
                operation_id=routed.operation,
                session_id=routed.session,
                boot_sig=routed.boot_sig,
            )
        except CryptoError:
            return BOOT
        return await self.items(routed)

    async def items(self, routed: operations.Routed) -> Ending:
        """Why the operation ends by the items it kept from its pre-check (steps 4 to 7)."""
        executor = self.executor
        kept = await executor.kept.params(routed.operation)
        if kept is None:
            return LOST
        if (kept.session, kept.type) != (routed.session, routed.type):
            return INVALID
        found = operations.Check(routed.operation, routed.session, routed.device, routed.type, "")
        try:
            params, gitstate = executor.opened(found, kept.items)
        except (CryptoError, handover.ItemRefused) as exc:
            executor.log(f"operation_refused operation={routed.operation} code={exc.code}")
            return INVALID
        if "transfer" in params or (gitstate is not None and "transfer" in gitstate):
            return CHANNEL
        return UNSUPPORTED


def execution_for(context: Any, executor: operations.Executor) -> Execution:
    """The execution part of this installation's executor (`operations.executor_for`), with its outbox."""
    sync = runtime(context)
    assert sync is not None  # an installation that acts as a central executor is enrolled (`executor_for`)
    return Execution(executor, Ended(context.pool), sync.enqueue, sync.pusher.notify)


async def run(context: Any, desired: Mapping[str, Any] | None) -> None:
    """One round of the executor's protocol (`operations.Executor.round`) and of the execution, while this installation
    acts as a central executor and the hub lists the protocol (`operations.takes`); nothing otherwise - no call, no
    write (the reconcile step `central_operations`)."""
    if desired is None or not operations.takes(desired):
        return
    found = operations.executor_for(context, desired)
    if found is None:
        return
    await found.round(desired)
    await execution_for(context, found).round(desired)
