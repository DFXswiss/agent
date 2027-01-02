"""The instructions of a child session (`runner.subagent_instruction`, migration 0030; ADR-088 section 1).

A child gets its instructions from its parent session: the `subagent.request` that started it (the first instruction,
handed over with the start's initial prompt) and every `subagent.instruct`. The instruction ID is the operation ID and
the guest's `prompt_id`. The rows hold no text (the prompt is the operation's parameter) and move forward only:

- `add`: the instruction is known (`created_at` = the receipt of its operation, the order of creation);
- `delivered`: the guest registered its prompt (the start's initial prompt counts as registered with the start);
- `accepted` (the state observer, guest `prompt_accepted` with that `prompt_id`): the child's turn on it began, with
  its `turn_floor` - the transcript turn that acceptance counted (`runner.session.prompt_turn`, migration
  `0075_subagent_result_message`, KONZEPT E-56 change of 2026-12-04);
- `ceiling` (the state observer, every later `prompt_accepted` of the child, a typed one too): the turn counted for
  the next prompt becomes the `turn_ceiling` of the accepted instructions before it, and the child's newest message
  at that moment their `ceiling_message`. The instruction's messages are those of a turn at or above its floor and
  below its ceiling, so a turn a person types into the pane afterwards is not its result, whatever order the guest
  writes the messages in and however often the turn number rose inside its turn (`results.final`). Without a message
  there its result is the `ceiling_message`: the guest counts the turns of one agent start only, in the transcript
  file it reads (after a resume that followed a `/clear` in the pane it counts from 1 again), and one whose own turn
  wrote no text has no answer of its own, so the message before the next prompt is the best one there is;
- `turn_ended` (the state observer, guest `idle`; `model.retry` when it gives up a turn): every accepted instruction
  of the child whose turn had not ended;
- `refused` (the state observer, guest `prompt_refused` `delivery_failed` with that `prompt_id`): the guest took the
  prompt and could not hand it to the agent; the instruction ends without a turn (`ended_at` without `accepted_at`,
  `Instruction.not_taken`), so the next one is handed over. An acceptance that follows after all (the runner
  restarted and registered it again before it read the refusal) opens it again (`accepted`);
- `result_message` (`turns.Turns._turn_ended`): the `message_id` of the result, kept once the end was handled;
- `keep_text` (`results.keep`, with that end or the child's own): the result text itself, sealed with the key of the child's task
  (`final_text`, migration `20270102123400_subagent_kept_result`), so the answer outlasts the outbox drafts and the
  child. It is the only text of a row and is read by `kept_text` alone, never with `COLUMNS`: the passes that read the
  instructions of every child each second carry no text.

**Live** instructions are the delivered ones and those whose operation is still `executing` (its executor waits for
its turn). A row that was never delivered and whose operation ended (failed, or failed `timeout` after a restart of
the daemon) is no instruction any more: it neither blocks the next one nor answers `get_subagent_result`.

- `ahead(conn, child, operation_id)`: a live instruction of the child created before this one whose turn has not
  ended - the one-at-a-time rule: an instruction is handed over only after every earlier one was accepted and its turn
  ended.
- `newest(conn, children)`: the newest live instruction of each child.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

COLUMNS = (
    "operation_id::text AS operation_id, child_session_id::text AS child_session_id,"
    " parent_session_id::text AS parent_session_id, actor_id::text AS actor_id, created_at, delivered_at,"
    " accepted_at, ended_at, turn_floor, turn_ceiling, ceiling_message, result_message"
)
LIVE = (
    "(i.delivered_at IS NOT NULL OR EXISTS (SELECT 1 FROM runner.operation o WHERE o.id = i.operation_id"
    " AND o.state = 'executing'))"
)


@dataclass(frozen=True)
class Instruction:
    operation_id: str
    child_session_id: str
    parent_session_id: str
    actor_id: str | None
    created_at: datetime
    delivered_at: datetime | None
    accepted_at: datetime | None
    ended_at: datetime | None
    turn_floor: int | None = None
    """The lowest transcript turn the instruction's messages can have (module docstring), None before."""
    turn_ceiling: int | None = None
    """The turn of the next prompt the child accepted (module docstring), None while none followed."""
    ceiling_message: str | None = None
    """The `message_id` of the child's newest message when that prompt was accepted, None before or without one."""
    result_message: str | None = None
    """The `message_id` of the result, kept once the turn's end was handled (`result_message`), None before."""

    @property
    def not_taken(self) -> bool:
        """It ended without a turn: the agent never got it (`refused`)."""
        return self.ended_at is not None and self.accepted_at is None


async def result_message(conn: AsyncConnection[Any], operation_id: str, message: str | None) -> None:
    """Keep the message an instruction's turn ended with (`turns.Turns._turn_ended`); only the first one is kept."""
    await conn.execute(
        "UPDATE runner.subagent_instruction SET result_message = %s WHERE operation_id = %s AND result_message IS NULL",
        (message, operation_id),
    )


async def keep_text(conn: AsyncConnection[Any], operation_id: str, sealed: str, *, renew: bool = False) -> None:
    """Keep the sealed result text of an instruction (`results.keep`); only the first one is kept, unless `renew`."""
    await conn.execute(
        "UPDATE runner.subagent_instruction SET final_text = %s WHERE operation_id = %s AND (final_text IS NULL OR %s)",
        (sealed, operation_id, renew),
    )


async def kept_text(conn: AsyncConnection[Any], operation_id: str) -> str | None:
    """The sealed result text of an instruction; None when none is kept (module docstring)."""
    cursor = await conn.execute(
        "SELECT final_text FROM runner.subagent_instruction WHERE operation_id = %s", (operation_id,)
    )
    row = await cursor.fetchone()
    return None if row is None else row[0]


async def add(
    conn: AsyncConnection[Any],
    *,
    operation_id: str,
    child_id: str,
    parent_id: str,
    actor_id: str | None,
    created_at: datetime,
    delivered_at: datetime | None = None,
    requested_model: str | None = None,
) -> None:
    """Record an instruction once (a repeated call keeps the first row); `requested_model` is the model the child of
    a request that named a `model_id` starts on, kept with its first instruction (`requested_model`): the model the
    hub decided for it (`controller.Subagents.start_child`; for a child whose parent runs on another device the
    model its entry lists, `remote.Remote._start`, `0079_remote_children`); the empty text is the program's default, as
    in `starts_on`."""
    await conn.execute(
        "INSERT INTO runner.subagent_instruction (operation_id, child_session_id, parent_session_id, actor_id,"
        " created_at, delivered_at, requested_model) VALUES (%s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (operation_id) DO NOTHING",
        (operation_id, child_id, parent_id, actor_id, created_at, delivered_at, requested_model),
    )


async def starts_on(conn: AsyncConnection[Any], operation_id: str, model: str | None) -> None:
    """The model a child the hub placed beside its parent starts on (`remote.Remote._start`): its request was recorded
    before the hub placed it, without a model (`requested_model`). None, the program's default in place of a model its
    provider retired, is kept as the empty text: the operation's parameter then no longer names the child's model."""
    await conn.execute(
        "UPDATE runner.subagent_instruction SET requested_model = %s WHERE operation_id = %s",
        (model or "", operation_id),
    )


async def requested_model(conn: AsyncConnection[Any], child_id: str) -> str | None:
    """The model the child of a `subagent.request` that named a `model_id` runs on, None for a request that named none
    and for a child the hub started on its program's default instead (the empty text, `add`, `starts_on`): the
    `requested_model` kept with its first instruction, whether or not an operation row of the request is there - the
    model the hub decided for it, which may stand in place of the requested one (the base's model of Review 2,
    ADR-1882 amendment of 2026-12-23), kept by its start; for a child placed here for a parent on another device,
    which has no operation row here, the model its start took (ADR-631 section 7, HOT-31; since migration
    `0079_remote_children`) -, else, for a local child whose row keeps none (started before 2026-12-23), its
    operation's parameter on the parent's device; None as well when neither is there (such a row whose operation row is
    gone)."""
    cursor = await conn.execute(
        "SELECT COALESCE(i.requested_model, o.params->>'model_id') FROM runner.subagent_instruction i"
        " LEFT JOIN runner.operation o ON o.id = i.operation_id"
        " WHERE i.child_session_id = %s AND (o.type = 'subagent.request' OR i.requested_model IS NOT NULL)"
        " ORDER BY i.created_at LIMIT 1",
        (child_id,),
    )
    row = await cursor.fetchone()
    return None if row is None else row[0] or None


async def get(conn: AsyncConnection[Any], operation_id: str) -> Instruction | None:
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(f"SELECT {COLUMNS} FROM runner.subagent_instruction WHERE operation_id = %s", (operation_id,))
    row = await cursor.fetchone()
    return None if row is None else Instruction(**row)


async def ahead(conn: AsyncConnection[Any], child_id: str, operation_id: str) -> bool:
    """A live instruction of the child before `operation_id` whose turn has not ended (module docstring)."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM runner.subagent_instruction i, runner.subagent_instruction mine"
        f" WHERE mine.operation_id = %s AND i.child_session_id = %s AND i.ended_at IS NULL AND {LIVE}"
        " AND (i.created_at, i.operation_id) < (mine.created_at, mine.operation_id))",
        (operation_id, child_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return bool(row[0])


async def newest(conn: AsyncConnection[Any], children: list[str]) -> dict[str, Instruction]:
    """The newest live instruction of each of `children` that has one."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT DISTINCT ON (i.child_session_id) {COLUMNS} FROM runner.subagent_instruction i"
        f" WHERE i.child_session_id = ANY(%s::uuid[]) AND {LIVE}"
        " ORDER BY i.child_session_id, i.created_at DESC, i.operation_id DESC",
        (children,),
    )
    return {row["child_session_id"]: Instruction(**row) for row in await cursor.fetchall()}


async def newest_delivered(conn: AsyncConnection[Any], children: list[str]) -> dict[str, Instruction]:
    """The newest handed-over instruction of each of `children` that has one (a child on another device, whose
    instruction counts as handed over once its device accepted it, ADR-631 section 7)."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT DISTINCT ON (i.child_session_id) {COLUMNS} FROM runner.subagent_instruction i"
        " WHERE i.child_session_id = ANY(%s::uuid[]) AND i.delivered_at IS NOT NULL"
        " ORDER BY i.child_session_id, i.created_at DESC, i.operation_id DESC",
        (children,),
    )
    return {row["child_session_id"]: Instruction(**row) for row in await cursor.fetchall()}


async def open_delivered(conn: AsyncConnection[Any], children: list[str]) -> list[Instruction]:
    """The handed-over instructions of `children` whose turn has not ended, oldest first per child (a child on another
    device, ADR-631 section 7: its device may accept a later instruction before this device saw the end of an earlier
    turn)."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {COLUMNS} FROM runner.subagent_instruction i WHERE i.child_session_id = ANY(%s::uuid[])"
        " AND i.delivered_at IS NOT NULL AND i.ended_at IS NULL"
        " ORDER BY i.child_session_id, i.created_at, i.operation_id",
        (children,),
    )
    return [Instruction(**row) for row in await cursor.fetchall()]


async def ended_before_newest(conn: AsyncConnection[Any], children: list[str], since: datetime) -> list[Instruction]:
    """The instructions of `children` whose turn ended at or after `since` and that are not their child's newest one
    (a later instruction followed quickly), oldest first."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {COLUMNS} FROM runner.subagent_instruction i WHERE i.child_session_id = ANY(%s::uuid[])"
        " AND i.ended_at IS NOT NULL AND i.ended_at >= %s AND EXISTS (SELECT 1 FROM runner.subagent_instruction j"
        " WHERE j.child_session_id = i.child_session_id AND (j.created_at, j.operation_id) > (i.created_at,"
        " i.operation_id)) ORDER BY i.ended_at, i.operation_id",
        (children, since),
    )
    return [Instruction(**row) for row in await cursor.fetchall()]


async def ended_since(conn: AsyncConnection[Any], children: list[str], since: datetime) -> list[Instruction]:
    """The instructions of `children` whose turn ended at or after `since`, oldest end first."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {COLUMNS} FROM runner.subagent_instruction i WHERE i.child_session_id = ANY(%s::uuid[])"
        " AND i.ended_at >= %s ORDER BY i.ended_at, i.operation_id",
        (children, since),
    )
    return [Instruction(**row) for row in await cursor.fetchall()]


async def delivered(conn: AsyncConnection[Any], operation_id: str, at: datetime) -> None:
    await conn.execute(
        "UPDATE runner.subagent_instruction SET delivered_at = %s WHERE operation_id = %s AND delivered_at IS NULL",
        (at, operation_id),
    )


async def undelivered(conn: AsyncConnection[Any], operation_id: str) -> None:
    """A prompt marked as handed over that the guest refused or never got: pending again (it stays live only while
    its operation executes, `LIVE`, so a failed one blocks no later instruction). One the guest had taken, its answer
    lost, and refused since (`refused`) stays handed over and ended: it is not registered again."""
    await conn.execute(
        "UPDATE runner.subagent_instruction SET delivered_at = NULL WHERE operation_id = %s AND accepted_at IS NULL"
        " AND ended_at IS NULL",
        (operation_id,),
    )


def awaits(found: Instruction | None, child_id: str) -> bool:
    """`found` is an instruction of the child it has not accepted yet (`accepted` moves it): one still open, one that
    ended without a turn (`refused`, `Instruction.not_taken`), or one the runner had given up (`accepted`)."""
    return found is not None and found.child_session_id == child_id and found.accepted_at is None


async def accepted(
    conn: AsyncConnection[Any], child_id: str, prompt_id: str, at: datetime, turn_floor: int | None = None
) -> None:
    """The child accepted the prompt `prompt_id` (a UUID): the turn on that instruction began, its messages from the
    transcript turn `turn_floor` on (module docstring). One that had ended without a turn is open again. An acceptance
    proves the hand-over, also of an instruction the runner had given up because the guest's answer to its registration
    never came."""
    await conn.execute(
        "UPDATE runner.subagent_instruction SET accepted_at = %s, turn_floor = %s, ended_at = NULL,"
        " delivered_at = COALESCE(delivered_at, %s) WHERE operation_id = %s"
        " AND child_session_id = %s AND accepted_at IS NULL",
        (at, turn_floor, at, prompt_id, child_id),
    )


async def refused(conn: AsyncConnection[Any], operation_id: str, at: datetime) -> None:
    """The child's agent did not get the open instruction that awaited its acceptance (`awaits`): it ends without a
    turn (module docstring)."""
    await conn.execute(
        "UPDATE runner.subagent_instruction SET ended_at = %s WHERE operation_id = %s AND accepted_at IS NULL"
        " AND ended_at IS NULL",
        (at, operation_id),
    )


async def ceiling(conn: AsyncConnection[Any], child_id: str, prompt_id: str, turn: int, message: str | None) -> None:
    """The child accepted a prompt (`prompt_id`, any text) that began the transcript turn `turn` while `message` was its
    newest message: the upper bound of the accepted instructions before it that have none yet (module docstring). A
    repeated acceptance of an instruction's own prompt does not bound that instruction."""
    await conn.execute(
        "UPDATE runner.subagent_instruction SET turn_ceiling = %s, ceiling_message = %s WHERE child_session_id = %s"
        " AND accepted_at IS NOT NULL AND turn_floor IS NOT NULL AND turn_floor < %s AND turn_ceiling IS NULL"
        " AND operation_id::text <> %s",
        (turn, message, child_id, turn, prompt_id),
    )


async def turn_ended(conn: AsyncConnection[Any], child_id: str, at: datetime) -> list[tuple[str, int | None]]:
    """The turn of every accepted instruction of the child whose turn had not ended ended at `at`; `(operation_id,
    turn_ceiling)` of each, oldest first (for the end mark of a child whose parent runs on another device,
    `remote.mark_ended`)."""
    cursor = await conn.execute(
        "WITH ended AS (UPDATE runner.subagent_instruction SET ended_at = %s WHERE child_session_id = %s"
        " AND accepted_at IS NOT NULL AND ended_at IS NULL RETURNING operation_id, turn_ceiling, created_at)"
        " SELECT operation_id::text, turn_ceiling FROM ended ORDER BY created_at, operation_id",
        (at, child_id),
    )
    return [(str(row[0]), row[1]) for row in await cursor.fetchall()]
