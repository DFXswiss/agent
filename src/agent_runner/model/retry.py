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
    (KONZEPT E-76, ADR-820 section 4): by its one schedule ("A refused sign-in of a subagent" below), a hub that sends
    none by `model_fallback.child_login` of the device state (`policy.child_login`); without either order the turn is
    not continued, this device has no schedule of its own. Before the first device state after a
    start the hub's order is not known: the turn is recorded `undecided` and stays open, and `run_once` schedules or
    ends it once that state is there (`_follow_first_state`). Its continuations are counted
    apart from those after the other errors (`login_attempts` beside `attempts`), both until the instruction's turn ends
    normally: neither count starts again when the two kinds of error alternate. The hub also decides the access: it
    gets the `401` as an observation (`model.orders.observed`), and a wait its order names is followed (`align`).
    After the last wait the child fails as before. A **main session** is left to
    `model.revocation`, which holds its prompts until its gateway holds a valid access;
  * `idle` without `stop_error` or with another one (a normal end, an error a retry cannot help) removes the row;
  * `prompt_accepted` of any other prompt than this row's continuation: a person wrote, or the end of a credit or
    model pause took the turn on (`ANEW`), so the row is removed and a later refusal counts from the start. Any other
    prompt of the platform (a ping, a notice, a wake) hands the row over (`handed_over`) and keeps its count, so a
    refusal of that turn waits on at the place it had reached instead of starting with the shortest wait again. Those
    prompts are not handed to a session whose continuation is due in the first place (`queue.continuation_due`): it
    would be refused like the turn before, so the continuation goes first and they follow it.
  The task list shows the wait through the hub's own decision: once it counts the access as used up, its order waits
  and it writes `wait_until` itself (ADR-818 section 6). This row is no such wait - a person's prompt is delivered at
  once -, but since 2026-12-11 (FIX-02, owner: a session sat idle after a `429` until someone prompted it, because
  nothing showed that it would go on) its time goes to the hub apart from it (`_report`: the item `session_wait` with
  the cause `model_retry` towards a hub with `model_fallback.api` `REPORT_API`; null once nothing is due any more),
  and the task shows `blocked/model_retry` with that time. The device reports the time of its schedule; it decides
  nothing new (E-71).
  A subagent's turn that ended this way stays its instruction's turn (`subagents.session_state` does not end it, and
  the continuation does not bound it, `is_continuation`), so its result is the continued turn's answer. Until that turn
  ended, the parent's next instruction waits like behind any running turn (`subagents.instructions.ahead`) and
  `get_subagent_result` answers `idle` with the cause (`subagents.retries.turn_refused`); the parent ends the wait
  with `subagent.stop`. When the retry is given up here, the turn is ended (`subagents.instructions.turn_ended`; for a
  child whose parent runs on another device with the end mark the parent's device closes the turn on,
  `subagents.remote.mark_ended`) and the child fails as before (`subagents.turns`).
- The hub decides the schedule (ADR-4686): `model_fallback.retry` of the desired state (`policy.continuations`) names
  the wait of each attempt, the seconds the sessions are spread over (`_fraction`, a fixed place per session and
  failure, so a restart and `align` find the same time), how many continuations each error class gets, and the time a
  continued turn must have run to start the counts anew. Each class is judged by its own continuations since another one
  refused the turn (`attempts_before`), a refused login by all of its own (`login_attempts`), and all of them together
  by the largest number of the schedule. The same rows of refusals are bounded by time as well (`within_s`, `Ends`),
  because a provider that names a long wait makes few of them last for days: their ends are stored with the refusal
  that begins them, so a restart moves none. Neither the wait nor the provider's time puts a try behind such an end:
  the last one starts there, and its refusal is given up. The wait the access order names is the hub's own and is
  followed past it. The spread is
  added after the latest of the wait, the provider's `not_before` and the end the order names, so sessions that wait
  for the same moment start apart. Towards a hub that sends none, `BACKOFF_S`, `MAX_ATTEMPTS` and `LIMIT_ATTEMPTS`
  hold as described above, without a spread.
  One answer tells it for every session on an access (`held`): while one continuation after a rate limit waits for its
  answer (`answer`) the others on the same access stay due, a refusal holds them for `refused` more, and one that goes
  on frees them all. A session is held for a refusal at most the longest wait past its own time, and never when a
  person's prompt waits. The hub hears the end of every hold (`report_hold`), so the task goes on naming its wait, and
  the parent of a subagent reads the same time here (`held_until`, `subagents.retries.turn_refused`).
- `run_once(deliverer)` (from the daemon task `model_fallback`, every `fallback.TICK_S`): every due row whose session
  is still idle (or suspended by the idle timer or a pause, or a subagent whose unit would have reached its runtime
  limit while it waits, `subagents.turns`: it is resumed first, `_wake`) gets the continuation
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
  row due for the next run, also while the session it resumed is still `resuming`. So does a subagent whose access was
  withdrawn meanwhile (`_emptied`: a deleted credential, ADR-4686), until a later order's access is in its gateway.
- **A refused sign-in of a subagent** (`LOGIN_REFUSED`) under the hub's schedule (ADR-4686), which then takes the place
  of `child_login`. The three waits of `child_login` last 13 minutes and fit a renewal, while a person signs in again
  after hours. The schedule therefore goes on at its longest wait until its attempts for the class are used up; one that
  names none continues no such turn.
  `align` starts the turn earlier, right after the gateway of the session got another credential (`_login`, the rule of
  `revocation.renewed`), spread over the sessions that waited for the same sign-in. The hub gets no time for it
  (`_timed`): it is a wait for the person who can sign in, whom the hub tells (`agent_hub.models.refused_login`), not
  one that ends by itself. The provider's `not_before` does not hold it either: it says nothing about the sign-in. A
  hub without the schedule is told the time like after a rate limit, and `not_before` holds as it does there.
- `align(conn, session_id, until)` (`model.fallback`, every run, for a subagent, which is never paused): while the
  session's access order waits its continuation waits until the end `until` the hub names, and it follows an end
  that moves; once the order waits no more it is due at its own backoff time again. An order that waits because no
  access exists names no time of a next try, so none is reported (KONZEPT E-106): the hub shows the missing access.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple, TypeGuard
from uuid import UUID

from psycopg import AsyncConnection

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.model import access, limits, ordered, policy, revocation
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import PLATFORM_WAKE, RESUMED, desired_of, vm_running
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
ANEW = frozenset({"credit", "model"})
"""The causes of the platform's prompts that follow the end of a pause: what refused the turn before is over."""
WAITING = frozenset({"idle", "suspended"})
REPORT_API = 4
"""`model_fallback.api` of a hub that takes the cause `model_retry` of the item `session_wait`."""
REPORT_CAUSE = "model_retry"
PROVIDER_WAITS = "model_provider_waits"
"""The attribute of the session environment (`SessionEnv`, one per daemon) with the provider's earliest time per
session and the order it came under (`note`)."""
LOGIN_WAITS = "model_login_waits"
"""The attribute of the session environment with the refused sign-in each subagent waits on (`_LoginWait`)."""
REPORTED = "model_retry_reported"
"""The attribute of the session environment with the time named to the hub per session (`_report`)."""
OWN_TIMES = "model_retry_own_times"
"""The attribute of the session environment with each continuation's own time (`_own_times`)."""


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


def _fraction(session_id: str, failed_at: datetime) -> float:
    """The place of one failed turn in the spread of its wait, from 0 to below 1: the same after a restart."""
    digest = hashlib.sha256(f"spread:{session_id}:{failed_at.timestamp()}".encode()).digest()
    return int.from_bytes(digest[:4]) / 2**32


class Counts(NamedTuple):
    """The continuations of a session since its last turn that ended normally (`runner.turn_retry`)."""

    attempts: int = 0
    """Continuations after the errors of `RETRYABLE`."""
    login_attempts: int = 0
    """Continuations after a refused login."""
    before: int = 0
    """How many of `attempts` came before the newest refusals of their class (`attempts_before`)."""

    def used(self, error: str) -> int:
        """The continuations that count for a turn that ended with `error`."""
        return self.login_attempts if error == LOGIN_REFUSED else self.attempts


class Ends(NamedTuple):
    """Until when the platform goes on after the refusals of a session (`runner.turn_retry`), each end set by the hub's
    bound (`policy.Continuations.within`) with the refusal that begins them; None where no bound is known."""

    chain: datetime | None = None
    """Of all refusals since the last turn that ended normally."""
    own_class: datetime | None = None
    """Of the newest refusals of one class of `RETRYABLE` that no other class interrupted."""
    login: datetime | None = None
    """Of the refused logins since the last turn that ended normally."""

    def of(self, error: str) -> datetime | None:
        """The end that holds for a turn refused with `error`."""
        known = (self.chain, self.login if error == LOGIN_REFUSED else self.own_class)
        return min((end for end in known if end is not None), default=None)


def _wait(
    env: Any, session_id: str, error: str, failed_at: datetime, counts: Counts, *, end: datetime | None
) -> tuple[float, float] | None:
    """The wait after the failure and the session's own part of the spread, both in seconds: `_scheduled`, never behind
    the `end` of these refusals (`Ends.of`); None when the platform gives up, also because that end is reached."""
    wait = _scheduled(env, session_id, error, failed_at, counts)
    if wait is None or end is None:
        return wait
    left = (end - failed_at).total_seconds()
    return (min(wait[0], left), wait[1]) if left > 0 else None


def _scheduled(
    env: Any, session_id: str, error: str, failed_at: datetime, counts: Counts
) -> tuple[float, float] | None:
    """The wait and the spread by the hub's schedule (`policy.continuations`), else `backoff` without a spread; None
    when the platform gives up by number: the one of the class is reached by its own continuations - `attempts` without
    the ones `before` its newest refusals, a refused login's `login_attempts` -, or the largest one by all of them. The
    wait grows with `Counts.used`."""
    given = policy.continuations(env.desired)
    if given is None:
        delay = backoff(error, counts.used(error), policy.child_login(env.desired))
        return None if delay is None else (delay, 0.0)
    own = counts.used(error) - (0 if error == LOGIN_REFUSED else counts.before)
    if own >= given.attempts.get(error, 0) or counts.attempts + counts.login_attempts >= max(given.attempts.values()):
        return None
    after, spread = given.waits[min(counts.used(error), len(given.waits) - 1)]
    return after, round(spread * _fraction(session_id, failed_at), 3)


def _line(env: Any, text: str) -> None:
    env.log(f"runner.model {text}")


class Failed(NamedTuple):
    """A row of `runner.turn_retry`: the failed turn and the continuations of its session since the last normal end."""

    stop_error: str
    failed_at: datetime
    continued_at: datetime | None
    undecided: bool
    """The hub's schedule was not known when the login was refused (`_follow_first_state`)."""
    not_before: datetime | None
    """The provider's earliest time (`note`)."""
    counts: Counts
    ends: Ends


async def _row(conn: AsyncConnection[Any], session_id: str) -> Failed | None:
    cursor = await conn.execute(
        "SELECT stop_error, failed_at, continued_at, undecided, not_before, attempts, login_attempts, attempts_before,"
        " chain_until, class_until, login_until FROM runner.turn_retry WHERE session_id = %s FOR UPDATE",
        (session_id,),
    )
    found = await cursor.fetchone()
    if found is None:
        return None
    stop_error, failed_at, continued_at, undecided, not_before, *kept = found
    return Failed(stop_error, failed_at, continued_at, undecided, not_before, Counts(*kept[:3]), Ends(*kept[3:]))


waiting = queue.continuation_due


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


@dataclass
class _LoginWait:
    """The refused sign-in a subagent waits on, in this daemon's memory."""

    refused: revocation.Refusal
    renewed_at: datetime | None = None
    """When its gateway was first seen with another credential (`_login`)."""


def _stamp(env: Any, session_id: str) -> object:
    """The provisioning the session's gateway holds now, None without one."""
    return None if env.context is None else access.provisions(env.context).stamps.get(session_id)


def _login_waits(env: Any) -> dict[str, _LoginWait]:
    found = getattr(env, LOGIN_WAITS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(env, LOGIN_WAITS, found)
    return found


def _login(env: Any, session_id: str, failed_at: datetime) -> datetime | None:
    """When the gateway of a session whose sign-in was refused at `failed_at` got another credential
    (`revocation.renewed`); None while it still holds the refused one. A restarted daemon no longer knows which one was
    refused, so the first credential it provisions counts once."""
    known = _login_waits(env)
    wait = known.get(session_id)
    if wait is None or wait.refused.paused_at != failed_at:
        wait = known[session_id] = _LoginWait(revocation.Refusal(env.clock(), None, LOGIN_REFUSED, failed_at))
    if wait.renewed_at is not None or env.context is None:
        return wait.renewed_at
    if revocation.renewed(env.context, session_id, wait.refused, _stamp(env, session_id)):
        wait.renewed_at = datetime.fromtimestamp(env.wall(), UTC)
        _line(env, f"retry_login_renewed session_id={session_id}")
    return wait.renewed_at


def _login_due(
    env: Any,
    session_id: str,
    failed_at: datetime,
    wait: tuple[float, float],
    *,
    until: float | None,
    not_before: datetime | None,
) -> datetime:
    """When a turn a refused sign-in ended is continued: at its own `wait` after the refusal, by the hub's schedule
    already at the first wait after the gateway got another credential; not before the end `until` the order names.
    The provider's `not_before` holds only towards a hub without the schedule: a time the provider names for its limits
    says nothing about the sign-in."""
    due = failed_at + timedelta(seconds=wait[0] + wait[1])
    given, renewed_at = policy.continuations(env.desired), _login(env, session_id, failed_at)
    apart = timedelta(0)
    if given is None:
        due = _due(failed_at, wait[0], not_before)  # such a hub orders no spread
    else:
        after, spread = given.waits[0]
        apart = timedelta(seconds=round(spread * _fraction(session_id, failed_at), 3))
        if renewed_at is not None:
            due = min(due, max(renewed_at, failed_at) + timedelta(seconds=after) + apart)
    return due if until is None else max(due, datetime.fromtimestamp(until, UTC) + apart)


def _timed(env: Any, error: str) -> bool:
    """The hub hears the time of the continuation. A hub that sends the schedule shows a refused sign-in as the wait for
    the person who can sign in, so it is told no time for it (module docstring)."""
    return error != LOGIN_REFUSED or policy.continuations(env.desired) is None


async def _report(env: Any, conn: AsyncConnection[Any], session_id: str, due: datetime | None) -> None:
    """Tell the hub when the platform continues the session's turn (`due`; None: no continuation is due any more), as
    the item `session_wait` with the cause `model_retry`, towards a hub that takes it (`REPORT_API`): the task then
    shows that it goes on by itself instead of an idle session that seems to need a person (module docstring)."""
    if due is None:
        _reported(env).pop(session_id, None)
    else:  # kept also towards an older hub, so `align` takes no time that did not move for one it withheld
        _reported(env)[session_id] = due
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


def _reported(env: Any) -> dict[str, datetime | None]:
    """The time this daemon named to the hub last, per session with a continuation (`report_hold`); None while no time
    is known because no access exists (`align`)."""
    found = getattr(env, REPORTED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(env, REPORTED, found)
    return found


def _own_times(env: Any) -> dict[str, tuple[datetime, datetime]]:
    """Per session with a continuation, its failure and the time `align` last found for it without the end of an
    order's wait: where it returns to once the order waits no more, also when the hub orders no such wait by then. A
    restarted daemon does not know it and takes the stored time, so the turn then goes on at the former end at the
    latest."""
    found = getattr(env, OWN_TIMES, None)
    if not isinstance(found, dict):
        found = {}
        setattr(env, OWN_TIMES, found)
    return found


async def handed_over(env: Any, conn: AsyncConnection[Any], session_id: str, at: datetime) -> None:
    """Another prompt of the platform took the turn on (`model.fallback`, `observe`): the row is no longer due, so the
    turn is never continued twice; a normal end of that turn or the acceptance of a continuation after a pause removes
    the row (`observe`), a new refusal makes it due again."""
    cursor = await conn.execute(
        "UPDATE runner.turn_retry SET continued_at = %s WHERE session_id = %s AND continued_at IS NULL"
        " RETURNING session_id",
        (at, session_id),
    )
    if await cursor.fetchone() is not None:
        await _report(env, conn, session_id, None)


async def align(
    env: Any,
    conn: AsyncConnection[Any],
    session_id: str,
    until: float | None,
    seq: int | None = None,
    *,
    missing: bool = False,
) -> None:
    """The time of a waiting continuation follows the session's access order `seq` (module docstring): its own
    backoff time, or `until` (Unix time of the end of the wait the order names) when that is later; with `until` None
    it is back at its backoff time, so an order that waits no more continues the turn at once. Never before the
    provider's `not_before` while the session's order is the one it was observed under; a newer order releases it
    (`_released`): the hub decided after the refusal, so its access or its own wait `until` holds instead. A refusal
    whose order was not known is bound to the first order seen here, so the next newer one releases it. A time that
    moves is reported to the hub (`_report`). An `undecided` turn has no time yet (`_follow_first_state`).

    While the order waits because no access exists (`missing`, `orders.Order.missing`) its end is only the hub's next
    look and no try follows it: the hub is told once that no time is known, and nothing with the renewals of the order.
    The next order that is no such wait names the time again.

    When the hub orders no such continuation any more, the one it ordered when the turn failed keeps its own time
    (`_own_times`) and follows the end `until` like any other; no further one comes after it (`observe`)."""
    cursor = await conn.execute(
        "SELECT stop_error, attempts, failed_at, not_before, due_at, not_before_seq, login_attempts, attempts_before,"
        " chain_until, class_until, login_until FROM runner.turn_retry"
        " WHERE session_id = %s AND continued_at IS NULL AND NOT undecided FOR UPDATE",
        (session_id,),
    )
    found = await cursor.fetchone()
    if found is None:
        return
    error, failed_at = found[0], found[2]
    end = Ends(*found[8:]).of(error)
    wait = _wait(env, session_id, error, failed_at, Counts(found[1], *found[6:8]), end=end)
    if wait is None:  # the hub orders no such wait any more
        own = _own_times(env).get(session_id)
        ordered_at = own[1] if own is not None and own[0] == failed_at else found[4]
        due = ordered_at if until is None else max(ordered_at, datetime.fromtimestamp(until, UTC))
    else:
        not_before = await _provider_time(env, conn, session_id, found[3], observed_seq=found[5], seq=seq)
        ordered_at = _due_under(env, session_id, error, failed_at, wait, until=None, not_before=not_before, end=end)
        due = _due_under(env, session_id, error, failed_at, wait, until=until, not_before=not_before, end=end)
    _own_times(env)[session_id] = (failed_at, ordered_at)
    if due != found[4]:  # the new time is the one named from now on, a hold counted from the former one
        moved = "UPDATE runner.turn_retry SET due_at = %s, held_until = NULL WHERE session_id = %s"
        await conn.execute(moved, (due, session_id))
    if not _timed(env, found[0]):
        return
    named = _reported(env)
    withheld = session_id in named and named[session_id] is None
    if missing:
        if not withheld:
            await _report(env, conn, session_id, None)
            named[session_id] = None
    # a restarted daemon does not know whether it withheld the time, so it names one that is ahead once more
    elif due != found[4] or withheld or (session_id not in named and due.timestamp() > env.wall()):
        await _report(env, conn, session_id, due)


async def _provider_time(
    env: Any,
    conn: AsyncConnection[Any],
    session_id: str,
    not_before: datetime | None,
    *,
    observed_seq: int | None,
    seq: int | None,
) -> datetime | None:
    """The provider's `not_before` as far as it still holds under the order `seq` (`align`); a time whose order was not
    known is bound to this one, and one a newer order released is removed."""
    if not_before is None:
        return None
    if observed_seq is None and seq is not None:
        await conn.execute("UPDATE runner.turn_retry SET not_before_seq = %s WHERE session_id = %s", (seq, session_id))
    if not _released(observed_seq, seq):
        return not_before
    await conn.execute(
        "UPDATE runner.turn_retry SET not_before = NULL, not_before_seq = NULL WHERE session_id = %s", (session_id,)
    )
    _line(env, f"retry_released session_id={session_id} seq={seq}")
    return None


def _due_under(
    env: Any,
    session_id: str,
    error: str,
    failed_at: datetime,
    wait: tuple[float, float],
    *,
    until: float | None,
    not_before: datetime | None,
    end: datetime | None,
) -> datetime:
    """When a turn that ended with `error` is continued: after its own `wait`, not before the provider's `not_before`
    (but at the `end` of these refusals, `_due`) and not before the end `until` the order names; the spread comes after
    the latest of them."""
    if error == LOGIN_REFUSED:
        return _login_due(env, session_id, failed_at, wait, until=until, not_before=not_before)
    due = _due(failed_at, wait[0], not_before, end)
    if until is not None and until > due.timestamp():
        due = datetime.fromtimestamp(until, UTC)
    return due + timedelta(seconds=wait[1])


def _released(observed_seq: int | None, seq: int | None) -> bool:
    """The provider's time no longer holds: the session's order is newer than the order the refusal came under. The
    same order, an older one (the desired state's entry may lag behind the order a start was given) and a refusal
    whose order is not known yet (`observed_seq` None; `align` binds it to the order it sees) keep it: the session may
    still be on the access that refused it."""
    return observed_seq is not None and seq is not None and seq > observed_seq


def _due(failed_at: datetime, delay: float, not_before: datetime | None, end: datetime | None = None) -> datetime:
    """The continuation's own time: its wait after the failure, and never before the provider's `not_before` - but at
    the `end` of these refusals (`Ends.of`) when the provider names a later time: the last try."""
    due = failed_at + timedelta(seconds=delay)
    if not_before is None:
        return due
    return max(due, not_before if end is None else min(not_before, end))


async def _drop(env: Any, conn: AsyncConnection[Any], session_id: str) -> None:
    _login_waits(env).pop(session_id, None)
    _own_times(env).pop(session_id, None)
    cursor = await conn.execute(
        "DELETE FROM runner.turn_retry WHERE session_id = %s RETURNING continued_at", (session_id,)
    )
    found = await cursor.fetchone()
    if found is not None and found[0] is None:  # a continuation was still due: the hub showed its time
        await _report(env, conn, session_id, None)


def _worked(env: Any, continued_at: datetime | None, now: datetime) -> bool:
    """The turn that failed now ran long enough after its continuation to start the count anew
    (`policy.Continuations.worked`); never without the hub's schedule."""
    given = policy.continuations(env.desired)
    return given is not None and continued_at is not None and (now - continued_at).total_seconds() >= given.worked


def _counted(env: Any, found: Failed | None, error: str, now: datetime) -> Counts:
    """The continuations of the row `found` once a turn was refused with `error`: another class than the one before
    begins its own count, and the counts themselves stay as they are (`_continue` raises them)."""
    if found is None or _worked(env, found.continued_at, now):
        return Counts()
    counts = found.counts
    return counts if found.stop_error == error else counts._replace(before=counts.attempts)


def _ends(env: Any, found: Failed | None, error: str, failed_at: datetime) -> Ends:
    """The ends of the refusals once a turn was refused with `error` at `failed_at`, by the rows `_counted` counts: an
    end that is known stays, one that begins now lies the hub's bound ahead. A hub that names no bound sets none."""
    kept = Ends() if found is None or _worked(env, found.continued_at, failed_at) else found.ends
    if found is not None and found.stop_error != error:
        kept = kept._replace(own_class=None)
    given = policy.continuations(env.desired)
    bound = None if given is None else given.within.get(error)
    if given is None or bound is None:
        return kept
    chain = kept.chain or failed_at + timedelta(seconds=max(given.within.values()))
    own = failed_at + timedelta(seconds=bound)
    if error == LOGIN_REFUSED:
        return kept._replace(chain=chain, login=kept.login or own)
    return kept._replace(chain=chain, own_class=kept.own_class or own)


async def _platform_cause(conn: AsyncConnection[Any], session_id: str, prompt: object) -> str | None:
    """The cause of a prompt the platform wrote for the session (`runner.platform_prompt`), None for a person's."""
    try:
        known = UUID(prompt) if isinstance(prompt, str) else None
    except ValueError:
        known = None
    if known is None:
        return None
    cursor = await conn.execute(
        "SELECT cause FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s", (known, session_id)
    )
    found = await cursor.fetchone()
    return None if found is None else str(found[0])


def _login_ordered(env: Any) -> bool:
    """The hub orders continuations after a refused login: by its schedule, a hub that sends none by `child_login`."""
    given = policy.continuations(env.desired)
    return bool(policy.child_login(env.desired)) if given is None else given.attempts.get(LOGIN_REFUSED, 0) > 0


async def _give_up(env: Any, conn: AsyncConnection[Any], session: LocalSession, error: str, attempts: int) -> None:
    """No (further) continuation: the row goes, and a subagent's instruction ends its turn (module docstring)."""
    await _drop(env, conn, session.id)
    if session.depth > 0:
        ended = await instructions.turn_ended(conn, session.id, datetime.fromtimestamp(env.wall(), UTC))
        await remote.mark_ended(env, conn, session, ended)
    if error == LOGIN_REFUSED and not _login_ordered(env):
        _line(env, f"decision_missing field=model_fallback.child_login session_id={session.id}")
    else:
        _line(env, f"retry_exhausted session_id={session.id} stop_error={error} attempts={attempts}")


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    """The `session.state` observer (module docstring)."""
    env = journal.env
    state = body.get("state")
    if state == "prompt_accepted":
        found = await _row(conn, session.id)
        if found is None or body.get("prompt_id") == prompt_id(session.id, found.failed_at):
            return
        cause = await _platform_cause(conn, session.id, body.get("prompt_id"))
        if cause is None or cause in ANEW:
            await _drop(env, conn, session.id)
        else:
            await handed_over(env, conn, session.id, datetime.fromtimestamp(env.wall(), UTC))
        return
    if state != "idle":
        return
    provider = _provider_waits(env).pop(session.id, None)  # the turn ended: its provider's time ends with it
    error = body.get("stop_error")
    if not retryable(error, session.depth):
        await _drop(env, conn, session.id)
        return
    now = datetime.fromtimestamp(env.wall(), UTC)
    before = await _row(conn, session.id)
    counts, ends = _counted(env, before, error, now), _ends(env, before, error, now)
    undecided = error == LOGIN_REFUSED and env.desired is None
    # undecided: due now, so `run_once` looks at it at once
    wait = (0.0, 0.0) if undecided else _wait(env, session.id, error, now, counts, end=ends.of(error))
    if wait is None:
        await _give_up(env, conn, session, error, counts.used(error))
        return
    not_before = None if provider is None else datetime.fromtimestamp(provider[0], UTC)
    observed_seq = None if provider is None else provider[1]
    if error == LOGIN_REFUSED:
        refused = revocation.Refusal(env.clock(), _stamp(env, session.id), LOGIN_REFUSED, now)
        _login_waits(env)[session.id] = _LoginWait(refused)
    # the provider's time is kept, but a refused login follows it only towards a hub without the schedule (`_login_due`)
    holds = None if undecided or not _timed(env, error) else not_before
    due = _due(now, wait[0], holds, ends.of(error)) + timedelta(seconds=wait[1])
    await conn.execute(
        "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at, not_before, not_before_seq,"
        " undecided, attempts, login_attempts, attempts_before, chain_until, class_until, login_until)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET"
        " stop_error = EXCLUDED.stop_error, failed_at = EXCLUDED.failed_at, due_at = EXCLUDED.due_at,"
        " not_before = EXCLUDED.not_before, not_before_seq = EXCLUDED.not_before_seq, continued_at = NULL,"
        " undecided = EXCLUDED.undecided, attempts = EXCLUDED.attempts, login_attempts = EXCLUDED.login_attempts,"
        " attempts_before = EXCLUDED.attempts_before, chain_until = EXCLUDED.chain_until,"
        " class_until = EXCLUDED.class_until, login_until = EXCLUDED.login_until, held_until = NULL",
        (session.id, error, now, due, not_before, observed_seq, undecided, *counts, *ends),
    )
    if undecided:
        _line(env, f"retry_undecided session_id={session.id} stop_error={error}")
        return
    if _timed(env, error):
        await _report(env, conn, session.id, due)
    _line(
        env,
        f"retry_scheduled session_id={session.id} stop_error={error} attempt={counts.used(error) + 1}"
        f" due_s={round((due - now).total_seconds())}",
    )


async def _person_waits(conn: AsyncConnection[Any], session_id: str) -> bool:
    cursor = await conn.execute(
        "SELECT 1 FROM runner.prompt_delivery WHERE session_id = %s AND state = ANY(%s) LIMIT 1",
        (session_id, list(queue.OPEN)),
    )
    return await cursor.fetchone() is not None


async def _access_key(env: Any, session_id: str) -> str | None:
    """The access key the session runs on (`model.fallback.label_of`), None for one without a key."""
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
    if session is None:
        return None
    found = await access.stored_access(env, session)
    return limits.access_key(env, session, None) if found is None else found[1]


async def held(env: Any, session_id: str, key: str | None = None) -> datetime | None:
    """Until when the continuation of a rate-limited session waits for the answer another session on the same access
    gets (module docstring), None when nothing holds it; `key`: the access it is about to run on, by default the one it
    runs on."""
    given = policy.continuations(env.desired)
    if given is None:
        return None
    async with env.transaction() as conn:
        cursor = await conn.execute(
            "SELECT session_id::text, failed_at, due_at, continued_at FROM runner.turn_retry WHERE stop_error = %s",
            (RATE_LIMIT,),
        )
        rows = {row[0]: row[1:] for row in await cursor.fetchall()}
        person = await _person_waits(conn, session_id)
    if session_id not in rows or len(rows) == 1 or person:
        return None
    failed_at, due_at, _continued = rows.pop(session_id)
    key = key or await _access_key(env, session_id)
    others = [row for other, row in rows.items() if key is not None and await _access_key(env, other) == key]
    if not others:
        return None
    now = datetime.fromtimestamp(env.wall(), UTC)
    refused = max(row[0] for row in others)
    newest = max(refused, failed_at)
    started = [row[2] for row in others if row[2] is not None and row[2] > newest]
    if started:  # one that goes on frees the others, each at its own place in the first spread
        apart = given.waits[0][1] * _fraction(session_id, failed_at)
        until = min(started) + timedelta(seconds=given.answer + apart)
        return until if until > now else None
    until = min(refused + timedelta(seconds=given.refused), due_at + timedelta(seconds=given.waits[-1][0]))
    return until if refused > failed_at and until > now else None


async def report_hold(env: Any, session_id: str, until: datetime) -> None:
    """Tell the hub until when a due continuation is held (`held`), once per end: its named time has passed, and without
    a new one the hub would take the turn for one nobody continues (KONZEPT E-106). `due_at` stays, because the longest
    hold counts from it; `held_until` keeps the end beside it for a parent on this device
    (`subagents.retries.turn_refused`). A restarted daemon names the end once more. Nothing is named while no access
    exists (`align`): no try follows the hold then."""
    named = _reported(env)
    if session_id in named and named[session_id] in (None, until):
        return
    async with env.transaction() as conn:
        found = await _row(conn, session_id)
        if found is not None and found.continued_at is None:
            held_row = "UPDATE runner.turn_retry SET held_until = %s WHERE session_id = %s"
            await conn.execute(held_row, (until, session_id))
            await _report(env, conn, session_id, until)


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
        until = await held(env, session_id)
        if until is not None:
            await report_hold(env, session_id, until)
            continue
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
        found = await _row(conn, session_id)
        if found is None or found.continued_at is not None or not found.undecided:
            return  # decided, dropped or handed over since this run listed it
        if session is None or session.state not in WAITING or await _person_waits(conn, session_id):
            await _drop(env, conn, session_id)
            return
        used = found.counts.used(LOGIN_REFUSED)
        ends = _ends(env, found, LOGIN_REFUSED, found.failed_at)
        end = ends.of(LOGIN_REFUSED)
        wait = _wait(env, session_id, LOGIN_REFUSED, found.failed_at, found.counts, end=end)
        if wait is None:
            await _give_up(env, conn, session, LOGIN_REFUSED, used)
            return
        due = _login_due(env, session_id, found.failed_at, wait, until=None, not_before=found.not_before)
        await conn.execute(
            "UPDATE runner.turn_retry SET due_at = %s, undecided = false, chain_until = %s, class_until = %s,"
            " login_until = %s WHERE session_id = %s",
            (due, *ends, session_id),
        )
        if _timed(env, LOGIN_REFUSED):
            await _report(env, conn, session_id, due)
    _line(env, f"retry_scheduled session_id={session_id} stop_error={LOGIN_REFUSED} attempt={used + 1}")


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
        if session is not None and session.state == "resuming" and not person:
            return None  # resumed, its agent not ready yet: the row stays due until the session is `idle` or ended
        if session is None or session.state not in WAITING or person:
            await _drop(env, conn, session_id)
            return None
    if credit.deferred(env, session):
        ready = False  # a credit or model pause holds the session: the row stays due (module docstring)
    elif session.state == "suspended":
        ready = await _wake(deliverer, session) == RESUMED
    else:
        ready = not await _emptied(env, session)  # nothing serves it: due until its gateway holds an access again
    return found if ready else None


async def _emptied(env: Any, session: LocalSession) -> bool:
    """The gateway of a subagent holds nothing, or may hold nothing, since its access was withdrawn while its refused
    turn waits (`gateways._rests`): a request now would be refused by the gateway itself and end the child."""
    if session.depth == 0 or env.context is None:
        return False
    if session.id in access.provisions(env.context).resting:
        return True
    return await access.held(env, session.id) == access.HELD_NONE  # also after a restart of the daemon


async def _wake(deliverer: Any, session: LocalSession) -> str | None:
    """Resume a suspended session for its continuation; every outcome but `RESUMED` leaves the row due. The continuation
    is a prompt of the platform, so the session is `idle` once its agent is ready, also when the hand-over that follows
    fails; a device without room leaves it `suspended` (`resume.NO_ROOM`). A subagent is resumed by its own area
    (`subagents.turns.Turns.wake_child`), and only while its order names an access it does not wait for: a resume
    without one would end it (`ordered.attempt`)."""
    env: SessionEnv = deliverer.env
    if session.depth == 0:
        outcome: str = await deliverer.resumer.wake(session, reason=PLATFORM_WAKE, waits_for_room=True)
        return outcome
    from agent_runner.subagents import controller  # noqa: PLC0415 - import cycle: its observer imports this module

    order, area = ordered.current(env, desired_of(env, session)), controller.existing(env.context)
    if area is None or order is None or order.kind is None or (order.until or 0) > env.wall():
        return None
    return await area.turns.wake_child(session.id, PLATFORM_WAKE, waits_for_room=True)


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
                found.counts.attempts + (not login),
                found.counts.login_attempts + login,
                datetime.fromtimestamp(env.wall(), UTC),
                session_id,
            ),
        )
        await _report(env, conn, session_id, None)
    attempt = found.counts.used(found.stop_error) + 1
    _line(env, f"retry_continued session_id={session_id} attempt={attempt} actor={'yes' if actor else 'none'}")
