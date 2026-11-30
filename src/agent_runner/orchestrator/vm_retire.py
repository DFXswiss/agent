"""Retire hook of the orchestrator area (`vm.extensions`, `<area>/vm_retire.py:RETIRE_HOOKS`; ADR-111 section 4).

- `flush`: before a running VM is stopped or deleted, the state of every claimed orchestrator of its sessions is read
  and kept under the owner's credential key (`moves.save`), so the session continues on another VM without a new
  approval.
- `pending`: never holds a stopped VM (the state is kept already or was never claimed).
- `checkpoints`: vouches for a paused orchestrator session whose state is kept for the pairing it holds (it has no
  context checkpoint by design, ADR-082 section 6.6); the golden switch then moves it, and the session continues on the
  new VM from the task's messages with the same orchestrator (`moves.restore`).
Without an enrolled device nothing happens and nobody is vouched for."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.orchestrator import moves, store
from agent_runner.orchestrator.env import orchestrator_for
from agent_runner.sessions import records
from agent_runner.vm.extensions import RetireHook
from agent_runner.vm.records import VmRow


async def flush(context: Any, row: VmRow) -> None:
    env = orchestrator_for(context)
    if env is None:
        return
    async with env.sessions.transaction() as conn:
        cur = await conn.execute(
            "SELECT o.session_id::text, o.pairing_id::text, o.state FROM runner.orchestrator o"
            " JOIN runner.session s ON s.id = o.session_id WHERE o.state = 'handed_over' AND s.vm_id = %s"
            " ORDER BY o.session_id",
            (row.id,),
        )
        pairings = [store.Pairing(session_id=r[0], pairing_id=r[1], state=r[2]) for r in await cur.fetchall()]
    for pairing in pairings:
        async with env.sessions.transaction() as conn:
            session = await records.get(conn, pairing.session_id)
        assert session is not None  # joined above
        outcome = await moves.save(env, session, pairing)
        env.line(f"orchestrator_state {outcome} session_id={pairing.session_id}")


async def pending(context: Any, row: VmRow) -> bool:
    return False


async def checkpoints(context: Any, row: VmRow, session_ids: list[str]) -> Mapping[str, str | None]:
    env = orchestrator_for(context)
    if env is None:
        return {}
    async with env.sessions.transaction() as conn:
        kept = await moves.vouches(conn, session_ids)
    return {session_id: None for session_id in sorted(kept)}


RETIRE_HOOKS = [RetireHook("orchestrator.state", flush, pending, checkpoints)]
