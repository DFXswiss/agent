"""Retire hook of the orchestrator area (`vm.extensions`, `<area>/vm_retire.py:RETIRE_HOOKS`; ADR-320 section 4).

- `flush`: before a running VM is stopped or deleted, the state of every claimed orchestrator of its sessions is read
  and kept under the owner's credential key (`moves.save`), so the session continues on another VM without a new
  approval.
- `pending`: never holds a stopped VM (the state is kept already or was never claimed).
- `pause`: before the golden switch pauses the idle sessions of an outdated VM (HOT-38), the state of every claimed
  orchestrator among them is read and kept now (`moves.save`), while its session still runs - after the pause `flush`
  finds it suspended and reads nothing. It pauses nobody itself (`prompts.pause` does, for a kept one).
- `checkpoints`: vouches for a paused orchestrator session whose state is kept for the pairing it holds (it has no
  context checkpoint by design, ADR-082 section 6.6); the golden switch then moves it, and the session continues on the
  new VM from the task's messages with the same orchestrator once the hub orders the restore (`moves.restore_ordered`).
  Every other session with a handed-over orchestrator is held (`checkpoint_missing`), and that hold binds
  (`binds`): no other hook's vouch moves it, and no switch by hand or of an outgrown guest covers it (they cover only
  `checkpoint_impossible`) - a move would lose its claim.
Without an enrolled device nothing happens and nobody is vouched for."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.orchestrator import moves, store
from agent_runner.orchestrator.env import orchestrator_for
from agent_runner.sessions import records
from agent_runner.vm.extensions import MISSING, RetireHook
from agent_runner.vm.records import VmRow


async def _save_all(context: Any, pairings: list[store.Pairing]) -> None:
    env = orchestrator_for(context)
    assert env is not None  # the callers read the pairings with it
    for pairing in pairings:
        async with env.sessions.transaction() as conn:
            session = await records.get(conn, pairing.session_id)
        assert session is not None  # joined by the callers
        outcome = await moves.save(env, session, pairing)
        env.line(f"orchestrator_state {outcome} session_id={pairing.session_id}")


async def flush(context: Any, row: VmRow) -> None:
    env = orchestrator_for(context)
    if env is None:
        return
    async with env.sessions.transaction() as conn:
        cur = await conn.execute(
            "SELECT o.session_id::text, o.pairing_id::text, o.state, o.claim, o.claim_outcome"
            " FROM runner.orchestrator o JOIN runner.session s ON s.id = o.session_id"
            " WHERE o.state = 'handed_over' AND s.vm_id = %s ORDER BY o.session_id",
            (row.id,),
        )
        pairings = [store.pairing(r) for r in await cur.fetchall()]
    await _save_all(context, pairings)


async def pending(context: Any, row: VmRow) -> bool:
    return False


async def pause(context: Any, row: VmRow, session_ids: list[str]) -> Mapping[str, bool]:
    env = orchestrator_for(context)
    if env is None:
        return {}
    async with env.sessions.transaction() as conn:
        pairings = await store.handed_over_rows(conn, session_ids)
    await _save_all(context, pairings)
    return {}


async def checkpoints(context: Any, row: VmRow, session_ids: list[str]) -> Mapping[str, str | None]:
    env = orchestrator_for(context)
    if env is None:
        return {}
    async with env.sessions.transaction() as conn:
        kept = await moves.vouches(conn, session_ids)
        handed = {pairing.session_id for pairing in await store.handed_over_rows(conn, session_ids)}
    return {session_id: (None if session_id in kept else MISSING) for session_id in sorted(handed | kept)}


RETIRE_HOOKS = [RetireHook("orchestrator.state", flush, pending, checkpoints, pause=pause, binds=True)]
