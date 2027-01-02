"""Observer of the guest's `session.state` records (`sessions.extensions` `OBSERVERS`; ADR-072 sections 4 and 7,
review KOR-33 nos. 15 and 16).

In the journal page's transaction, for main sessions:

- `idle`, `suspended`, `stopped`, `failed`: a checkpoint becomes due (`store.mark_due`) and the export loop is woken
  (the guest keeps the directories after an end, so the export still works); the turn is marked ended
  (`store.turn_ended`);
- `prompt_accepted` (the guest's report of an accepted prompt, `agent_guest.prompts`, for both agent programs; the
  runner records it as `working`): when it opens a turn - the turn before ended - it starts the periodic interval
  anew (`store.working_since`): after a checkpoint that was taken, the time the session sat idle is no working time;
  else a session idle for longer than the interval got a periodic checkpoint seconds into its next turn and a second
  one at its end (two checkpoints per turn end). A prompt accepted inside an open turn (text typed into the pane while
  the session works) moves nothing, or each one would push the periodic checkpoint of a long turn back. A guest
  `working` record is no turn's start either: the guest repeats its current state when the Claude session ID changes
  in the middle of a turn (`agent_guest.transcript`);
- the restore part (`restore.observe`): `agent_starting` of a session that starts from a checkpoint sends its audit
  row `session.context_restored` (only now: the guest accepted the restore and the agent starts); `working`, `idle`
  or `suspended` closes its start window; `failed` with `agent_start_failed`/`sandbox_failed` inside that window
  marks its checkpoint as not to be tried again on this device. A restored session that fails later is not
  restored again automatically either way: sessions are final, the next prompt starts a new one (decisions/KOR-33).

For a subagent (ADR-5806 step 4, `final_archive`): `stopped` or `failed` makes its final archive due, whoever ordered
the end, and wakes the export loop. Nothing else of the above holds for it: no checkpoint at the end of a turn, no
periodic one, no restore.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.contexts import final_archive, restore, store
from agent_runner.contexts.env import existing
from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.records import LocalSession

CHECKPOINT_STATES = frozenset({"idle", "suspended", "stopped", "failed"})
TURN_START = "prompt_accepted"
"""The guest's report of a turn's start (`agent_guest.prompts.PromptRegistry.decide`)."""


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    env = journal.env
    at = datetime.fromtimestamp(env.wall(), UTC)
    if session.depth != 0:
        if body.get("state") in final_archive.ENDS:
            await _due(env, conn, session, at)
        return
    await restore.observe(conn, env.outbox, session, body)
    if body.get("state") == TURN_START:
        await store.working_since(conn, session.id, at)
        return
    if body.get("state") not in CHECKPOINT_STATES:
        return
    await _due(env, conn, session, at)
    await store.turn_ended(conn, session.id, rests=body.get("state") != "idle")


async def _due(env: Any, conn: AsyncConnection[Any], session: LocalSession, at: datetime) -> None:
    """The session's export becomes due, and the export loop is woken."""
    await store.mark_due(
        conn,
        session_id=session.id,
        task_id=session.task_id,
        org_id=session.org_id,
        wg_id=session.wg_id,
        at=at,
    )
    found = existing(env.context)
    if found is not None:
        found.wake.set()


OBSERVERS = [StateObserver("contexts.checkpoint", observe)]
