"""Reconcile step 56: a session that stays `agent_starting` without progress ends (05-runner.md section 6.1 step 6;
AUD-01 A-05, decisions/KOR-02.md, HOT-42).

The start marks a session `agent_starting` once the guest holds its credential; only the guest journal moves it on
(`prompt_delivering` when the TUI is up, `working` when the initial prompt was accepted, `failed`). A guest that never
reports (its control process lost the session, a TUI that never comes up) would leave the session `agent_starting`
for ever, so the device watches it, counted from the first reconcile run that saw it in that state (in memory: a
daemon restart starts the count again):

- Every `AGENT_START_TIMEOUT_S` the device looks whether the agent **makes progress**: the CPU time of the session's
  sandbox (`cpu_usage_usec` of the guest's `GET /v1/metrics`) grew since the last look. An agent that starts slowly on
  a busy VM (HOT-42: `tools_ready` after 130-1229 s with 6 working sessions on 4 vCPUs) keeps its start
  (`agent_start_slow session_id= waited_s= cpu_ms=`), up to `AGENT_START_MAX_S` in all.
- Without progress (or a guest that does not answer), or after `AGENT_START_MAX_S`, the start timed out
  (`agent_start_timeout`, counted for the alert `agent-runner-agent-start-timeout`). The runner tries it again itself:
  a **main session** is set up again on another VM of the workgroup or a new one, once (`Starter.restart`, in the
  background; `next=restart`, then `start_restarted ... from_vm= vm_id=`), and watched there from the start. When
  that is not possible, or the second start times out as well, it ends `failed` with `capacity_exhausted`: the hub
  creates the next attempt of the task at once (`agent_hub.sessions.retry`; the task never shows `failed` while an
  attempt is possible). A start set up again that fails for a reason a new attempt cannot help (`FINAL_REASONS` of
  `sessions.start`: `skills_unavailable`; and every failure decided at the step `model`, `sessions.failure.model_step`:
  a required model the new VM's golden does not know, `agent_start_failed` with the detail `model_guest_change`, or a
  decision of the hub the model needs that it did not name, with the detail `decision_missing`) ends with that reason
  and its details instead. A new subagent is set up again the same way
  (it has its own empty workspace and may run on another VM than its parent, ADR-364 addendum 1); when that fails too
  it ends `agent_start_failed`, which its parent learns. The ended start's guest session is stopped in the background.

What a start waited for on a workgroup VM on 1 December (`load_pct=40`): every session of a VM shares the one guest
API process, which had a fixed 64 handlers, and a read tool holds its handler while it waits for the runner's answer
(up to 10-33 s); with the runner answering slowly, the reads of the VM's sessions held every handler, and the starting
agent's `initialize`/`tools/list` on `/mcp` was answered `503` until a handler was free - `tools_ready` came minutes
late. The guest now takes its handlers from the VM (`agent_guest.capacity`).

The state is checked again under the row lock, so a session the journal moved on meanwhile is not failed. Sessions
whose start or stop task still runs are left to that task.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.prompts.resume import child_model, desired_of
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.sessions import records
from agent_runner.sessions.events import fail, reports_restore
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.service import ATTRIBUTE as SERVICE_ATTRIBUTE
from agent_runner.sessions.service import SessionService
from agent_runner.sessions.start import StartFailed
from agent_runner.sessions.stop import stop_guest
from agent_runner.startguard import counts
from agent_runner.vm import records as vm_records
from agent_runner.vm import room

AGENT_START_TIMEOUT_S = 120.0
"""How long an agent may start without progress (the CPU time of its sandbox did not grow)."""
AGENT_START_MAX_S = 1800.0
"""The longest start, progress or not."""
REASON = "agent_start_failed"
CONTROLLER = "subagent_controller"
"""The context attribute of the subagent area (`subagents.controller.ATTRIBUTE`), read without importing it."""
RETRY_REASON = "capacity_exhausted"
"""The end of a main session's start: the hub places the next attempt of the task (`agent_hub.sessions.retry`)."""
SEEN = "_agent_starting_seen"


@dataclass
class Watch:
    """One start: when it was first seen, when its progress was last looked at, and the CPU time seen then."""

    first: float
    looked: float
    cpu_usec: int | None = None


def _seen(context: Any) -> dict[str, Watch]:
    found = getattr(context, SEEN, None)
    if isinstance(found, dict):
        return found
    created: dict[str, Watch] = {}
    setattr(context, SEEN, created)
    return created


async def cpu_usec(env: Any, session: LocalSession) -> int | None:
    """The CPU time of the session's sandbox as its guest reports it now; None when it cannot be read."""
    row = None if session.vm_id is None else await vm_records.get(env.db, session.vm_id)
    if row is None:
        return None
    metrics = await room.measure(env.client, row)
    if metrics is None:
        return None
    for found in metrics.sessions:
        if found.session_id == session.id:
            return found.values.get("cpu_usage_usec")  # a counter every reported session has (`metrics.parsers`)
    return None


async def agent_start_timeout(run: Run) -> None:
    service = getattr(run.context, SERVICE_ATTRIBUTE, None)
    if not isinstance(service, SessionService):
        return
    env = service.env
    seen = _seen(run.context)
    now = env.clock()
    async with env.transaction() as conn:
        listed = await records.listed(conn)
    starting = {session.id: session for session in listed if session.state == "agent_starting"}
    for sid in list(service.tasks):
        starting.pop(sid, None)
    for gone in [sid for sid in seen if sid not in starting]:
        del seen[gone]
    for sid in sorted(starting):
        watch = seen.setdefault(sid, Watch(now, now))
        if now - watch.looked < AGENT_START_TIMEOUT_S:
            continue
        waited = int(now - watch.first)
        if now - watch.first < AGENT_START_MAX_S:
            used = await cpu_usec(env, starting[sid])
            if used is not None and (watch.cpu_usec is None or used > watch.cpu_usec):
                env.line(f"agent_start_slow session_id={sid} waited_s={waited} cpu_ms={used // 1000}")
                watch.looked, watch.cpu_usec = now, used
                continue
        del seen[sid]
        counts.count(run.context)
        session = starting[sid]
        restarted = _restarted(run.context)
        if sid not in restarted:
            # the runner sets the start up again itself, on another VM, in the background (it may clone a VM)
            restarted.add(sid)
            env.line(f"agent_start_timeout session_id={sid} waited_s={waited} next=restart")
            service.schedule(sid, _start_again(run.context, service, session))
            continue
        await _end(run.context, env, sid, _reason(session), waited)


def _reason(session: LocalSession) -> str:
    """The end of a start that could not be set up again: a main session `capacity_exhausted` (the hub places the next
    attempt), a subagent `agent_start_failed` (its parent learns it and may ask again)."""
    return REASON if session.depth > 0 else RETRY_REASON


async def _start_again(context: Any, service: SessionService, session: LocalSession) -> None:
    """`Starter.restart` on another VM; when that is not possible the session ends (`_reason`): a main session with
    `capacity_exhausted`, so the hub creates the next attempt of the task (it never shows `failed` while an attempt is
    possible)."""
    env = service.env
    async with env.transaction() as conn:
        current = await records.get(conn, session.id)
    if current is None or current.state != "agent_starting":
        return  # the journal moved it on since the step read it: nothing to set up again
    if current.depth > 0 and not _requested(context, current.id):
        # a child whose request the subagent area no longer keeps (a daemon restart): its start cannot be completed
        # again, so no VM is booked or cloned for it (review of ADR-364 addendum 1)
        env.line(f"start_restart_failed session_id={current.id} code=subagent_not_requested")
        await _end(context, env, session.id, REASON, None)
        return
    try:
        # a child that asked for a model of its own keeps the model its start took, the hub's decision (ADR-641
        # section 2, ADR-1882 amendment of 2026-12-23)
        restarted = await service.starter.restart(current, await child_model(env, desired_of(env, current)))
    except StartFailed as final:  # a reason a new attempt cannot help (`FINAL_REASONS`, `failure.model_step`)
        await _end(context, env, session.id, final.reason, None, details=final.details)
        return
    if not restarted:
        await _end(context, env, session.id, _reason(current), None)


def _requested(context: Any, child_id: str) -> bool:
    """Whether the subagent area still keeps the request of the child (`subagents.controller.forget_started`)."""
    controller = getattr(context, CONTROLLER, None)
    return child_id in getattr(controller, "specs", {})


async def _end(
    context: Any, env: Any, sid: str, reason: str, waited: int | None, *, details: Mapping[str, object] | None = None
) -> None:
    """End the start `failed` with `reason` and the `details` of its `session.status` event (the failure of a start
    set up again, `sessions.failure`) unless the journal moved the session on (checked under the row lock), and stop
    its guest session in the background."""
    async with env.transaction() as conn:
        cur = await conn.execute("SELECT state FROM runner.session WHERE id = %s FOR UPDATE", (sid,))
        row = await cur.fetchone()
        moved = None
        if row is not None and row[0] == "agent_starting":
            moved = await fail(
                conn, env.outbox, sid, reason, at=env.at(), details=details, report_restore=reports_restore(env)
            )
    if moved is not None:
        after = "" if waited is None else f" waited_s={waited}"
        env.line(f"agent_start_timeout session_id={sid}{after} reason={reason}")
        _stop_later(context, env, sid)


RESTARTED = "_agent_start_restarted"


def _restarted(context: Any) -> set[str]:
    """The sessions whose start the runner set up again already (once per session and daemon run)."""
    found = getattr(context, RESTARTED, None)
    if isinstance(found, set):
        return found
    created: set[str] = set()
    setattr(context, RESTARTED, created)
    return created


STOPS = "_agent_start_timeout_stops"


def _stop_later(context: Any, env: Any, session_id: str) -> None:
    """Stop the guest session in the background: the reconcile run never waits for a VM (`sessions.service`)."""
    tasks = getattr(context, STOPS, None)
    if not isinstance(tasks, set):
        tasks = set()
        setattr(context, STOPS, tasks)
    task = asyncio.ensure_future(stop_guest(env, session_id))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


STEPS = [ReconcileStep(56, "agent_start_timeout", agent_start_timeout)]
