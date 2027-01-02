"""The final text and the turn end of a child session, read from the local outbox (05-runner.md section 13, ADR-038).

The session area turns every guest `session.output` and `session.hook` record into a device event whose draft the
outbox keeps, sealed with the storage key (`sync.outbox`, 05 section 2.3: local storage before the network). The
subagent area reads these drafts back instead of keeping a second copy of confidential text: newest first, only
`event` items written since the child was created (one minute of margin for the store clock), only drafts whose
header names the child. Drafts that wait in a scope queue (`runner.outbox_held`, KOR-08/ADR-047) are newer than every
numbered item and are read first; both are read in one snapshot.

- `final_text`: the last assistant message of the child = the newest `session.output` record and the records of the
  same message (the guest writes a block that arrives after its message as `<message_id>-<n>`, `transcript.py`),
  joined by a blank line in journal order and cut to 64 KiB. A child without output has the final text `""`.
  `final` also names that message (`message_id` of its newest record). The result of an instruction is the last
  message of its own transcript turn: the newest one of a turn at or above its `turn_floor` and below its
  `turn_ceiling` (`instructions`), because a person may type into the child's pane afterwards (KONZEPT E-56, change of
  2026-12-04) and that later turn's answer is no instruction's result - without a message there, the child's newest
  message when the next prompt was accepted (`ceiling_message`); once known, its `message_id` is kept on the
  instruction and read again (`message`).
- `keep` / `kept`: the drafts last only until the retention prunes them, an hour after the hub acknowledged them
  (`sync.outbox.prune`). So the result text of an instruction is kept with the instruction once the end of its turn
  was handled (`turns.Turns._turn_ended`; for a child on another device `remote.Remote.tick`), or once the end of a
  child stopped before that settled (`turns.Turns.keep_ended`; elsewhere `remote.keep_dropped`): the text as the answer
  carries it (cut to 64 KiB), sealed with the key of the child's task (`taskseal.wrap_text`,
  `runner.subagent_instruction.final_text`). `get_subagent_result` reads it from there at any later time, also after
  the child ended; the wipe of the closed task deletes the row and destroys the key (ADR-776). A turn that ended
  without a message keeps nothing, and its answer is read from the drafts as before.
- `newest`: the transcript turn (each `session.output` names it, `turn`) and the `message_id` of the child's newest
  message.
- `turn_end`: `Stop` or `StopFailure` of the newest such `session.hook` record of the child (None without one).
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

from agent_runner import taskseal
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import instructions
from agent_runner.subagents.rules import cut_text
from agent_runner.sync.outbox import event_drafts

BATCH = 256
MARGIN = timedelta(minutes=1)
TURN_ENDS = frozenset({"Stop", "StopFailure"})
_PART_RE = re.compile(r"^(.+)-[0-9]+$")
KEPT = "result:"
"""Prefix of the name a kept result text is sealed under (`keep`): the instruction's ID follows."""


async def keep(conn: AsyncConnection[Any], task_id: str, operation_id: str, text: str, *, renew: bool = False) -> None:
    """Keep `text` as the result of the instruction `operation_id` of a child of the task (module docstring); the
    first kept text stays, unless `renew` puts the fuller one in its place (`remote.keep_dropped`)."""
    sealed = taskseal.wrap_text(task_id, KEPT + operation_id, cut_text(text))
    await instructions.keep_text(conn, operation_id, sealed, renew=renew)


async def kept(conn: AsyncConnection[Any], task_id: str, operation_id: str) -> str | None:
    """The kept result text of the instruction; None when none is kept or the task's key no longer opens it."""
    sealed = await instructions.kept_text(conn, operation_id)
    return None if sealed is None else taskseal.unwrap_text(task_id, KEPT + operation_id, sealed)


async def drafts(
    conn: AsyncConnection[Any], storage_key: bytes, session: LocalSession
) -> AsyncGenerator[tuple[str, dict[str, Any]]]:
    """`(kind, body)` of the child's event drafts, newest first (`outbox.event_drafts`, one snapshot)."""
    async with aclosing(event_drafts(conn, storage_key, session.created_at - MARGIN, BATCH)) as found:
        async for draft in found:
            header = draft["header"]
            if header["session"] == session.id:
                yield str(header["kind"]), draft["body"]


def _same_message(newest: str, message_id: str) -> bool:
    part = _PART_RE.fullmatch(newest)
    base = newest if part is None else part.group(1)
    return message_id in (newest, base) or (message_id.startswith(base + "-") and message_id[len(base) + 1 :].isdigit())


def _turn(body: Mapping[str, Any]) -> int:
    """The transcript turn a `session.output` names (`agent_guest.transcript`), 0 without a valid one."""
    turn = body.get("turn")
    return turn if type(turn) is int and turn > 0 else 0


turn_of = _turn
"""`_turn` for the kept outputs of a child on another device (`remote.turn_message`)."""


async def newest(conn: AsyncConnection[Any], storage_key: bytes, session: LocalSession) -> tuple[int, str | None]:
    """`(turn, message_id)` of the child's newest message, `(0, None)` without one."""
    async with aclosing(drafts(conn, storage_key, session)) as items:
        async for kind, body in items:
            if kind == "session.output":
                return _turn(body), str(body.get("message_id", ""))
    return 0, None


async def _outputs(
    conn: AsyncConnection[Any], storage_key: bytes, session: LocalSession, floor: int | None, message: str | None
) -> list[tuple[str, int, str]]:
    """`(message_id, turn, text)` of the child's messages, newest first, read only as far as needed: with `message` the
    records of that message (skipping later ones, ending at the first earlier one); with `floor` every message of a
    turn at or above it; else the newest message's own records."""
    return await _entries(drafts(conn, storage_key, session), floor, message)


async def _entries(
    records: AsyncGenerator[tuple[str, dict[str, Any]]], floor: int | None, message: str | None
) -> list[tuple[str, int, str]]:
    """`_outputs` of `(kind, body)` records, newest first: of a local child its drafts, of a child on another device
    its kept events (`text_of`)."""
    found: list[tuple[str, int, str]] = []
    async with aclosing(records) as items:
        async for kind, body in items:
            if kind != "session.output":
                continue
            entry = (str(body.get("message_id", "")), _turn(body), str(body.get("text", "")))
            if message is not None:
                if _same_message(message, entry[0]):
                    found.append(entry)
                elif found:
                    break  # the message's records are complete: an earlier message follows
                continue
            if floor is not None and entry[1] < floor:
                break  # an earlier turn: the turns below the floor are no instruction of this one's
            if floor is None and found and not _same_message(found[0][0], entry[0]):
                break
            found.append(entry)
    return found


async def final(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    session: LocalSession,
    message: str | None = None,
    *,
    floor: int | None = None,
    ceiling: int | None = None,
    ceiling_message: str | None = None,
) -> tuple[str, str | None]:
    """`(text, message)`: the child's last assistant message and its `message_id` (module docstring). With `floor` (an
    instruction's `turn_floor`) the newest message of a transcript turn at or above it and below `ceiling` (its
    `turn_ceiling`, the turn of the next prompt the child accepted) - the instruction's own turn, also when the turn
    number rose inside it, so a later one, such as one a person typed into the pane, is not taken. Without such a
    message, once a later prompt bounds it: `ceiling_message`, the child's newest message when that prompt was
    accepted (the guest's count may have begun again, `instructions`), `("", None)` when the child had none; without a
    bound the newest message as before. With `message` that message itself (kept on the instruction), `""` when its
    records are gone."""
    if message is None and floor is not None:
        entries = await _outputs(conn, storage_key, session, floor, None)
        message = next((m for m, turn, _text in entries if ceiling is None or turn < ceiling), None)
        if message is None and ceiling is not None:
            message = ceiling_message
            if message is None:
                return "", None
    if message is None:
        entries = await _outputs(conn, storage_key, session, None, None)
        message = entries[0][0] if entries else None
    else:
        entries = await _outputs(conn, storage_key, session, None, message)
    parts = [text for message_id, _of, text in entries if message is not None and _same_message(message, message_id)]
    return cut_text("\n\n".join(reversed(parts))), message


async def final_text(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    session: LocalSession,
    message: str | None = None,
    *,
    floor: int | None = None,
    ceiling: int | None = None,
    ceiling_message: str | None = None,
) -> str:
    """The text of `final`."""
    found = await final(
        conn, storage_key, session, message, floor=floor, ceiling=ceiling, ceiling_message=ceiling_message
    )
    return found[0]


async def text_of(records: AsyncGenerator[tuple[str, dict[str, Any]]], message: str | None = None) -> str:
    """The text of the message `message` (None: the newest message) of `(kind, body)` records, newest first (module
    docstring): the final text of a child on another device from its kept events (`remote.final_text`); `""` when the
    message's records are gone."""
    entries = await _entries(records, None, message)
    if message is None:
        message = entries[0][0] if entries else None
    parts = [text for message_id, _of, text in entries if message is not None and _same_message(message, message_id)]
    return cut_text("\n\n".join(reversed(parts)))


async def turn_end(conn: AsyncConnection[Any], storage_key: bytes, session: LocalSession) -> str | None:
    async with aclosing(drafts(conn, storage_key, session)) as items:
        async for kind, body in items:
            event = body.get("event")
            if kind == "session.hook" and event in TURN_ENDS:
                return str(event)
    return None
