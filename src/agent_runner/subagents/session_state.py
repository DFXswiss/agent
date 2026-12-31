"""Observer of the guest's `session.state` records (`sessions.extensions` `OBSERVERS`, ADR-032; 05-runner.md section
13, ADR-088 section 1): every record of a child session (`depth` > 0) tells the controller its state, so the end of a
turn (`idle`) and the child's end are handled at once instead of at the next tick. In the journal page's transaction
it also moves the child's instructions (`instructions.py`): `prompt_accepted {prompt_id}` -> that instruction's turn
began (for a child whose parent runs on another device also the mark that names the instruction in the child's own
event order, `remote.mark_accepted`), `prompt_refused {prompt_id, reason: "delivery_failed"}` of a child that
started -> that instruction ended without a turn (`_refused`; a later acceptance opens it again), `idle` -> the turn
of every accepted instruction ended (for such a child also the mark that names each instruction whose turn this
ended, `remote.mark_ended`). Every `prompt_accepted`
of a child also counts its transcript turn (`runner.session.prompt_turn`: one above the higher of the turn of its
newest message, `results.newest`, and the turn of the prompt before), an instruction keeps that turn as its
`turn_floor`, and the accepted instructions before it keep it as their `turn_ceiling`, with the child's newest message
at that moment as their `ceiling_message`: a turn a person types into the pane later is a later turn and not their
result (KONZEPT E-56, `results.final`). A turn the model provider refused and the platform continues (`idle` with a
`stop_error` `model.retry.continues` names for a subagent, a refused login included) is not ended here and the
platform's continuation of it bounds nothing (`model.retry.is_continuation`): the continued turn is still the
instruction's, and its answer the instruction's result; `model.retry` ends the turn when it gives up."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.model import retry
from agent_runner.sessions import records
from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import instructions, remote, results
from agent_runner.subagents.controller import existing

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    if session.depth == 0:
        return
    state, prompt_id = body.get("state"), body.get("prompt_id")
    at = datetime.fromtimestamp(journal.env.wall(), UTC)
    if state == "prompt_accepted":
        # every accepted prompt starts the next transcript turn: above the turn of the newest message and the turn of
        # the prompt before (the guest may write that turn's last message only after this acceptance)
        current = await records.get(conn, session.id)
        before = 0 if current is None or current.prompt_turn is None else current.prompt_turn
        newest_turn, newest_message = await results.newest(conn, journal.env.storage_key, session)
        turn = max(newest_turn, before) + 1
        await records.update(conn, session.id, prompt_turn=turn)
        # it also bounds the instructions accepted before it (`instructions.ceiling`) - except the platform's
        # continuation of a turn a model rate limit ended, which goes on with that instruction's turn (`model.retry`)
        if not await retry.is_continuation(conn, session.id, prompt_id):
            await instructions.ceiling(conn, session.id, str(prompt_id), turn, newest_message)
        if await _awaited(conn, session, prompt_id) is not None:
            # its messages are those of this turn (`instructions`, KONZEPT E-56)
            await instructions.accepted(conn, session.id, str(prompt_id), at, turn)
            # a child whose parent runs on another device also marks the turn in its own event order
            await remote.mark_accepted(journal.env, conn, session, str(prompt_id))
    elif state == "prompt_refused" and body.get("reason") == "delivery_failed":
        await _refused(journal.env, conn, session, prompt_id, at)
    elif state == "idle" and not retry.continues(journal.env, session, body.get("stop_error")):
        # a turn a retryable model error or a refused sign-in ended is continued by the platform (`model.retry`),
        # which ends it itself when it gives up; a child whose parent runs on another device also marks the end in its
        # own event order
        ended = await instructions.turn_ended(conn, session.id, at)
        await remote.mark_ended(journal.env, conn, session, ended)
    controller = existing(journal.env.context)
    if controller is not None:
        controller.observed(session)


async def _awaited(
    conn: AsyncConnection[Any], session: LocalSession, prompt_id: object
) -> instructions.Instruction | None:
    """The instruction `prompt_id` of the child that awaits its acceptance (`instructions.awaits`), None: none."""
    if not isinstance(prompt_id, str) or _UUID_RE.fullmatch(prompt_id) is None:
        return None
    found = await instructions.get(conn, prompt_id)
    return found if instructions.awaits(found, session.id) else None


async def _refused(
    env: Any, conn: AsyncConnection[Any], session: LocalSession, prompt_id: object, at: datetime
) -> None:
    """The guest took an instruction and could not hand it to the agent: it ends without a turn, so the child rests, its
    parent is pinged and reads `texts.NOT_TAKEN`, and the next instruction is handed over. The marks of a child whose
    parent runs on another device begin and end it there with the ceiling of a turn without an answer
    (`remote.NO_ANSWER`), so a turn typed into the pane later is not its result. A child still in its start is left to
    the watch over starts, as before, and one the runner had given up (`Turns._undeliver`) is no instruction to end."""
    found = await _awaited(conn, session, prompt_id)
    if session.state in records.START_CHAIN or found is None or found.not_taken or found.delivered_at is None:
        return
    await instructions.refused(conn, str(prompt_id), at)
    await remote.mark_accepted(env, conn, session, str(prompt_id))
    await remote.mark_ended(env, conn, session, [(str(prompt_id), remote.NO_ANSWER)])


OBSERVERS = [StateObserver("subagents.children", observe)]
