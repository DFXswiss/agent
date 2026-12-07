"""Observer of the guest's `session.state` records (`sessions.extensions` `OBSERVERS`, ADR-032; 05-runner.md section
13, ADR-088 section 1): every record of a child session (`depth` > 0) tells the controller its state, so the end of a
turn (`idle`) and the child's end are handled at once instead of at the next tick. In the journal page's transaction
it also moves the child's instructions (`instructions.py`): `prompt_accepted {prompt_id}` -> that instruction's turn
began (for a child whose parent runs on another device also the mark that names the instruction in the child's own
event order, `remote.mark_accepted`), `idle` -> the turn of every accepted instruction ended. Every `prompt_accepted`
of a child also counts its transcript turn (`runner.session.prompt_turn`: one above the higher of the turn of its
newest message, `results.newest`, and the turn of the prompt before), an instruction keeps that turn as its
`turn_floor`, and the accepted instructions before it keep it as their `turn_ceiling`, with the child's newest message
at that moment as their `ceiling_message`: a turn a person types into the pane later is a later turn and not their
result (KONZEPT E-56, `results.final`)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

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
        # it also bounds the instructions accepted before it (`instructions.ceiling`)
        await instructions.ceiling(conn, session.id, str(prompt_id), turn, newest_message)
        known = isinstance(prompt_id, str) and _UUID_RE.fullmatch(prompt_id) is not None
        if known and instructions.awaits(await instructions.get(conn, str(prompt_id)), session.id):
            # its messages are those of this turn (`instructions`, KONZEPT E-56)
            await instructions.accepted(conn, session.id, str(prompt_id), at, turn)
            # a child whose parent runs on another device also marks the turn in its own event order
            await remote.mark_accepted(journal.env, conn, session, str(prompt_id))
    elif state == "idle":
        await instructions.turn_ended(conn, session.id, at)
    controller = existing(journal.env.context)
    if controller is not None:
        controller.observed(session)


OBSERVERS = [StateObserver("subagents.children", observe)]
