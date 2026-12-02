"""No session "working" without a running agent (HOT-51, ADR-371 section 2; owner's addendum of 2026-12-01).

On 2026-12-01 at 21:40 CET a session VM ran out of memory: six agents ended at once, their `agent-session-*` units
were gone, the guest's control process answered `Request timed out` - and the hub listed all six as working for as
long as nobody looked, without `agent_exited`, `failed` or an alarm (the kernel's `oom_kill` counter stayed 0, so it is
no measure). The guest's own watcher could not report the end: the guest itself no longer answered.

`run_once(context, probe)` - the daemon task `agent_liveness` every `TICK_S` - asks every running VM that holds a
session whose agent must run (`WATCHED`: `working`, `idle`, `prompt_delivering`) which agent units are active, past
the guest's control process (`VmManager.active_agents`: `limactl shell ... systemctl list-units`). A session whose unit
is missing at `MISSES` reads in a row (a unit restarted by a reload or ended by a suspend of an idle session is back or
the session has moved on by then; `TICK_S` * `MISSES` is the time to notice, about half a minute) is ended `failed` with
`agent_exited` - under the deliverer's lock of the session (no prompt is handed over meanwhile; a suspend or resume
holds it too) and after reading its state again under the row lock -, its guest session is stopped in the background
(the VM may not answer), and the line `agent_gone` is logged. The hub then starts it again by itself with the
unanswered instruction (`agent_hub.sessions.recovery`): the runner places the new start in a VM that has room for it
(`session_room`), so a full VM gets no new session. A VM that does not answer the read is not judged (nothing is
concluded, its count is kept); a VM that stays unreachable is the VM area's (`guest_unreachable`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import Any

from agent_runner.prompts.deliver import existing
from agent_runner.prompts.resume import vm_running
from agent_runner.sessions import records
from agent_runner.sessions.events import fail
from agent_runner.sessions.service import ATTRIBUTE as SERVICE_ATTRIBUTE
from agent_runner.sessions.service import SessionService
from agent_runner.startguard.reconcile import _stop_later as stop_later
from agent_runner.vm.records import VmRow

TICK_S = 10.0
MISSES = 3
"""Reads in a row without the session's agent unit before the session counts as ended."""
WATCHED = frozenset({"working", "idle", "prompt_delivering"})
"""States in which the session's agent unit must run (before them the start is the start guard's, step 56; a
suspended session has no unit on purpose)."""
REASON = "agent_exited"
MISSED = "_agent_liveness_misses"
Probe = Callable[[VmRow], Awaitable[set[str] | None]]


def _misses(context: Any) -> dict[str, int]:
    found = getattr(context, MISSED, None)
    if isinstance(found, dict):
        return found
    created: dict[str, int] = {}
    setattr(context, MISSED, created)
    return created


def default_probe(service: SessionService) -> Probe | None:
    """The VM manager's read of the active agent units (`VmManager.active_agents`); None without one."""
    found = getattr(service.env.vms, "active_agents", None)
    return found if callable(found) else None


async def run_once(context: Any, probe: Probe | None = None) -> list[str]:
    """One round (module docstring); the IDs of the sessions it ended."""
    service = getattr(context, SERVICE_ATTRIBUTE, None)
    if not isinstance(service, SessionService):
        return []
    read = probe or default_probe(service)
    if read is None:
        return []
    env = service.env
    misses = _misses(context)
    async with env.transaction() as conn:
        listed = await records.listed(conn)
    watched = [s for s in listed if s.state in WATCHED and s.vm_id is not None and s.id not in service.tasks]
    for gone in [sid for sid in misses if sid not in {s.id for s in watched}]:
        del misses[gone]
    rows: dict[str, VmRow | None] = {}
    active: dict[str, set[str] | None] = {}
    ended: list[str] = []
    for session in watched:
        vm_id = str(session.vm_id)
        if vm_id not in rows:
            rows[vm_id] = await vm_running(env, session)
            row = rows[vm_id]
            active[vm_id] = None if row is None else await read(row)
        units = active[vm_id]
        if units is None:
            continue  # the VM is not running or does not answer: nothing is concluded
        if session.id in units:
            misses.pop(session.id, None)
            continue
        misses[session.id] = misses.get(session.id, 0) + 1
        if misses[session.id] >= MISSES and await _end(context, service, session.id):
            del misses[session.id]
            env.line(f"agent_gone session_id={session.id} vm_id={vm_id} misses={MISSES}")
            ended.append(session.id)
    return ended


async def _end(context: Any, service: SessionService, session_id: str) -> bool:
    """End the session `failed`/`agent_exited` when it is still in a watched state (module docstring)."""
    env = service.env
    deliverer = existing(context)  # the prompt area's deliverer when it runs (never built here)
    lock: AbstractAsyncContextManager[Any] = deliverer.lock(session_id) if deliverer is not None else nullcontext()
    async with lock, env.transaction() as conn:
        cur = await conn.execute("SELECT state FROM runner.session WHERE id = %s FOR UPDATE", (session_id,))
        row = await cur.fetchone()
        moved = None
        if row is not None and row[0] in WATCHED:
            moved = await fail(conn, env.outbox, session_id, REASON, at=env.at())
    if moved is None:
        return False
    stop_later(context, env, session_id)  # the VM may not answer: nobody waits for the stop
    return True


async def run(context: Any) -> None:
    """The daemon task `agent_liveness`: `run_once` every `TICK_S`; a failing round is logged, the loop goes on."""
    while not context.stopping.is_set():
        try:
            await run_once(context)
        except Exception as exc:
            context.log.write(f"runner.session agent_liveness_failed error={type(exc).__name__}\n")
            context.log.flush()
        await context.host.sleep(TICK_S)
