"""A turn a model rate limit ended is continued by the platform (FIX-02).

Claude Code ends a turn with `StopFailure` when the model API refuses it after Claude Code's own retries; the guest
journals `session.state idle` with `stop_error` (`agent_guest.hook_addons.idle`). Before this, a session then sat
idle until a person wrote again, although the instruction was not done.

- `observe` (the `session.state` observer of this area, `model/session_state.py`), main sessions and subagents:
  * `idle` with a retryable `stop_error` (`RETRYABLE`: `rate_limit`, `overloaded`, `server_error`) records the turn in
    `runner.turn_retry`: due `BACKOFF_S[attempts]` seconds later. A session that already got `MAX_ATTEMPTS`
    continuations since its last normal turn end is left to the person (row removed, logged `retry_exhausted`) - except
    for `rate_limit`: a subscription's five-hour or weekly limit lasts hours or days, far longer than the backoff, so
    such a turn keeps waiting and is tried again every `limits.PROBE_S` - the existing time the runner uses for a
    release it does not know, the same probe as after an unconfirmed streak of `429`s (`model.exhaustion`) - until
    `LIMIT_ATTEMPTS` (about `LIMIT_WAIT_S`, the longest limit of a subscription): the task waits for capacity instead
    of stopping for good. A confirmed used-up access is waited for by the model pause until its release
    (`model.fallback`);
  * `idle` without `stop_error` or with another one (a normal end, an error a retry cannot help) removes the row;
  * `prompt_accepted` of any other prompt than this row's continuation removes the row: a person wrote (or a
    platform continuation of its own took the turn on), so this one does not continue it.
  The task list shows the wait through the model pause: once the access is confirmed used up, the pause reports
  `session_wait` with its release time (`model.pauses.report`). This row reports nothing to the hub: at the hub a
  `wait_until` means the session holds its prompts, and this one does not - a person's prompt is delivered at once.
  A subagent's turn that ended this way stays its instruction's turn (`subagents.session_state` does not end it, and
  the continuation does not bound it, `is_continuation`), so its result is the continued turn's answer. Until that turn
  ended, the parent's next instruction waits like behind any running turn (`subagents.instructions.ahead`) and
  `get_subagent_result` answers `working`; the parent ends the wait with `subagent.stop`. When the retry is given up
  here, the turn is ended (`subagents.instructions.turn_ended`; for a child whose parent runs on another device with
  the end mark the parent's device closes the turn on, `subagents.remote.mark_ended`) and the child fails as before
  (`subagents.turns`).
- `run_once(deliverer)` (from the daemon task `model_fallback`, every `fallback.TICK_S`): every due row whose session
  is still idle (or suspended by the idle timer or a pause: a main session is resumed first) gets the continuation
  `CONTINUATION` with the platform's sender line `speaker.PLATFORM_RETRY` and a stable prompt ID per failure
  (`prompt_id`), recorded first with the person of the interrupted turn (`credentials.acting.turn_actor`,
  `credentials.acting.continuation` with the cause `retry`), so the continued turn keeps that person's GitHub
  connection. Under the deliverer's lock of the session, like every other prompt. A row is dropped when the session
  ended or when a person's prompt waits for it (it starts the next turn anyway). While a credit or model pause holds
  the session (`billing.pause.deferred`) the row stays due: a model pause continues the turn once capacity is back
  (`waiting`: the pause counts it as interrupted, `model.fallback`, and marks the row handed over with its sentence,
  `handed_over`, so the turn is not continued twice); a credit pause records an idle session as not interrupted and
  leaves it suspended, so this row continues it once the credit allows it. A guest that cannot be reached leaves the
  row due for the next run.
- `align(conn, session_id, until)` (`model.fallback`, every run, for a subagent, which is never paused): while the
  session's access is used up its continuation waits until the release `until`, and it follows a release that moves;
  once the access is free again (released earlier, or the operator pool moved the session to another file) it is due
  at its own backoff time again.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, TypeGuard

from psycopg import AsyncConnection

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.model import limits
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import instructions, remote

RETRYABLE = frozenset({"rate_limit", "overloaded", "server_error"})
RATE_LIMIT = "rate_limit"
BACKOFF_S = (60.0, 180.0, 600.0)
MAX_ATTEMPTS = len(BACKOFF_S)
LIMIT_WAIT_S = 8 * 86400.0
"""How long a rate-limited turn waits for capacity at most: a subscription's weekly limit and a day of margin."""
LIMIT_ATTEMPTS = MAX_ATTEMPTS + math.ceil((LIMIT_WAIT_S - sum(BACKOFF_S)) / limits.PROBE_S)
"""Continuations of a rate-limited turn: `BACKOFF_S`, then one every `limits.PROBE_S` for `LIMIT_WAIT_S`."""
CONTINUATION = (
    "The model provider refused the last request for a while (rate limit or overload), so your last turn ended"
    " early. Continue the interrupted work where you stopped."
)
LINE = speaker.check(speaker.PLATFORM_RETRY)
CAUSE = "retry"
"""The cause of its `runner.platform_prompt` row (HOT-28)."""
WAITING = frozenset({"idle", "suspended"})


def prompt_id(session_id: str, failed_at: datetime) -> str:
    """The stable ID of the continuation of one failed turn."""
    seed = hashlib.sha256(f"retry:{session_id}:{failed_at.timestamp()}".encode()).digest()[:10]
    return uuid7(int(failed_at.timestamp() * 1000), seed)


def retryable(error: object) -> TypeGuard[str]:
    """`error` (a `stop_error` of the guest) is one the platform continues after."""
    return isinstance(error, str) and error in RETRYABLE


def backoff(error: str, attempts: int) -> float | None:
    """The wait before the next continuation of a turn that ended with `error` after `attempts` continuations, None
    when the platform gives up (module docstring)."""
    if attempts < MAX_ATTEMPTS:
        return BACKOFF_S[attempts]
    if error == RATE_LIMIT and attempts < LIMIT_ATTEMPTS:
        return limits.PROBE_S
    return None


def _line(env: Any, text: str) -> None:
    env.log(f"runner.model {text}")


async def _row(conn: AsyncConnection[Any], session_id: str) -> tuple[int, datetime, datetime | None] | None:
    cursor = await conn.execute(
        "SELECT attempts, failed_at, continued_at FROM runner.turn_retry WHERE session_id = %s FOR UPDATE",
        (session_id,),
    )
    found = await cursor.fetchone()
    return None if found is None else (int(found[0]), found[1], found[2])


async def waiting(conn: AsyncConnection[Any], session_id: str) -> bool:
    """The session's last turn ended on a retryable model error and its continuation is still due."""
    cursor = await conn.execute(
        "SELECT 1 FROM runner.turn_retry WHERE session_id = %s AND continued_at IS NULL", (session_id,)
    )
    return await cursor.fetchone() is not None


async def is_continuation(conn: AsyncConnection[Any], session_id: str, prompt: object) -> bool:
    """`prompt` is the platform's continuation of the session's failed turn (`prompt_id` of its row)."""
    cursor = await conn.execute("SELECT failed_at FROM runner.turn_retry WHERE session_id = %s", (session_id,))
    found = await cursor.fetchone()
    return found is not None and prompt == prompt_id(session_id, found[0])


async def handed_over(conn: AsyncConnection[Any], session_id: str, at: datetime) -> None:
    """Another continuation of the platform took the turn on (`model.fallback`): the row is no longer due, so the turn
    is never continued twice; that prompt's acceptance removes it (`observe`), a new refusal makes it due again."""
    await conn.execute(
        "UPDATE runner.turn_retry SET continued_at = %s WHERE session_id = %s AND continued_at IS NULL",
        (at, session_id),
    )


async def align(conn: AsyncConnection[Any], session_id: str, until: float | None) -> None:
    """The time of a waiting continuation follows the session's access (module docstring): its own backoff time, or
    `until` (Unix time of the release of the used-up access) when that is later; with `until` None it is back at its
    backoff time, so an access that is free again earlier continues the turn at once."""
    cursor = await conn.execute(
        "SELECT stop_error, attempts, failed_at FROM runner.turn_retry WHERE session_id = %s AND continued_at IS NULL"
        " FOR UPDATE",
        (session_id,),
    )
    found = await cursor.fetchone()
    if found is None:
        return
    delay = backoff(found[0], int(found[1]))
    assert delay is not None  # a waiting row was recorded with a backoff (`observe`)
    due = found[2] + timedelta(seconds=delay)
    if until is not None and until > due.timestamp():
        due = datetime.fromtimestamp(until, UTC)
    await conn.execute("UPDATE runner.turn_retry SET due_at = %s WHERE session_id = %s", (due, session_id))


async def _drop(conn: AsyncConnection[Any], session_id: str) -> None:
    await conn.execute("DELETE FROM runner.turn_retry WHERE session_id = %s", (session_id,))


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    """The `session.state` observer (module docstring)."""
    env = journal.env
    state = body.get("state")
    if state == "prompt_accepted":
        found = await _row(conn, session.id)
        if found is not None and body.get("prompt_id") != prompt_id(session.id, found[1]):
            await _drop(conn, session.id)
        return
    if state != "idle":
        return
    error = body.get("stop_error")
    if not retryable(error):
        await _drop(conn, session.id)
        return
    found = await _row(conn, session.id)
    attempts = 0 if found is None else found[0]
    delay = backoff(error, attempts)
    if delay is None:
        await _drop(conn, session.id)
        if session.depth > 0:
            ended = await instructions.turn_ended(conn, session.id, datetime.fromtimestamp(env.wall(), UTC))
            await remote.mark_ended(env, conn, session, ended)
        _line(env, f"retry_exhausted session_id={session.id} stop_error={error} attempts={attempts}")
        return
    now = datetime.fromtimestamp(env.wall(), UTC)
    await conn.execute(
        "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, attempts, due_at)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET stop_error = EXCLUDED.stop_error,"
        " failed_at = EXCLUDED.failed_at, due_at = EXCLUDED.due_at, continued_at = NULL",
        (session.id, error, now, attempts, now + timedelta(seconds=delay)),
    )
    _line(env, f"retry_scheduled session_id={session.id} stop_error={error} attempt={attempts + 1}")


async def _person_waits(conn: AsyncConnection[Any], session_id: str) -> bool:
    cursor = await conn.execute(
        "SELECT 1 FROM runner.prompt_delivery WHERE session_id = %s AND state = ANY(%s) LIMIT 1",
        (session_id, list(queue.OPEN)),
    )
    return await cursor.fetchone() is not None


async def run_once(deliverer: Any) -> None:
    """Hand over every due continuation (module docstring)."""
    env: SessionEnv = deliverer.env
    now = datetime.fromtimestamp(env.wall(), UTC)
    async with env.transaction() as conn:
        cursor = await conn.execute(
            "SELECT session_id::text FROM runner.turn_retry WHERE continued_at IS NULL AND due_at <= %s"
            " ORDER BY due_at, session_id",
            (now,),
        )
        due = [row[0] for row in await cursor.fetchall()]
    for session_id in due:
        async with deliverer.lock(session_id):
            await _continue(deliverer, session_id)


async def _ready(deliverer: Any, session_id: str) -> tuple[int, datetime] | None:
    """The row's attempts and failure time when its session takes the continuation now (module docstring); None when
    the row was dropped or stays due."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        found = await _row(conn, session_id)
        if found is None or found[2] is not None:
            # handed over meanwhile (this run listed it before another continuation took the turn on, `handed_over`)
            return None
        if session is None or session.state not in WAITING or await _person_waits(conn, session_id):
            await _drop(conn, session_id)
            return None
    if credit.deferred(env, session):
        return None  # a credit or model pause holds the session: the row stays due (module docstring)
    # a subagent is resumed by its own area only (`subagents.turns`)
    if session.state == "suspended" and (session.depth > 0 or await deliverer.resumer.resume(session) != RESUMED):
        return None
    return found[0], found[1]


async def _continue(deliverer: Any, session_id: str) -> None:
    env: SessionEnv = deliverer.env
    found = await _ready(deliverer, session_id)
    if found is None:
        return
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
    row = None if current is None else await vm_running(env, current)
    if row is None:
        return
    attempts, failed_at = found
    continued = prompt_id(session_id, failed_at)
    async with env.transaction() as conn:
        actor = await acting.still_acting(env.context, conn, session_id, await acting.turn_actor(conn, session_id))
        await acting.continuation(conn, session_id=session_id, prompt_id=continued, actor_id=actor, cause=CAUSE)
    try:
        async with await env.client(row) as guest:
            await speaker.register(
                env, guest, vm_id=row.id, session_id=session_id, prompt_id=continued, text=CONTINUATION, line=LINE
            )
    except (GuestError, RunnerError) as exc:
        _line(env, f"retry_failed session_id={session_id} code={exc.code}")
        return
    async with env.transaction() as conn:
        await conn.execute(
            "UPDATE runner.turn_retry SET attempts = %s, continued_at = %s WHERE session_id = %s",
            (attempts + 1, datetime.fromtimestamp(env.wall(), UTC), session_id),
        )
    _line(env, f"retry_continued session_id={session_id} attempt={attempts + 1} actor={'yes' if actor else 'none'}")
