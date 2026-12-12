"""The runs and wakes the hub ordered for this device (ADR-940 sections 3 and 4, P2; section `monitor` of
`GET /v1/device/state`).

The hub decides when a run is due and which hits wake the session (rule E-76, ADR-820); this device executes and
reports. `section(desired)` reads the section (an older hub sends none: nothing to do). Every run and every wake is
worked in a task of its own (`Work`), once per process at a time; what the hub still lists after a restart is worked
again (a report the hub stored changes nothing, a wake's prompt has a stable ID).

**A run** (`execute`):

1. The check of the ordered version and the state of the task's newest successful run (`last_ok_run_id`) are read from
   the hub and opened under the workgroup key (`agent_runner.monitor.parts`).
2. The session's VM is resumed when it is suspended - never the model's turn (`prompts.wake.wake_vm`, under the
   session's lock only for the resume).
3. The guest runs the check (`POST /v1/sessions/{id}/monitor/run`): as the account `agent-monitor`, with its door to
   the session's `dfx.debug` and `loki.query`, within the order's time limit; its answer is the run's report.
4. The report goes to the hub (`PUT /v1/device/tasks/{task}/monitor/runs/{run}`): the hits as digests, fingerprints
   and severities only; the hits as the check wrote them and the note sealed as the result, the new state sealed as
   the state (`agent_runner.monitor.seal`, ref the run).

What fails on this device is reported as an error of the run with its code: `check_missing` (the hub has no such
version), `sealed_invalid` / `key_missing` (a part does not open here), `session_missing` (no record of the session),
`vm_unavailable` (its VM cannot take the run), `guest_failed` (the guest refused or did not answer),
`answer_invalid` (the guest's answer is no report).

A run is executed once per order in this process: its report is kept (`Work.reports`) until the hub took it, and a
listing of the run again only sends the kept report. A hub that cannot be reached, or that refuses it for now (`401`,
`408`, `425`, `429`, `5xx`), keeps the report for the next listing; the hub ends a run it never gets a report of as
`lost` after its time limit. A hub that refuses the report for good (any other `4xx`, for example `413` or `400`)
gets once the error `report_refused` of the run instead, and the run is done here whatever the hub answers to that.

**A wake** (`agent_runner.monitor.wakes.deliver`).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.guestlink.errors import GuestError
from agent_runner.monitor import parts, seal
from agent_runner.orgs.db import session as store_session
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.wake import wake_vm
from agent_runner.reconcile import wire
from agent_runner.sessions import records
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import SyncRuntime, runtime

SECTION = "monitor"
ATTRIBUTE = "monitor_work"
OUTCOMES = frozenset({"ok", "error", "timeout"})
REFUSED = "report_refused"
FOR_NOW = frozenset({401, 408, 425, 429})
"""Refusals of a report that a later try may pass (with every `5xx`): the device's signature, a time-out, too early,
too many requests."""


@dataclass(frozen=True)
class Order:
    """One run of the section."""

    task_id: str
    run_id: str
    session_id: str
    check_version: int
    timeout_s: int
    last_ok_run_id: str | None
    last_ok_at: str | None


@dataclass(frozen=True)
class Wake:
    """One wake of the section."""

    task_id: str
    wake_id: str
    run_id: str | None
    kind: str
    new: int
    changed: int
    cleared: int


def _optional_uuid(value: object) -> str | None:
    return None if value is None else wire.uuid_text(value, SECTION)


def _run(value: object) -> Order:
    data = wire.obj(value, SECTION)
    last_ok_at = data.get("last_ok_at")
    if last_ok_at is not None and not isinstance(last_ok_at, str):
        raise wire.ResponseInvalid(SECTION)
    return Order(
        task_id=wire.uuid_text(data.get("task_id"), SECTION),
        run_id=wire.uuid_text(data.get("run_id"), SECTION),
        session_id=wire.uuid_text(data.get("session_id"), SECTION),
        check_version=wire.seq(data.get("check_version"), SECTION, 1),
        timeout_s=wire.seq(data.get("timeout_s"), SECTION, 1),
        last_ok_run_id=_optional_uuid(data.get("last_ok_run_id")),
        last_ok_at=last_ok_at,
    )


def _wake(value: object) -> Wake:
    data = wire.obj(value, SECTION)
    kind = data.get("kind")
    if kind not in ("hits", "degraded"):
        raise wire.ResponseInvalid(SECTION)
    return Wake(
        task_id=wire.uuid_text(data.get("task_id"), SECTION),
        wake_id=wire.uuid_text(data.get("wake_id"), SECTION),
        run_id=_optional_uuid(data.get("run_id")),
        kind=str(kind),
        new=wire.seq(data.get("new"), SECTION, 0),
        changed=wire.seq(data.get("changed"), SECTION, 0),
        cleared=wire.seq(data.get("cleared"), SECTION, 0),
    )


def section(desired: Mapping[str, Any]) -> tuple[list[Order], list[Wake]]:
    """The runs and wakes of the section (`wire.ResponseInvalid` for a malformed one; none without it)."""
    if SECTION not in desired:
        return [], []
    data = wire.obj(desired[SECTION], SECTION)
    runs = [_run(item) for item in wire.array(data.get("runs"), SECTION)]
    wakes = [_wake(item) for item in wire.array(data.get("wakes"), SECTION)]
    return runs, wakes


@dataclass
class Work:
    """The runs and wakes being worked in this process, by their ID (module docstring)."""

    running: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    reports: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    """The report of each run executed here by its ID until the hub took it; None once the run is done here."""

    def forget(self, listed: set[str]) -> None:
        """Drop the reports of runs the hub no longer lists (a listing never comes back for a run it ended)."""
        for run_id in [run_id for run_id in self.reports if run_id not in listed]:
            del self.reports[run_id]

    def start(self, key: str, work: Callable[[], Awaitable[object]]) -> bool:
        """Work `key` in a task of its own unless it is being worked; whether it was started."""
        if key in self.running:
            return False

        async def body() -> None:
            try:
                await work()
            finally:
                self.running.pop(key, None)

        self.running[key] = asyncio.create_task(body(), name=f"monitor-{key}")
        return True

    async def settle(self) -> None:
        """Wait for every task (tests, the daemon's stop)."""
        while self.running:
            await asyncio.gather(*self.running.values(), return_exceptions=True)


def work_of(context: Any) -> Work:
    found = getattr(context, ATTRIBUTE, None)
    if found is None:
        found = Work()
        setattr(context, ATTRIBUTE, found)
    return found


class Failed(Exception):
    """A run this device could not execute; `code` is its error code (module docstring)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _error(code: str, started: float, ended: float) -> dict[str, Any]:
    return {
        "outcome": "error",
        "error_code": code,
        "started_at": time_text(started),
        "ended_at": time_text(ended),
        "hits": [],
        "operations": 0,
    }


async def _session(context: Any, order: Order) -> records.LocalSession:
    async with store_session(context.pool) as conn:
        found = await records.get(conn, order.session_id)
    if found is None or found.task_id != order.task_id:
        raise Failed("session_missing")
    return found


async def _state(context: Any, sync: SyncRuntime, scope: parts.Scope, order: Order) -> Any:
    if order.last_ok_run_id is None:
        return None
    kept = (await parts.read_run(context, sync, scope, order.last_ok_run_id)).kept
    return kept.get("state") if isinstance(kept, dict) else None


async def _guest_run(context: Any, session_id: str, request: dict[str, Any], timeout_s: int) -> dict[str, Any]:
    deliverer = deliverer_for(context)
    if deliverer is None:
        raise Failed("vm_unavailable")
    async with deliverer.lock(session_id):
        row = await wake_vm(deliverer, session_id)
    if row is None:
        raise Failed("vm_unavailable")
    try:
        async with await deliverer.env.client(row) as guest:
            return await guest.monitor_run(session_id, request, timeout_s)
    except GuestError:
        raise Failed("guest_failed") from None


def _hits(answer: Mapping[str, Any]) -> list[dict[str, Any]]:
    hits = answer.get("hits")
    if not isinstance(hits, list) or not all(isinstance(hit, dict) for hit in hits):
        raise Failed("answer_invalid")
    return hits


async def report_of(
    context: Any, sync: SyncRuntime, scope: parts.Scope, order: Order, answer: Mapping[str, Any]
) -> dict[str, Any]:
    """The hub's report of the guest's answer (module docstring, step 4)."""
    outcome = answer.get("outcome")
    if outcome not in OUTCOMES:
        raise Failed("answer_invalid")
    hits = _hits(answer) if outcome == "ok" else []
    body: dict[str, Any] = {
        "outcome": outcome,
        "error_code": answer.get("error_code"),
        "started_at": answer.get("started_at"),
        "ended_at": answer.get("ended_at"),
        "hits": [
            {"digest": h.get("digest"), "fingerprint": h.get("fingerprint"), "severity": h.get("severity")}
            for h in hits
        ],
        "operations": answer.get("operations"),
    }
    if outcome != "ok":
        return body
    content = [{key: value for key, value in hit.items() if key in ("key", "severity", "text", "data")} for hit in hits]
    async with store_session(context.pool) as conn:
        epoch, key = await seal.sealing_key(conn, sync.storage_key, scope.wg_id)
    where = {"wg_id": scope.wg_id, "task_id": scope.task_id, "ref": order.run_id}
    result = seal.seal(key, epoch, {"hits": content, "note": answer.get("note")}, kind="result", **where)
    state = seal.seal(key, epoch, {"state": answer.get("state")}, kind="state", **where)
    body.update(result_sealed=b64u_encode(result), state_sealed=b64u_encode(state))
    return body


async def _run_once(context: Any, sync: SyncRuntime, order: Order, clock: Callable[[], float]) -> dict[str, Any] | None:
    """The report of the run (module docstring, steps 1 to 4); None when the hub could not give what the run needs
    (nothing ran: the next listing tries again)."""
    started = clock()
    try:
        session = await _session(context, order)
        scope = parts.Scope(wg_id=session.wg_id, task_id=order.task_id)
        check = await parts.read_check(context, sync, scope, order.check_version)
        if check is None:
            raise Failed("check_missing")
        request = {
            "run_id": order.run_id,
            "task_id": order.task_id,
            "interpreter": check.interpreter,
            "script": b64u_encode(check.script),
            "salt": b64u_encode(check.salt),
            "last_ok_at": order.last_ok_at,
            "state": await _state(context, sync, scope, order),
            "timeout_s": order.timeout_s,
        }
        answer = await _guest_run(context, session.id, request, order.timeout_s)
        return await report_of(context, sync, scope, order, answer)
    except seal.SealError as failed:
        return _error(failed.code, started, clock())
    except Failed as failed:
        return _error(failed.code, started, clock())
    except (HubRefusal, HubTransportError):
        return None


def _for_now(refusal: HubRefusal) -> bool:
    return refusal.status in FOR_NOW or refusal.status >= 500


async def _deliver(
    sync: SyncRuntime,
    order: Order,
    reports: dict[str, dict[str, Any] | None],
    body: dict[str, Any],
    clock: Callable[[], float],
) -> bool:
    """Send the kept report `body` of the run (module docstring); whether the run is done here."""
    try:
        await parts.put(sync, f"/v1/device/tasks/{order.task_id}/monitor/runs/{order.run_id}", body)
    except HubTransportError:
        return False
    except HubRefusal as refusal:
        if _for_now(refusal):
            return False
        if body.get("error_code") != REFUSED:
            refused = _error(REFUSED, clock(), clock())
            reports[order.run_id] = refused
            return await _deliver(sync, order, reports, refused, clock)
    reports[order.run_id] = None
    return True


async def execute(context: Any, order: Order, *, clock: Callable[[], float] = time.time) -> bool:
    """One run (module docstring): executed once per order, its report sent until the hub took it or refused it for
    good; whether the run is done here."""
    sync = runtime(context)
    if sync is None:
        return False
    reports = work_of(context).reports
    if order.run_id not in reports:
        found = await _run_once(context, sync, order, clock)
        if found is None:
            return False
        reports[order.run_id] = found
    body = reports[order.run_id]
    return body is None or await _deliver(sync, order, reports, body, clock)
