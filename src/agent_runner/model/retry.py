"""A turn a model rate limit ended is continued by the platform (FIX-02).

Claude Code ends a turn with `StopFailure` when the model API refuses it after Claude Code's own retries; the guest
journals `session.state idle` with `stop_error` (`agent_guest.hook_addons.idle`). Before this, a session then sat
idle until a person wrote again, although the instruction was not done.

- `observe` (the `session.state` observer of this area, `model/session_state.py`), main sessions and subagents:
  * `idle` with a retryable `stop_error` (`RETRYABLE`: `rate_limit`, `overloaded`, `server_error`) records the turn in
    `runner.turn_retry`: due `BACKOFF_S[attempts]` seconds later. A session that already got `MAX_ATTEMPTS`
    continuations since its last normal turn end is left to the person (row removed, logged `retry_exhausted`) - except
    for `rate_limit`: a subscription's five-hour or weekly limit lasts hours or days, far longer than the backoff, so
    such a turn keeps waiting and is tried again every `LIMIT_BACKOFF_S` until `LIMIT_ATTEMPTS` (about `LIMIT_WAIT_S`,
    the longest limit of a subscription) - the task waits for capacity instead of stopping for good;
  * `idle` without `stop_error` or with another one (a normal end, an error a retry cannot help) removes the row;
  * `prompt_accepted` of any other prompt than this row's continuation removes the row: a person (or, for a subagent,
    its parent) wrote, so the platform does not continue on its own.
  Towards a hub with `model_fallback.api` the wait of a main session is told with the outbox item `session_wait`
  (`model.pauses.report`, `wait_until` = the row's `due_at`), so the task list shows it as waiting for model capacity
  with the expected time; the wait is cleared once the row is continued or removed, unless a model pause
  (`model.pauses`) holds the session and reports its own wait.
  A subagent's turn that ended this way stays its instruction's turn (`subagents.session_state` does not end it, and
  the continuation does not bound it, `is_continuation`), so its result is the continued turn's answer; when the retry
  is given up here, the turn is ended (`subagents.instructions.turn_ended`) and the child fails as before
  (`subagents.turns`).
- `run_once(deliverer)` (from the daemon task `model_fallback`, every `fallback.TICK_S`): every due row whose session
  is still idle (or suspended by the idle timer: a main session is resumed first) gets the continuation `CONTINUATION`
  with the platform's sender line `speaker.PLATFORM_RETRY` and a stable prompt ID per failure (`prompt_id`), recorded
  first with the person of the interrupted turn (`credentials.acting.turn_actor`, `credentials.acting.continuation`
  with the cause `retry`), so the continued turn keeps that person's GitHub connection. Under the deliverer's lock of
  the session, like every other prompt. A row is dropped when the session ended, when a person's prompt waits for it
  (it starts the next turn anyway) or while the organization's credit is used up (`billing.pause.deferred`: that pause
  continues the turn itself). While a model pause holds the session (`model.pauses.held`) the row stays due: the pause
  continues the turn once capacity is back (`waiting`: the pause counts it as interrupted, `model.fallback`), and
  should the pause end without that, this row does. A guest that cannot be reached leaves the row due for the next run.
- `defer(conn, session_id, until)`: a row that is due before `until` (the release time of the session's used-up
  access, `model.fallback`) waits until then.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.model import pauses as model_pauses
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import instructions

RETRYABLE = frozenset({"rate_limit", "overloaded", "server_error"})
RATE_LIMIT = "rate_limit"
BACKOFF_S = (60.0, 180.0, 600.0)
MAX_ATTEMPTS = len(BACKOFF_S)
LIMIT_BACKOFF_S = 1800.0
"""The time between two continuations of a rate-limited turn after `BACKOFF_S`."""
LIMIT_WAIT_S = 8 * 86400.0
"""How long a rate-limited turn waits for capacity at most: a subscription's weekly limit and a day of margin."""
LIMIT_ATTEMPTS = MAX_ATTEMPTS + math.ceil((LIMIT_WAIT_S - sum(BACKOFF_S)) / LIMIT_BACKOFF_S)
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


def backoff(error: str, attempts: int) -> float | None:
    """The wait before the next continuation of a turn that ended with `error` after `attempts` continuations, None
    when the platform gives up (module docstring)."""
    if attempts < MAX_ATTEMPTS:
        return BACKOFF_S[attempts]
    if error == RATE_LIMIT and attempts < LIMIT_ATTEMPTS:
        return LIMIT_BACKOFF_S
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


async def defer(conn: AsyncConnection[Any], session_id: str, until: datetime) -> None:
    """A due continuation waits until `until` (module docstring)."""
    await conn.execute(
        "UPDATE runner.turn_retry SET due_at = %s WHERE session_id = %s AND continued_at IS NULL AND due_at < %s",
        (until, session_id, until),
    )


async def _report(conn: AsyncConnection[Any], env: Any, session: LocalSession, until: datetime | None) -> None:
    """The wait of a main session towards the hub (module docstring); a model pause reports its own."""
    if session.depth > 0 or await model_pauses.get(conn, session.id) is not None:
        return
    await model_pauses.report(conn, env, session.id, None if until is None else until.timestamp(), False)


async def _drop(conn: AsyncConnection[Any], env: Any, session: LocalSession | None, session_id: str) -> None:
    """Remove the row; its wait is cleared at the hub when there was one."""
    cursor = await conn.execute("DELETE FROM runner.turn_retry WHERE session_id = %s RETURNING 1", (session_id,))
    if await cursor.fetchone() is not None and session is not None:
        await _report(conn, env, session, None)


async def _give_up(conn: AsyncConnection[Any], env: Any, session: LocalSession) -> None:
    """Remove the row; a subagent's turn ends with it (module docstring)."""
    await _drop(conn, env, session, session.id)
    if session.depth > 0:
        await instructions.turn_ended(conn, session.id, datetime.fromtimestamp(env.wall(), UTC))


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    """The `session.state` observer (module docstring)."""
    env = journal.env
    state = body.get("state")
    if state == "prompt_accepted":
        found = await _row(conn, session.id)
        if found is not None and body.get("prompt_id") != prompt_id(session.id, found[1]):
            await _drop(conn, env, session, session.id)
        return
    if state != "idle":
        return
    error = body.get("stop_error")
    if not isinstance(error, str) or error not in RETRYABLE:
        await _drop(conn, env, session, session.id)
        return
    found = await _row(conn, session.id)
    attempts = 0 if found is None else found[0]
    delay = backoff(error, attempts)
    if delay is None:
        await _give_up(conn, env, session)
        _line(env, f"retry_exhausted session_id={session.id} stop_error={error} attempts={attempts}")
        return
    now = datetime.fromtimestamp(env.wall(), UTC)
    due = now + timedelta(seconds=delay)
    await conn.execute(
        "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, attempts, due_at)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET stop_error = EXCLUDED.stop_error,"
        " failed_at = EXCLUDED.failed_at, due_at = EXCLUDED.due_at, continued_at = NULL",
        (session.id, error, now, attempts, due),
    )
    await _report(conn, env, session, due)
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
        if found is None:
            return None
        if session is None or session.state not in WAITING or await _person_waits(conn, session_id):
            await _drop(conn, env, session, session_id)
            return None
    if model_pauses.held(env.context, session_id):
        return None  # the model pause continues the turn once capacity is back (module docstring)
    if credit.deferred(env, session):
        async with env.transaction() as conn:
            await _give_up(conn, env, session)
        return None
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
        assert current is not None  # its VM runs: it was found above
        await _report(conn, env, current, None)
    _line(env, f"retry_continued session_id={session_id} attempt={attempts + 1} actor={'yes' if actor else 'none'}")
