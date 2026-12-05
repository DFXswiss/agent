"""What a move of a task off this device closes, one registry per daemon (ADR-631 sections 3 and 6; the decision itself
is `prompts.release`).

The registry is read and written without an `await`, so a call or an operation either begins before a decision closes
the task or is refused by it - nothing slips between the two:

- **the gate** (`gated`, section 6 step 3.1): a cut decision closes it for the task before it checks anything; until
  it answers `busy` (the gate opens again) or `cutting` (the sessions then leave), every new work VM or browser call
  (`workvm.journal.Calls.spawn`) and every new operation (`operations.journal`, `operations.pipeline`) of the task's
  sessions is refused with `MOVING`;
- **the leaving mark** (`leaving`, section 3 step 2): the sessions of a task released or cut on this device - the main
  session and its subagents at that moment -, whose work VM scopes take no new call, job or start (`MOVING`) until
  they ended. It names sessions, not the task: a new session of the task the hub places here later is not refused;
- **the turn of each main session** (`turns`, written by `sessions.journal` when the guest accepts a prompt): which
  prompt started the running turn, whether a prompt the runner wrote (`platform_prompt`) or text typed into the pane
  (`typed_prompt`) started it, and the store time of that transaction;
- **effects outside the platform** (`effects`, written by `workvm.journal.Calls` when a call ended): per task the
  newest time a call began that reached a VM (`reached`: `WorkVms._tool` ran it, or a browser action went to its
  browser VM), `NO_EFFECT_TOOLS` aside. A call answered `starting` while its implicit start waits, and a call that
  failed before it reached a VM, ran nothing and is no effect (ADR-631 section 6 step 2);
- **the calls that ended** (`ended`, per task, written by `workvm.journal.Calls` when a call ended): a release between
  turns compares it before and after it read the task's scope, so a call that began and ended meanwhile is `busy`;
- **operations the gate refused** (`refused`, bounded): the pipeline ends them without registration, and a cut
  decision does not count them.

All of it is memory of this daemon: after a restart no turn is known, so no turn is cut (`busy`) until the next one
began - an effect from before the restart is never missed. What must survive a restart is **the mark** of a session
released or cut here (`mark`, a `runner.sync_state` row `moving_<session hex>` written in the transaction of its
`stopping`/`device_short`): `session_moving` refuses the calls and operations of the session and its subagents while it
is `stopping`, also when `Moves` started empty. The marks go when the hub no longer sends `capacity_move` or the
session ended (`drop_marks`), so a session stopped for any other reason - a person's stop, an unassigned task - and
every session of a hub without `capacity_move` behave as before ADR-631.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

ATTRIBUTE = "_capacity_moves"
MOVING = (
    "The task is moving to an execution device with room; nothing was run. Request it again in a minute: the task goes"
    " on there."
)
"""The answer of a call or an operation the gate or the leaving mark refused (retryable)."""
NO_EFFECT_TOOLS = frozenset({"workvm_status", "workvm_sync"})
"""The work VM tools that reach nothing outside the platform (ADR-631 section 6 step 2): every other work VM tool and
every browser action counts as an effect."""
REFUSED_MAX = 10_000
"""Operation IDs the registry remembers as refused (then it starts over: an old one is long ended); also the most tasks
`effects` and `ended` keep (the task touched longest ago goes first)."""
MARK_PREFIX = "moving_"
"""The `runner.sync_state` key of a session released or cut here: this prefix and the session ID's hex digits."""


@dataclass(frozen=True)
class Turn:
    """The running turn of a main session: the prompt the guest accepted (None: not a UUID), the reason of its
    `working` transition (`platform_prompt`, `typed_prompt`, None for a delivered prompt of the hub's queue) and the
    store time (Unix seconds) of the transaction that recorded it."""

    prompt_id: str | None
    reason: str | None
    at: float


@dataclass
class Moves:
    gated: set[str] = field(default_factory=set)
    """Tasks whose gate a cut decision closed."""
    leaving: dict[str, str] = field(default_factory=dict)
    """Session ID -> task ID of every session that leaves with a released or cut main session."""
    turns: dict[str, Turn] = field(default_factory=dict)
    """Main session ID -> its running turn."""
    effects: dict[str, float] = field(default_factory=dict)
    """Task ID -> Unix time of the newest call with an effect outside the platform."""
    ended: dict[str, int] = field(default_factory=dict)
    """Task ID -> how many calls of its sessions ended (any call, also one refused or without an effect)."""
    refused: set[str] = field(default_factory=set)
    """Operation IDs refused by the gate or the leaving mark."""
    ends: dict[str, dict[str, object]] = field(default_factory=dict)
    """Main session ID -> the further fields of its `stopped` transition after a release (none) or a cut (`cut`,
    `prompt_event_id`, ADR-631 section 6 step 4); its reason is `device_short` (`stopped`)."""

    def stopped(self, session_id: str) -> dict[str, object] | None:
        """The further fields of the `stopped` transition of a released or cut main session (whoever reports the end:
        the device's stop or the guest's journal), None for any other session."""
        return self.ends.get(session_id)

    def closed(self, task_id: str, session_id: str) -> bool:
        """Whether a new call or operation of the session is refused (`MOVING`)."""
        return task_id in self.gated or session_id in self.leaving

    def turn_began(self, session_id: str, prompt_id: object, reason: str | None, at: float) -> None:
        self.turns[session_id] = Turn(prompt_id if isinstance(prompt_id, str) else None, reason, at)

    def effect(self, task_id: str, at: float) -> None:
        _touch(self.effects, task_id, max(at, self.effects.get(task_id, at)))

    def call_ended(self, task_id: str) -> None:
        _touch(self.ended, task_id, self.ended.get(task_id, 0) + 1)

    def calls_ended(self, task_id: str) -> int:
        """How many calls of the task's sessions ended so far (`ended`)."""
        return self.ended.get(task_id, 0)

    def refuse(self, operation_id: str) -> None:
        if len(self.refused) >= REFUSED_MAX:
            self.refused.clear()
        self.refused.add(operation_id)

    def refuses(self, operation_id: str, session_id: str) -> bool:
        """Whether the pipeline ends the operation unregistered with `MOVING`: the gate refused it on its arrival, or
        its session leaves."""
        return operation_id in self.refused or session_id in self.leaving

    def forget(self, session_ids: Iterable[str]) -> None:
        """These sessions ended here: their leaving mark and turn go."""
        for session_id in session_ids:
            self.leaving.pop(session_id, None)
            self.turns.pop(session_id, None)
            self.ends.pop(session_id, None)


def _touch(found: dict[str, Any], key: str, value: Any) -> None:
    """Set `found[key]` as the newest entry; beyond `REFUSED_MAX` tasks the one touched longest ago goes."""
    found.pop(key, None)
    found[key] = value
    if len(found) > REFUSED_MAX:
        del found[next(iter(found))]


_REACHED: ContextVar[list[bool] | None] = ContextVar("moving_reached", default=None)
"""The mark of the call the current asyncio task answers (`watch`): set once the call reached a VM."""


@contextmanager
def watch() -> Iterator[list[bool]]:
    """Watch one call (`workvm.journal.Calls`): the list holds True once `reached` ran for it in this task."""
    found: list[bool] = []
    token = _REACHED.set(found)
    try:
        yield found
    finally:
        _REACHED.reset(token)


def reached() -> None:
    """The call of this task reached a VM: `WorkVms._tool` runs it, or a browser action goes to its browser VM. A call
    answered `starting` while its implicit start waits, or one that failed before, never gets here."""
    found = _REACHED.get()
    if found is not None and not found:
        found.append(True)


def effect_of(tool: str, reached_vm: bool) -> bool:
    """Whether a work VM or browser call counts for the bound of a cut (ADR-631 section 6 step 2): it reached a VM, and
    it is not one of `NO_EFFECT_TOOLS`."""
    return reached_vm and tool not in NO_EFFECT_TOOLS


def mark_key(session_id: str) -> str:
    """The `runner.sync_state` key of the mark of a session released or cut here."""
    return MARK_PREFIX + uuid.UUID(session_id).hex


_MARK_OF = "'" + MARK_PREFIX + "' || replace({}::text, '-', '')"
"""The mark key of a session ID column, in SQL (`mark_key`)."""


async def mark(conn: Any, session_id: str, task_id: str) -> None:
    """The session was released or cut here (`prompts.release`, in the transaction of its `stopping`): it keeps its
    calls and operations refused across a restart of the daemon (`session_moving`)."""
    await conn.execute(
        "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (mark_key(session_id), task_id),
    )


async def session_moving(conn: Any, session_id: str) -> bool:
    """Whether the session or its main session was released or cut here (`mark`) and is stored `stopping`: it starts
    no call and no operation any more. Read from the store, so it holds after a restart of the daemon, when `Moves` -
    the gate and the leaving mark - started empty (ADR-631 section 6 step 3). Only the session's own line counts: an
    earlier main session of the same task that is still stopping does not hold back the next one; and a session
    stopping for any other reason (a person's stop, no mark) is not refused."""
    cur = await conn.execute(
        "WITH RECURSIVE line(id, parent_id, state) AS ("
        " SELECT id, parent_id, state FROM runner.session WHERE id = %s"
        " UNION ALL SELECT s.id, s.parent_id, s.state FROM runner.session s JOIN line ON s.id = line.parent_id)"
        " SELECT 1 FROM line JOIN runner.sync_state m ON m.key = "
        + _MARK_OF.format("line.id")
        + " WHERE line.state = 'stopping' LIMIT 1",
        (session_id,),
    )
    return await cur.fetchone() is not None


async def drop_marks(conn: Any, *, moving: bool) -> None:
    """The marks go: all of them when the hub sends no `capacity_move` (`moving` False), else those of sessions that
    are not `stopping` any more (they ended, or are gone from the store)."""
    marks = MARK_PREFIX.replace("_", "\\_") + "%"
    if not moving:
        await conn.execute("DELETE FROM runner.sync_state WHERE key LIKE %s", (marks,))
        return
    await conn.execute(
        "DELETE FROM runner.sync_state m WHERE m.key LIKE %s AND NOT EXISTS (SELECT 1 FROM runner.session s"
        " WHERE s.state = 'stopping' AND m.key = " + _MARK_OF.format("s.id") + ")",
        (marks,),
    )


def moves_of(context: Any) -> Moves:
    """The daemon's registry (created on first use); a context that takes no attribute (None in a bare test) gets a
    fresh one that closes nothing."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Moves):
        return found
    created = Moves()
    if context is not None:
        setattr(context, ATTRIBUTE, created)
    return created
