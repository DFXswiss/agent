"""A turn a model rate limit ended is continued by the platform (FIX-02).

Claude Code ends a turn with `StopFailure` when the model API refuses it after Claude Code's own retries; the guest
journals `session.state idle` with `stop_error` (`agent_guest.hook_addons.idle`). Before this, a session then sat
idle until a person wrote again, although the instruction was not done.

- `observe` (the `session.state` observer of this area, `model/session_state.py`), main sessions and subagents:
  * `idle` with a retryable `stop_error` (`RETRYABLE`: `rate_limit`, `overloaded`, `server_error`) records the turn in
    `runner.turn_retry`: due `BACKOFF_S[attempts]` seconds later (the first 10 s since 2026-12-11, 60 s before), and
    never before the provider's `Retry-After` of the turn's refused request (`note`, from the guest's `usage` record
    `retry_after`; only the turn's last refusal counts: a later answered request of the session - status below 400,
    no `Retry-After` - forgets the noted wait, `answered`; otherwise it is kept in memory per daemon until the turn
    ends, then stored as `not_before`). A session that already got
    `MAX_ATTEMPTS`
    continuations since its last normal turn end is left to the person (row removed, logged `retry_exhausted`) - except
    for `rate_limit`: a subscription's five-hour or weekly limit lasts hours or days, far longer than the backoff, so
    such a turn keeps waiting and is tried again every `limits.PROBE_S` - the time after which a release this device
    does not know is tried again - until `LIMIT_ATTEMPTS` (about `LIMIT_WAIT_S`, the longest limit of a
    subscription): the task waits for capacity instead of stopping for good. An access the hub counts as used up is
    waited for by the model pause until the end its order names (`model.fallback`);
  * `idle` with `LOGIN_REFUSED` of a **subagent**: a renewal of a subscription revokes the former access token at once,
    and until the gateway holds the new one, or the hub ordered another access, every request is refused with `401`.
    Its turn is recorded the same way, so it stays its instruction's turn and the next instructions wait instead of
    each being used up by the dead token. The hub orders whether, how often and after which waits it is continued
    (`model_fallback.child_login` of the device state, `policy.child_login`; KONZEPT E-76, ADR-820 section 4): without
    that field the turn is not continued, this device has no schedule of its own. Before the first device state after a
    start the hub's order is not known: the turn is recorded `undecided` and stays open, and `run_once` schedules or
    ends it once that state is there (`_follow_first_state`). Its continuations are counted
    apart from those after the other errors (`login_attempts` beside `attempts`), both until the instruction's turn ends
    normally: neither count starts again when the two kinds of error alternate. The hub also decides the access: it
    gets the `401` as an observation (`model.orders.observed`), and a wait its order names is followed (`align`).
    After the last wait the child fails as before. A **main session** is left to
    `model.revocation`, which holds its prompts until its gateway holds a valid access;
  * `idle` without `stop_error` or with another one (a normal end, an error a retry cannot help) removes the row;
  * `prompt_accepted` of any other prompt than this row's continuation removes the row: a person wrote (or a
    platform continuation of its own took the turn on), so this one does not continue it.
  The task list shows the wait through the hub's own decision: once it counts the access as used up, its order waits
  and it writes `wait_until` itself (ADR-818 section 6). This row is no such wait - a person's prompt is delivered at
  once -, but since 2026-12-11 (FIX-02, owner: a session sat idle after a `429` until someone prompted it, because
  nothing showed that it would go on) its time goes to the hub apart from it (`_report`: the item `session_wait` with
  the cause `model_retry` towards a hub with `model_fallback.api` `REPORT_API`; null once nothing is due any more),
  and the task shows `working/model_retry` with that time. The device reports the time of its schedule; it decides
  nothing new (E-71).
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
  (`prompt_id`), recorded first with the person of the interrupted turn and its typed flag
  (`credentials.acting.continue_turn` with the cause `retry`), so the audit names that person after the continuation
  too; its connections follow the task (KONZEPT E-72, ADR-636). Under the deliverer's lock of the session, like
  every other prompt. A row is dropped when the session
  ended or when a person's prompt waits for it (it starts the next turn anyway). While a credit or model pause holds
  the session (`billing.pause.deferred`) the row stays due: a model pause continues the turn once capacity is back
  (`waiting`: the pause counts it as interrupted, `model.fallback`, and marks the row handed over with its sentence,
  `handed_over`, so the turn is not continued twice); a credit pause records an idle session as not interrupted and
  leaves it suspended, so this row continues it once the credit allows it. A guest that cannot be reached leaves the
  row due for the next run, also while the session it resumed is still `resuming`.
- `align(conn, session_id, until)` (`model.fallback`, every run, for a subagent, which is never paused): while the
  session's access order waits its continuation waits until the end `until` the hub names, and it follows an end
  that moves; once the order waits no more it is due at its own backoff time again.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple, TypeGuard

from psycopg import AsyncConnection

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.model import limits, policy
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import PLATFORM_WAKE, RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import instructions, remote

RETRYABLE = frozenset({"rate_limit", "overloaded", "server_error"})
RATE_LIMIT = "rate_limit"
LOGIN_REFUSED = "authentication_failed"
"""The provider refused the login of the access: a turn of a subagent is continued after it (module docstring)."""
BACKOFF_S = (10.0, 180.0, 600.0)
MAX_ATTEMPTS = len(BACKOFF_S)
LIMIT_WAIT_S = 8 * 86400.0
"""How long a rate-limited turn waits for capacity at most: a subscription's weekly limit and a day of margin."""
LIMIT_ATTEMPTS = MAX_ATTEMPTS + math.ceil((LIMIT_WAIT_S - sum(BACKOFF_S)) / limits.PROBE_S)
"""Continuations of a rate-limited turn: `BACKOFF_S`, then one every `limits.PROBE_S` for `LIMIT_WAIT_S`."""
CONTINUATION = (
    "The model provider refused the last request for a while (rate limit or overload), so your last turn ended"
    " early. Continue the interrupted work where you stopped."
)
LOGIN_CONTINUATION = (
    "The model provider refused the login of the last request, so your last turn ended early. Continue the interrupted"
    " work where you stopped."
)
LINE = speaker.check(speaker.PLATFORM_RETRY)
LOGIN_LINE = speaker.check(speaker.PLATFORM_MODEL_CONTINUATION)
CAUSE = "retry"
"""The cause of its `runner.platform_prompt` row (HOT-28)."""
WAITING = frozenset({"idle", "suspended"})
REPORT_API = 4
"""`model_fallback.api` of a hub that takes the cause `model_retry` of the item `session_wait`."""
REPORT_CAUSE = "model_retry"
PROVIDER_WAITS = "model_provider_waits"
"""The attribute of the session environment (`SessionEnv`, one per daemon) with the provider's earliest time per
session and the order it came under (`note`)."""


def prompt_id(session_id: str, failed_at: datetime) -> str:
    """The stable ID of the continuation of one failed turn."""
    seed = hashlib.sha256(f"retry:{session_id}:{failed_at.timestamp()}".encode()).digest()[:10]
    return uuid7(int(failed_at.timestamp() * 1000), seed)


def retryable(error: object, depth: int = 0) -> TypeGuard[str]:
    """`observe` decides the end of a turn of a session of `depth` that ended with `error` (a `stop_error` of the
    guest): it continues the turn or ends it. A refused login only for a subagent (module docstring)."""
    return isinstance(error, str) and (error in RETRYABLE or (depth > 0 and error == LOGIN_REFUSED))


def backoff(error: str, attempts: int, login: tuple[float, ...] = ()) -> float | None:
    """The wait before the next continuation of a turn that ended with `error` after `attempts` continuations of its
    kind, None when the platform gives up (module docstring). `login`: the hub's waits after a refused login
    (`policy.child_login`)."""
    if error == LOGIN_REFUSED:
        return login[attempts] if attempts < len(login) else None
    if attempts < MAX_ATTEMPTS:
        return BACKOFF_S[attempts]
    if error == RATE_LIMIT and attempts < LIMIT_ATTEMPTS:
        return limits.PROBE_S
    return None


def _line(env: Any, text: str) -> None:
    env.log(f"runner.model {text}")


class Failed(NamedTuple):
    """A row of `runner.turn_retry`: the failed turn and the continuations of its session since the last normal end."""

    stop_error: str
    failed_at: datetime
    continued_at: datetime | None
    attempts: int
    """Continuations after the errors of `RETRYABLE`."""
    login_attempts: int
    """Continuations after a refused login."""
    undecided: bool
    """The hub's schedule was not known when the login was refused (`_follow_first_state`)."""

    def used(self, error: str) -> int:
        """The continuations that count for a turn that ended with `error`."""
        return self.login_attempts if error == LOGIN_REFUSED else self.attempts


async def _row(conn: AsyncConnection[Any], session_id: str) -> Failed | None:
    cursor = await conn.execute(
        "SELECT stop_error, failed_at, continued_at, attempts, login_attempts, undecided FROM runner.turn_retry"
        " WHERE session_id = %s FOR UPDATE",
        (session_id,),
    )
    found = await cursor.fetchone()
    return None if found is None else Failed(*found)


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


def note(env: Any, session_id: str, wait: object, seq: int | None = None) -> None:
    """The provider answered a request of the session with an error and a `Retry-After` of `wait` seconds (the guest's
    `usage` record, `retry_after`; `model.usage`) on the access of the order `seq` the gateway held (None: none known):
    a continuation of the turn it ends is not due before that time after now - as long as the session stays on that
    access (`align`). The wait is the untrusted guest's word: it counts for at most `LIMIT_WAIT_S` (8 days, the
    longest limit of a subscription; the hub bounds its mark the same, `agent_hub.models.limits.LONGEST_WAIT`). Only
    the turn's last refusal counts: a later answered request of the session (status below 400, no `Retry-After`)
    forgets it (`answered`); otherwise it is kept in memory per daemon until the turn's end (`observe`). A restart
    forgets it, and the continuation then follows its own wait alone."""
    if isinstance(wait, int) and not isinstance(wait, bool) and wait >= 0:
        _provider_waits(env)[session_id] = (env.wall() + min(wait, LIMIT_WAIT_S), seq)


def answered(env: Any, session_id: str, status: object, wait: object) -> None:
    """A later request of the session was answered (an HTTP status below 400 without a `Retry-After`): the refusal
    `note` kept did not end the turn - the turn went on - so its time is forgotten and never holds the continuation of
    a later, unrelated failure (review 2 of #903 at db5b3da). A refusal that is the turn's last request keeps it until
    the turn's end (`observe`)."""
    if isinstance(status, int) and not isinstance(status, bool) and status < 400 and wait is None:
        _provider_waits(env).pop(session_id, None)


def _provider_waits(env: Any) -> dict[str, tuple[float, int | None]]:
    found = getattr(env, PROVIDER_WAITS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(env, PROVIDER_WAITS, found)
    return found


async def _report(env: Any, conn: AsyncConnection[Any], session_id: str, due: datetime | None) -> None:
    """Tell the hub when the platform continues the session's turn (`due`; None: no continuation is due any more), as
    the item `session_wait` with the cause `model_retry`, towards a hub that takes it (`REPORT_API`): the task then
    shows that it goes on by itself instead of an idle session that seems to need a person (module docstring)."""
    if not policy.api(env.desired, REPORT_API):
        return
    body = {
        "session_id": session_id,
        "wait_until": None if due is None else records.time_text(due.timestamp()),
        "dfx_choice": False,
        "cause": REPORT_CAUSE,
        "at": env.at(),
    }
    await env.outbox.enqueue(conn, "session_wait", body)


async def handed_over(env: Any, conn: AsyncConnection[Any], session_id: str, at: datetime) -> None:
    """Another continuation of the platform took the turn on (`model.fallback`): the row is no longer due, so the turn
    is never continued twice; that prompt's acceptance removes it (`observe`), a new refusal makes it due again."""
    cursor = await conn.execute(
        "UPDATE runner.turn_retry SET continued_at = %s WHERE session_id = %s AND continued_at IS NULL"
        " RETURNING session_id",
        (at, session_id),
    )
    if await cursor.fetchone() is not None:
        await _report(env, conn, session_id, None)


async def align(
    env: Any, conn: AsyncConnection[Any], session_id: str, until: float | None, seq: int | None = None
) -> None:
    """The time of a waiting continuation follows the session's access order `seq` (module docstring): its own
    backoff time, or `until` (Unix time of the end of the wait the order names) when that is later; with `until` None
    it is back at its backoff time, so an order that waits no more continues the turn at once. Never before the
    provider's `not_before` while the session's order is the one it was observed under; a newer order releases it
    (`_released`): the hub decided after the refusal, so its access or its own wait `until` holds instead. A refusal
    whose order was not known is bound to the first order seen here, so the next newer one releases it. A time that
    moves is reported to the hub (`_report`)."""
    cursor = await conn.execute(
        "SELECT stop_error, CASE WHEN stop_error = %s THEN login_attempts ELSE attempts END, failed_at, not_before,"
        " due_at, not_before_seq FROM runner.turn_retry WHERE session_id = %s AND continued_at IS NULL"
        " AND NOT undecided FOR UPDATE",
        (LOGIN_REFUSED, session_id),
    )
    found = await cursor.fetchone()
    if found is None:
        return
    delay = backoff(found[0], int(found[1]), policy.child_login(env.desired))
    if delay is None:
        return  # the hub orders no such wait any more: the time it ordered when the turn failed stays
    not_before = found[3]
    if not_before is not None and found[5] is None and seq is not None:
        await conn.execute("UPDATE runner.turn_retry SET not_before_seq = %s WHERE session_id = %s", (seq, session_id))
    if not_before is not None and _released(found[5], seq):
        not_before = None
        await conn.execute(
            "UPDATE runner.turn_retry SET not_before = NULL, not_before_seq = NULL WHERE session_id = %s",
            (session_id,),
        )
        _line(env, f"retry_released session_id={session_id} seq={seq}")
    due = _due(found[2], delay, not_before)
    if until is not None and until > due.timestamp():
        due = datetime.fromtimestamp(until, UTC)
    if due == found[4]:
        return
    await conn.execute("UPDATE runner.turn_retry SET due_at = %s WHERE session_id = %s", (due, session_id))
    await _report(env, conn, session_id, due)


def _released(observed_seq: int | None, seq: int | None) -> bool:
    """The provider's time no longer holds: the session's order is newer than the order the refusal came under. The
    same order, an older one (the desired state's entry may lag behind the order a start was given) and a refusal
    whose order is not known yet (`observed_seq` None; `align` binds it to the order it sees) keep it: the session may
    still be on the access that refused it."""
    return observed_seq is not None and seq is not None and seq > observed_seq


def _due(failed_at: datetime, delay: float, not_before: datetime | None) -> datetime:
    """The continuation's own time: its wait after the failure, and never before the provider's `not_before`."""
    due = failed_at + timedelta(seconds=delay)
    return due if not_before is None or not_before <= due else not_before


async def _drop(env: Any, conn: AsyncConnection[Any], session_id: str) -> None:
    cursor = await conn.execute(
        "DELETE FROM runner.turn_retry WHERE session_id = %s RETURNING continued_at", (session_id,)
    )
    found = await cursor.fetchone()
    if found is not None and found[0] is None:  # a continuation was still due: the hub showed its time
        await _report(env, conn, session_id, None)


async def _give_up(env: Any, conn: AsyncConnection[Any], session: LocalSession, error: str, attempts: int) -> None:
    """No (further) continuation: the row goes, and a subagent's instruction ends its turn (module docstring)."""
    await _drop(env, conn, session.id)
    if session.depth > 0:
        ended = await instructions.turn_ended(conn, session.id, datetime.fromtimestamp(env.wall(), UTC))
        await remote.mark_ended(env, conn, session, ended)
    if error == LOGIN_REFUSED and not policy.child_login(env.desired):
        _line(env, f"decision_missing field=model_fallback.child_login session_id={session.id}")
    else:
        _line(env, f"retry_exhausted session_id={session.id} stop_error={error} attempts={attempts}")


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    """The `session.state` observer (module docstring)."""
    env = journal.env
    state = body.get("state")
    if state == "prompt_accepted":
        found = await _row(conn, session.id)
        if found is not None and body.get("prompt_id") != prompt_id(session.id, found.failed_at):
            await _drop(env, conn, session.id)
        return
    if state != "idle":
        return
    provider = _provider_waits(env).pop(session.id, None)  # the turn ended: its provider's time ends with it
    error = body.get("stop_error")
    if not retryable(error, session.depth):
        await _drop(env, conn, session.id)
        return
    found = await _row(conn, session.id)
    attempts = 0 if found is None else found.used(error)
    undecided = error == LOGIN_REFUSED and env.desired is None
    delay = 0.0 if undecided else backoff(error, attempts, policy.child_login(env.desired))
    if delay is None:
        await _give_up(env, conn, session, error, attempts)
        return
    now = datetime.fromtimestamp(env.wall(), UTC)
    not_before = None if provider is None else datetime.fromtimestamp(provider[0], UTC)
    observed_seq = None if provider is None else provider[1]
    due = now if undecided else _due(now, delay, not_before)  # undecided: `run_once` looks at it at once
    # the counts of a row that is there stay as they are (`_continue` raises them)
    await conn.execute(
        "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at, not_before, not_before_seq,"
        " undecided) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET"
        " stop_error = EXCLUDED.stop_error, failed_at = EXCLUDED.failed_at, due_at = EXCLUDED.due_at,"
        " not_before = EXCLUDED.not_before, not_before_seq = EXCLUDED.not_before_seq, continued_at = NULL,"
        " undecided = EXCLUDED.undecided",
        (session.id, error, now, due, not_before, observed_seq, undecided),
    )
    if undecided:
        _line(env, f"retry_undecided session_id={session.id} stop_error={error}")
        return
    await _report(env, conn, session.id, due)
    _line(
        env,
        f"retry_scheduled session_id={session.id} stop_error={error} attempt={attempts + 1}"
        f" due_s={round((due - now).total_seconds())}",
    )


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
            "SELECT session_id::text, undecided FROM runner.turn_retry WHERE continued_at IS NULL AND due_at <= %s"
            " ORDER BY due_at, session_id",
            (now,),
        )
        due = [(row[0], row[1]) for row in await cursor.fetchall()]
    for session_id, undecided in due:
        async with deliverer.lock(session_id):
            if not undecided:
                await _continue(deliverer, session_id)
            elif env.desired is not None:
                await _follow_first_state(env, session_id)


async def _follow_first_state(env: SessionEnv, session_id: str) -> None:
    """The first device state is there: the turn a refused login ended before it is scheduled as the hub orders, or
    ended (module docstring). A continuation already due by then goes with the next run, after `align` put it behind
    the wait its access order may name."""
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        cursor = await conn.execute(
            "SELECT failed_at, login_attempts, not_before FROM runner.turn_retry"
            " WHERE session_id = %s AND undecided AND continued_at IS NULL FOR UPDATE",
            (session_id,),
        )
        found = await cursor.fetchone()
        if found is None:
            return  # decided, dropped or handed over since this run listed it
        if session is None or session.state not in WAITING or await _person_waits(conn, session_id):
            await _drop(env, conn, session_id)
            return
        delay = backoff(LOGIN_REFUSED, found[1], policy.child_login(env.desired))
        if delay is None:
            await _give_up(env, conn, session, LOGIN_REFUSED, found[1])
            return
        due = _due(found[0], delay, found[2])
        await conn.execute(
            "UPDATE runner.turn_retry SET due_at = %s, undecided = false WHERE session_id = %s", (due, session_id)
        )
        await _report(env, conn, session_id, due)
    _line(env, f"retry_scheduled session_id={session_id} stop_error={LOGIN_REFUSED} attempt={found[1] + 1}")


async def _ready(deliverer: Any, session_id: str) -> Failed | None:
    """The row when its session takes the continuation now (module docstring); None when it was dropped or stays
    due."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        found = await _row(conn, session_id)
        if found is None or found.continued_at is not None or found.undecided:
            # changed since this run listed it: another continuation took the turn on (`handed_over`), or a login was
            # refused before the first device state, which the next run follows (`_follow_first_state`)
            return None
        person = await _person_waits(conn, session_id)
        if session is not None and session.depth == 0 and session.state == "resuming" and not person:
            return None  # resumed, its agent not ready yet: the row stays due until the session is `idle` or ended
        if session is None or session.state not in WAITING or person:
            await _drop(env, conn, session_id)
            return None
    if credit.deferred(env, session):
        return None  # a credit or model pause holds the session: the row stays due (module docstring)
    # a subagent is resumed by its own area only (`subagents.turns`); the continuation is a prompt of the platform, so a
    # main session is `idle` once its agent is ready, also when the hand-over that follows fails; a device without room
    # leaves it `suspended` and the row due (`resume.NO_ROOM`)
    if session.state == "suspended" and (
        session.depth > 0 or await deliverer.resumer.wake(session, reason=PLATFORM_WAKE, waits_for_room=True) != RESUMED
    ):
        return None
    return found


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
    login = found.stop_error == LOGIN_REFUSED
    text, line = (LOGIN_CONTINUATION, LOGIN_LINE) if login else (CONTINUATION, LINE)
    continued = prompt_id(session_id, found.failed_at)
    async with env.transaction() as conn:
        actor = await acting.continue_turn(env.context, conn, session_id=session_id, prompt_id=continued, cause=CAUSE)
    try:
        async with await env.client(row) as guest:
            await speaker.register(
                env, guest, vm_id=row.id, session_id=session_id, prompt_id=continued, text=text, line=line
            )
    except (GuestError, RunnerError) as exc:
        _line(env, f"retry_failed session_id={session_id} code={exc.code}")
        return
    async with env.transaction() as conn:
        await conn.execute(
            "UPDATE runner.turn_retry SET attempts = %s, login_attempts = %s, continued_at = %s WHERE session_id = %s",
            (
                found.attempts + (not login),
                found.login_attempts + login,
                datetime.fromtimestamp(env.wall(), UTC),
                session_id,
            ),
        )
        await _report(env, conn, session_id, None)
    attempt = found.used(found.stop_error) + 1
    _line(env, f"retry_continued session_id={session_id} attempt={attempt} actor={'yes' if actor else 'none'}")
