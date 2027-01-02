"""U-RUN-model retry (FIX-02): a turn Claude Code ended with a retryable `StopFailure` (`rate_limit`, `overloaded`,
`server_error`) is continued by the platform after a backoff - three times, a rate limit for as long as a
subscription's limit lasts -, with the platform's sender line and the person of the interrupted turn, for main
sessions and subagents; a person's prompt, a normal turn end, another error or an ended session leave it alone, a
credit or model pause keeps it due, and a turn another continuation took on is not continued again. Real session
starts against the fake guest over a real store; the deliverer of the prompt area holds the session locks."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent_hub.models import device_state as hub_state
from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.model import fallback, limits, ordered, policy, retry
from agent_runner.model import session_state as model_state
from agent_runner.orchestrator import gate
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED, RETRY
from agent_runner.registry import ROOT_PACKAGE
from agent_runner.sessions import records
from agent_runner.sessions.extensions import state_observers
from agent_runner.subagents import instructions

from ..sessions.kit import session_id
from .fallback_kit import T0, FKit, fallback_kit, listed, on_entry, on_file, on_platform, state
from .kit import ALICE, model_env


def run(dsn: str, body: Any) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, pooled=False) as found:
            await body(found)

    asyncio.run(main())


async def started(found: FKit, n: int = 1, state_: str = "idle", actor: str | None = ALICE) -> str:
    assert (await found.start(n)).started, found.log()
    sid = session_id(n)
    await found.state(sid, state_)
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET turn_actor = %s, turn_open = false WHERE id = %s", (actor, sid))
    found.guest.calls.clear()
    return sid


async def observe(found: FKit, sid: str, body: dict[str, Any]) -> None:
    journal = SimpleNamespace(env=found.kit.session_env)
    session = await found.stored(sid)
    async with found.env.pool.connection() as conn:
        await retry.observe(journal, conn, session, body)


async def failed(found: FKit, sid: str, error: str | None = "rate_limit") -> None:
    body: dict[str, Any] = {"state": "idle", "at": "2026-11-27T17:02:29.000Z"}
    if error is not None:
        body["stop_error"] = error
    await observe(found, sid, body)


async def row(found: FKit, sid: str) -> tuple[Any, ...] | None:
    rows = await found.env.rows(
        "SELECT stop_error, attempts, due_at, continued_at FROM runner.turn_retry WHERE session_id = %s", sid
    )
    return rows[0] if rows else None


FIRST = retry.BACKOFF_S[0]
"""The first wait: 10 s since 2026-12-11 (60 s before), longer only where the provider's `Retry-After` says so."""


def at(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


LOGIN_WAITS = tuple(float(seconds) for seconds in hub_state.CHILD_LOGIN_BACKOFF_S)
"""The hub's waits after a refused login of a subagent, as it really sends them."""


def orders_login(found: FKit, waits_s: Sequence[int] | None = hub_state.CHILD_LOGIN_BACKOFF_S) -> None:
    """The hub orders the continuations after a refused login after `waits_s`; None: it sends no such schedule."""
    given: dict[str, Any] = {"api": 1}
    if waits_s is not None:
        given["child_login"] = {"backoff_s": list(waits_s)}
    found.set_desired({**dict(found.kit.session_env.desired or {}), "model_fallback": given})


def test_the_observer_is_registered() -> None:
    names = [observer.name for observer in state_observers(ROOT_PACKAGE)]
    assert "model.retry" in names
    assert model_state.OBSERVERS[0].handle is retry.observe


def test_a_rate_limited_turn_is_continued_for_its_person_after_the_backoff(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)
        assert f"runner.model retry_scheduled session_id={sid} stop_error=rate_limit attempt=1" in found.log()
        await retry.run_once(found.deliverer)  # not due yet
        assert found.guest.texts() == []
        found.wall.now = T0 + FIRST
        await retry.run_once(found.deliverer)
        continued = retry.prompt_id(sid, at(T0))
        assert found.guest.sent() == [continued]
        assert found.guest.texts() == [retry.CONTINUATION]
        assert found.guest.speakers() == [speaker.PLATFORM_RETRY]
        assert await row(found, sid) == ("rate_limit", 1, at(T0 + FIRST), at(T0 + FIRST))
        assert f"runner.model retry_continued session_id={sid} attempt=1 actor=yes" in found.log()
        # the continuation acts for alice once the guest accepts it
        recorded = await found.env.rows(
            "SELECT actor_id::text, cause FROM runner.platform_prompt WHERE prompt_id = %s", continued
        )
        assert recorded == [(ALICE, retry.CAUSE)]
        await observe(found, sid, {"state": "prompt_accepted", "prompt_id": continued, "at": "x"})
        assert await row(found, sid) is not None  # its own continuation keeps the row
        await retry.run_once(found.deliverer)  # handed over already: nothing twice
        assert len(found.guest.sent()) == 1

    run(store_dsn, body)


def test_the_backoff_grows_and_ends_after_three_continuations(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found, actor=None)
        expected = []
        for attempt, delay in enumerate(retry.BACKOFF_S):
            await failed(found, sid, "overloaded" if attempt == 1 else "rate_limit")
            found_row = await row(found, sid)
            assert found_row is not None
            assert found_row[1:3] == (attempt, at(found.wall.now + delay))
            found.wall.now += delay
            await retry.run_once(found.deliverer)
            expected.append(retry.CONTINUATION)
            assert found.guest.texts() == expected
        assert f"runner.model retry_continued session_id={sid} attempt=3 actor=none" in found.log()
        await failed(found, sid, "server_error")
        assert await row(found, sid) is None
        assert f"runner.model retry_exhausted session_id={sid} stop_error=server_error attempts=3" in found.log()

    run(store_dsn, body)


@pytest.mark.parametrize(
    "event",
    [
        {"state": "idle", "at": "x"},  # a normal end of the turn
        {"state": "idle", "stop_error": "invalid_request", "at": "x"},  # a retry cannot help
        {"state": "idle", "stop_error": "unknown", "at": "x"},
        {"state": "prompt_accepted", "prompt_id": "01a21df5-0000-7000-8000-000000000001", "at": "x"},  # a person
    ],
)
def test_a_normal_end_another_error_or_a_person_drops_the_retry(store_dsn: str, event: dict[str, Any]) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        await observe(found, sid, event)
        assert await row(found, sid) is None
        await observe(found, sid, {"state": "prompt_accepted", "prompt_id": "x", "at": "x"})  # no row: nothing
        assert await row(found, sid) is None

    run(store_dsn, body)


def test_other_states_are_left_alone(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        await observe(found, sid, {"state": "working", "at": "x"})
        assert await row(found, sid) is not None

    run(store_dsn, body)


async def child_of(found: FKit, n: int = 2, state_: str = "idle") -> str:
    child = await started(found, n, state_=state_)
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET depth = 1 WHERE id = %s", (child,))
    return child


async def waits(found: FKit) -> list[tuple[str, str | None]]:
    return [(body["session_id"], body["wait_until"]) for body in await found.kit.of_kind("session_wait")]


def test_a_rate_limited_turn_keeps_waiting_for_capacity_beyond_the_backoff(store_dsn: str) -> None:
    """A subscription's five-hour or weekly limit outlasts the three continuations of the backoff (about 14 minutes):
    before the fix the third refusal left the task idle for good. A rate limit is tried again every
    `limits.PROBE_S` until `LIMIT_ATTEMPTS`; another retryable error still ends after three."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        for _attempt, delay in enumerate(retry.BACKOFF_S):
            await failed(found, sid)
            found.wall.now += delay
            await retry.run_once(found.deliverer)
        await failed(found, sid)  # the fourth refusal: the limit still holds
        assert (await row(found, sid) or ())[1:3] == (3, at(found.wall.now + limits.PROBE_S))
        assert "retry_exhausted" not in found.log()
        found.wall.now += limits.PROBE_S
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION] * 4
        assert f"runner.model retry_continued session_id={sid} attempt=4 actor=yes" in found.log()
        # the longest wait ends: the platform gives up
        async with found.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.turn_retry SET attempts = %s WHERE session_id = %s", (retry.LIMIT_ATTEMPTS, sid)
            )
        await failed(found, sid)
        assert await row(found, sid) is None
        assert f"retry_exhausted session_id={sid} stop_error=rate_limit attempts={retry.LIMIT_ATTEMPTS}" in found.log()

    run(store_dsn, body)


def test_the_backoff_of_each_error() -> None:
    # the first wait is 10 s (owner 2026-12-10: 60 s left a rate-limited session idle for a minute and more)
    assert retry.BACKOFF_S == (10.0, 180.0, 600.0)
    assert [retry.backoff("rate_limit", n) for n in range(4)] == [*retry.BACKOFF_S, limits.PROBE_S]
    assert retry.backoff("rate_limit", retry.LIMIT_ATTEMPTS - 1) == limits.PROBE_S
    assert retry.backoff("rate_limit", retry.LIMIT_ATTEMPTS) is None
    assert retry.backoff("overloaded", retry.MAX_ATTEMPTS) is None
    total = sum(retry.BACKOFF_S) + (retry.LIMIT_ATTEMPTS - retry.MAX_ATTEMPTS) * limits.PROBE_S
    assert retry.LIMIT_WAIT_S <= total < retry.LIMIT_WAIT_S + limits.PROBE_S


def test_a_credit_or_model_pause_keeps_the_retry_due_and_it_continues_the_session_afterwards(
    store_dsn: str, monkeypatch: Any
) -> None:
    """Before the fix a pause dropped the row ("that pause continues the turn itself"), but a credit or model pause of
    an idle session leaves it suspended: the turn was never continued. The row stays due while the pause holds and
    continues the session once it no longer does; the retry reports no model-quota wait to the hub (a wait there means
    the session holds its prompts, which a retry does not; its own time, cause `model_retry`, goes only to a hub with
    `model_fallback.api` 4, and this one has 1)."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        held = [True]
        monkeypatch.setattr(credit, "deferred", lambda _env, _session: held[0])
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []
        assert (await row(found, sid) or ())[3] is None  # still due
        held[0] = False
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]
        assert await waits(found) == []

    run(store_dsn, body)


def test_a_turn_another_continuation_took_on_is_not_continued_again(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        async with found.env.pool.connection() as conn:
            await retry.handed_over(found.kit.session_env, conn, sid, at(T0 + 30))
            await retry.handed_over(found.kit.session_env, conn, sid, at(T0 + 50))  # handed over once: the time stays
            assert not await retry.waiting(conn, sid)
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), at(T0 + 30))
        await failed(found, sid)  # that turn was refused as well: due again
        assert (await row(found, sid) or ())[3] is None

    run(store_dsn, body)


def test_a_row_handed_over_after_this_run_listed_it_is_not_continued(store_dsn: str) -> None:
    """Review 1 of head 21a1605: the run lists the due row, then waits for the session's lock while another
    continuation (model pause, renewal, credit) takes the turn on and marks the row handed over; under the lock the
    row is read again and nothing is handed over a second time."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        async with found.env.pool.connection() as conn:  # the other continuation, after this run listed the row
            await retry.handed_over(found.kit.session_env, conn, sid, at(T0 + FIRST))
        async with found.deliverer.lock(sid):
            await retry._continue(found.deliverer, sid)
        assert found.guest.texts() == []
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), at(T0 + FIRST))

    run(store_dsn, body)


def test_a_subagents_turn_is_continued_too_and_ends_when_the_retry_is_given_up(store_dsn: str) -> None:
    """Reviewer subagents failed on the rate limit and had to be started again: a child's turn is continued like a
    main session's, and when the platform gives up the child's instruction turn ends, so the child fails as before
    (`subagents.turns`)."""

    async def body(found: FKit) -> None:
        child = await child_of(found)
        await failed(found, child)
        assert await row(found, child) == ("rate_limit", 0, at(T0 + FIRST), None)
        found.wall.now = T0 + FIRST
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]
        await found.state(child, "idle")
        async with found.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.turn_retry SET attempts = %s WHERE session_id = %s", (retry.LIMIT_ATTEMPTS, child)
            )
        ended: list[str] = []

        async def turn_ended(_conn: Any, child_id: str, _at: datetime) -> None:
            ended.append(child_id)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(instructions, "turn_ended", turn_ended)
            await failed(found, child)
            assert ended == [child]
            # a main session's give-up ends no instruction
            sid = await started(found, 3)
            async with found.env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.turn_retry SET attempts = %s WHERE session_id = %s", (retry.MAX_ATTEMPTS, sid)
                )
            await failed(found, sid, "server_error")
            assert ended == [child]
        assert await row(found, child) is None

    run(store_dsn, body)


def test_a_subagent_whose_login_was_refused_is_continued_on_the_ordered_access(store_dsn: str) -> None:
    """A renewal revokes the former token at once. The subagent's turn is continued after short waits; while the hub's
    order waits it follows that wait, and it goes on once an order names an access that works."""

    async def body(found: FKit) -> None:
        orders_login(found)
        child = await child_of(found)
        await failed(found, child, retry.LOGIN_REFUSED)
        first = LOGIN_WAITS[0]
        assert await row(found, child) == (retry.LOGIN_REFUSED, 0, at(T0 + first), None)
        session = await found.stored(child)
        waits_until = {"until": records.time_text(T0 + 3600), "dfx_choice": False}
        hub_orders(found, listed(2, on_entry("b", seq=2, wait=waits_until)))
        assert await fallback.check(found.deliverer, session) is False
        assert (await row(found, child) or ())[2] == at(T0 + 3600)
        hub_orders(found, listed(2, on_entry("b", seq=3)))
        assert await fallback.check(found.deliverer, session) is False
        assert (await row(found, child) or ())[2] == at(T0 + first)
        found.wall.now = T0 + first
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]
        assert found.guest.speakers() == [speaker.PLATFORM_MODEL_CONTINUATION]

    run(store_dsn, body)


async def counts(found: FKit, sid: str) -> tuple[int, int] | None:
    """The continuations after the other errors and after a refused login."""
    rows = await found.env.rows("SELECT attempts, login_attempts FROM runner.turn_retry WHERE session_id = %s", sid)
    return (rows[0][0], rows[0][1]) if rows else None


def ends_of(patch: pytest.MonkeyPatch) -> list[str]:
    """The sessions whose instruction's turn the retry ends from now on, one entry per end."""
    ended: list[str] = []

    async def turn_ended(_conn: Any, child_id: str, _at: datetime) -> None:
        ended.append(child_id)

    patch.setattr(instructions, "turn_ended", turn_ended)
    return ended


def test_a_refused_login_has_a_count_of_its_own_and_ends(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        orders_login(found)
        child = await child_of(found)
        await failed(found, child)
        async with found.env.pool.connection() as conn:  # a rate limit that was waited for a day
            await conn.execute("UPDATE runner.turn_retry SET attempts = 96 WHERE session_id = %s", (child,))
        for attempt, delay in enumerate(LOGIN_WAITS):
            await failed(found, child, retry.LOGIN_REFUSED)
            assert (await row(found, child) or ())[2] == at(found.wall.now + delay)
            assert await counts(found, child) == (96, attempt)
            found.wall.now += delay
            await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION] * len(LOGIN_WAITS)
        assert ended == []
        await failed(found, child, retry.LOGIN_REFUSED)
        assert ended == [child]
        assert await row(found, child) is None

    run(store_dsn, body)


@pytest.mark.parametrize("first", [retry.LOGIN_REFUSED, "server_error"])
def test_errors_that_alternate_use_up_both_counts_and_end_the_turn_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """Review 2 of #4729: with one count, each change between a refused login and a server error started it again at 0
    and the turn never came to an end."""

    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        orders_login(found)
        child = await child_of(found)
        errors = [first, "server_error" if first == retry.LOGIN_REFUSED else retry.LOGIN_REFUSED]
        for turn in range(len(LOGIN_WAITS) + retry.MAX_ATTEMPTS):
            error = errors[turn % 2]
            waits_of = LOGIN_WAITS if error == retry.LOGIN_REFUSED else retry.BACKOFF_S
            await failed(found, child, error)
            assert (await row(found, child) or ())[2] == at(found.wall.now + waits_of[turn // 2])
            found.wall.now += waits_of[turn // 2]
            await retry.run_once(found.deliverer)
        assert await counts(found, child) == (retry.MAX_ATTEMPTS, len(LOGIN_WAITS))
        assert len(found.guest.sent()) == len(LOGIN_WAITS) + retry.MAX_ATTEMPTS
        assert ended == []
        await failed(found, child, first)
        assert ended == [child]
        assert await row(found, child) is None

    run(store_dsn, body)


def test_a_turn_that_ends_normally_gives_both_counts_back(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        orders_login(found)
        child = await child_of(found)
        await failed(found, child, retry.LOGIN_REFUSED)
        found.wall.now += LOGIN_WAITS[0]
        await retry.run_once(found.deliverer)
        assert await counts(found, child) == (0, 1)
        await failed(found, child, None)
        await failed(found, child, retry.LOGIN_REFUSED)
        assert await counts(found, child) == (0, 0)

    run(store_dsn, body)


def test_the_hub_orders_how_often_a_refused_login_is_continued(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-76: the device carries the hub's schedule out, whatever it says, and has none of its own."""

    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        orders_login(found, [42])
        child = await child_of(found)
        await failed(found, child, retry.LOGIN_REFUSED)
        assert (await row(found, child) or ())[2] == at(T0 + 42)
        # the hub stops ordering it while the continuation waits: the time it ordered stays
        orders_login(found, None)
        async with found.env.pool.connection() as conn:
            await retry.align(found.kit.session_env, conn, child, None)
        assert (await row(found, child) or ())[2] == at(T0 + 42)
        found.wall.now = T0 + 42
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]
        assert ended == []
        orders_login(found, [42])
        await failed(found, child, retry.LOGIN_REFUSED)
        assert ended == [child]

    run(store_dsn, body)


@pytest.mark.parametrize("waited_before", [False, True])
def test_a_continuation_the_hub_orders_no_more_still_waits_for_its_access(store_dsn: str, waited_before: bool) -> None:
    """Review 2 of #4843: once the hub sent no schedule any more, a continuation that was due ran in the middle of the
    wait its access order named. It follows that wait and its moves, and has its own time again when the wait is over,
    also when the order waited already before the schedule went."""

    async def body(found: FKit) -> None:
        orders_login(found, [42])
        child = await child_of(found)
        await failed(found, child, retry.LOGIN_REFUSED)
        env = found.kit.session_env

        async def due(until: float | None) -> datetime:
            async with found.env.pool.connection() as conn:
                await retry.align(env, conn, child, until)
            due_at: datetime = (await row(found, child) or ())[2]
            return due_at

        if waited_before:
            assert await due(T0 + 3600) == at(T0 + 3600)
        orders_login(found, None)
        assert await due(T0 + 3600) == at(T0 + 3600)
        found.wall.now = T0 + 42
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []  # the access still waits
        assert await due(T0 + 1800) == at(T0 + 1800)  # the end moves
        assert await due(T0 + 5) == at(T0 + 42)  # an end before its own time changes nothing
        assert await due(T0 + 7200) == at(T0 + 7200)
        assert await due(None) == at(T0 + 42)  # the order waits no more
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]

    run(store_dsn, body)


def test_a_restarted_daemon_keeps_a_continuation_the_hub_orders_no_more_behind_the_wait(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        orders_login(found, [42])
        child = await child_of(found)
        await failed(found, child, retry.LOGIN_REFUSED)
        env = found.kit.session_env
        async with found.env.pool.connection() as conn:
            await retry.align(env, conn, child, T0 + 3600)
        setattr(env, retry.OWN_TIMES, None)  # the memory of the daemon is gone
        orders_login(found, None)
        async with found.env.pool.connection() as conn:
            await retry.align(env, conn, child, None)
        assert (await row(found, child) or ())[2] == at(T0 + 3600)
        found.wall.now = T0 + 3600
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]

    run(store_dsn, body)


def test_the_own_time_of_an_earlier_failure_never_holds_a_later_one(store_dsn: str) -> None:
    """The turn is refused again and the hub stops ordering it before the next look at the access order."""

    async def body(found: FKit) -> None:
        orders_login(found, [42, 42])
        child = await child_of(found)
        await failed(found, child, retry.LOGIN_REFUSED)
        env = found.kit.session_env
        async with found.env.pool.connection() as conn:
            await retry.align(env, conn, child, None)
        found.wall.now = T0 + 42
        await retry.run_once(found.deliverer)
        found.wall.now = T0 + 50
        await failed(found, child, retry.LOGIN_REFUSED)
        orders_login(found, None)
        async with found.env.pool.connection() as conn:
            await retry.align(env, conn, child, None)
        assert (await row(found, child) or ())[2] == at(T0 + 92)

    run(store_dsn, body)


def test_without_the_hubs_schedule_a_refused_login_ends_the_turn_at_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        orders_login(found, None)
        child = await child_of(found)
        await failed(found, child, retry.LOGIN_REFUSED)
        assert ended == [child]
        assert await row(found, child) is None
        await failed(found, child, "server_error")  # its schedule needs no order
        assert (await row(found, child) or ())[2] == at(T0 + FIRST)

    run(store_dsn, body)


async def refused_before_the_first_state(found: FKit) -> str:
    """A subagent whose refused login is read from the journal before the first device state after a restart."""
    child = await child_of(found)
    found.kit.session_env.desired = None
    await failed(found, child, retry.LOGIN_REFUSED)
    await retry.run_once(found.deliverer)  # nothing is decided without the hub, however long it is away
    found.wall.now += 5
    await retry.run_once(found.deliverer)
    async with found.env.pool.connection() as conn:
        await retry.align(found.kit.session_env, conn, child, T0 + 3600)
        assert await retry.waiting(conn, child)
    assert (await row(found, child) or ())[2:] == (at(T0), None)
    assert found.guest.texts() == []
    return child


def test_a_login_refused_before_the_first_device_state_waits_for_the_hubs_schedule(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4843: the journals are read before the first device state after a restart, and the missing state
    was taken for a hub without a schedule, so the subagent failed although the hub orders its continuation."""

    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        child = await refused_before_the_first_state(found)
        orders_login(found)
        await retry.run_once(found.deliverer)
        assert await row(found, child) == (retry.LOGIN_REFUSED, 0, at(T0 + LOGIN_WAITS[0]), None)
        assert ended == []
        found.wall.now = T0 + LOGIN_WAITS[0]
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]
        assert await counts(found, child) == (0, 1)

    run(store_dsn, body)


def test_a_login_refused_before_the_first_device_state_ends_once_without_a_schedule(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        child = await refused_before_the_first_state(found)
        assert ended == []
        orders_login(found, None)
        await retry.run_once(found.deliverer)
        await retry.run_once(found.deliverer)
        assert ended == [child]
        assert await row(found, child) is None
        assert f"runner.model decision_missing field=model_fallback.child_login session_id={child}" in found.log()

    run(store_dsn, body)


def test_an_undecided_turn_keeps_its_count_and_no_run_continues_it_undecided(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        child = await refused_before_the_first_state(found)
        async with found.env.pool.connection() as conn:  # one continuation went before the restart
            await conn.execute("UPDATE runner.turn_retry SET login_attempts = 1 WHERE session_id = %s", (child,))
        # a run that listed the row before it became undecided
        await retry._continue(found.deliverer, child)
        assert found.guest.texts() == []
        assert await counts(found, child) == (0, 1)
        orders_login(found)
        await retry.run_once(found.deliverer)
        assert (await row(found, child) or ())[2] == at(T0 + LOGIN_WAITS[1])
        assert ended == []

    run(store_dsn, body)


@pytest.mark.parametrize("observed", [4, None])
def test_an_undecided_turn_keeps_the_providers_time_until_a_newer_order(store_dsn: str, observed: int | None) -> None:
    """The provider's `Retry-After` outlasts the first device state: it holds the continuation the hub's schedule gives
    until an order newer than the refusal's, or than the first one seen after an unknown one, releases it."""

    async def body(found: FKit) -> None:
        child = await child_of(found)
        env = found.kit.session_env
        env.desired = None
        retry.note(env, child, 7200, observed)
        await failed(found, child, retry.LOGIN_REFUSED)
        orders_login(found)
        await retry.run_once(found.deliverer)
        assert (await row(found, child) or ())[2] == at(T0 + 7200)
        for seq, due in ((4, 7200), (5, LOGIN_WAITS[0])):
            async with found.env.pool.connection() as conn:
                await retry.align(env, conn, child, None, seq)
            assert (await row(found, child) or ())[2] == at(T0 + due)

    run(store_dsn, body)


@pytest.mark.parametrize("person", [False, True])
def test_an_undecided_turn_whose_session_moved_on_is_dropped(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, person: bool
) -> None:
    """The session stopped, or a prompt of a person waits and starts its next turn anyway."""

    async def body(found: FKit) -> None:
        ended = ends_of(monkeypatch)
        child = await refused_before_the_first_state(found)
        if person:
            async with found.env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'pending')",
                    ("01a21df5-0000-7000-8000-0000000000aa", child),
                )
        else:
            await found.state(child, "stopped")
        orders_login(found)
        await retry.run_once(found.deliverer)
        assert await row(found, child) is None
        assert ended == []
        await retry._follow_first_state(found.deliverer.env, child)  # no row: nothing
        assert ended == []

    run(store_dsn, body)


@pytest.mark.parametrize("given", [[], [10] * 10, [3601], [-1], [True], [1.5], ["10"], None, 10])
def test_a_schedule_the_contract_does_not_allow_is_none(given: object) -> None:
    assert policy.child_login({"model_fallback": {"api": 5, "child_login": {"backoff_s": given}}}) == ()


def test_the_schedule_of_the_device_state() -> None:
    assert policy.child_login({"model_fallback": hub_state.fallback()}) == LOGIN_WAITS
    for without in (None, {}, {"model_fallback": 1}, {"model_fallback": {"api": 5}}):
        assert policy.child_login(without) == ()
    assert policy.child_login({"model_fallback": {"api": 5, "child_login": 1}}) == ()


def test_a_main_session_whose_login_was_refused_is_left_to_the_revocation(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid, retry.LOGIN_REFUSED)
        assert await row(found, sid) is None

    run(store_dsn, body)


def test_a_suspended_subagent_is_left_to_its_own_area(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        child = await child_of(found, state_="suspended")
        await failed(found, child)
        found.wall.now = T0 + FIRST
        resume = AsyncMock(return_value=RESUMED)
        monkeypatch.setattr(found.deliverer.resumer, "resume", resume)
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []
        assert resume.await_count == 0
        assert (await row(found, child) or ())[3] is None  # still due

    run(store_dsn, body)


def test_the_continuation_align_and_waiting_helpers(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        async with found.env.pool.connection() as conn:
            assert not await retry.waiting(conn, sid)
            assert not await retry.is_continuation(conn, sid, retry.prompt_id(sid, at(T0)))
            await retry.align(found.kit.session_env, conn, sid, T0 + 3600)  # no row: nothing
        await failed(found, sid)
        async with found.env.pool.connection() as conn:
            assert await retry.waiting(conn, sid)
            assert await retry.is_continuation(conn, sid, retry.prompt_id(sid, at(T0)))
            assert not await retry.is_continuation(conn, sid, "01a21df5-0000-7000-8000-000000000001")
            assert not await retry.is_continuation(conn, sid, None)
            await retry.align(found.kit.session_env, conn, sid, T0 + 3600)
        assert (await row(found, sid) or ())[2] == at(T0 + 3600)
        async with found.env.pool.connection() as conn:
            await retry.align(found.kit.session_env, conn, sid, T0 + 5)  # a release before the backoff: the backoff
        assert (await row(found, sid) or ())[2] == at(T0 + FIRST)
        async with found.env.pool.connection() as conn:
            await retry.align(found.kit.session_env, conn, sid, T0 + 3600)
            await retry.align(found.kit.session_env, conn, sid, None)  # the access is free again: back to the backoff
        assert (await row(found, sid) or ())[2] == at(T0 + FIRST)
        found.wall.now = T0 + FIRST
        await retry.run_once(found.deliverer)
        async with found.env.pool.connection() as conn:
            assert not await retry.waiting(conn, sid)  # continued
            await retry.align(found.kit.session_env, conn, sid, T0 + 7200)  # a continued row is not moved
        assert (await row(found, sid) or ())[2] == at(T0 + FIRST)

    run(store_dsn, body)


def test_which_errors_are_retried() -> None:
    assert [retry.retryable(error) for error in ("rate_limit", "overloaded", "server_error")] == [True] * 3
    assert [retry.retryable(error) for error in ("unknown", None, 429, ["rate_limit"])] == [False] * 4
    assert [retry.retryable(retry.LOGIN_REFUSED, depth) for depth in (0, 1, 2)] == [False, True, True]
    assert not retry.retryable("billing_error", 1)


@pytest.mark.parametrize("case", ["working", "stopped", "person"])
def test_a_due_retry_is_dropped_when_the_session_moved_on(store_dsn: str, case: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        if case in ("working", "stopped"):
            await found.state(sid, case)
        else:
            async with found.env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'pending')",
                    ("01a21df5-0000-7000-8000-0000000000aa", sid),
                )
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []
        assert await row(found, sid) is None

    run(store_dsn, body)


def test_a_suspended_session_is_resumed_first(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found, state_="suspended")
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        resume = AsyncMock(return_value=RETRY)
        monkeypatch.setattr(found.deliverer.resumer, "resume", resume)
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []
        assert (await row(found, sid) or ())[3] is None  # still due
        resume.return_value = RESUMED
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]
        assert resume.await_count == 2

    run(store_dsn, body)


def test_a_continuation_waits_while_the_orchestrators_tools_are_not_back(store_dsn: str, monkeypatch: Any) -> None:
    """`orchestrator.gate`: a session resumed for the continuation is `resuming` without it, then idle and held; the row
    stays due throughout and the continuation goes once."""

    async def body(found: FKit) -> None:
        sid = await started(found, state_="resuming")
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        passed = AsyncMock(side_effect=RunnerError(gate.RESTORING))
        monkeypatch.setattr(gate, "passed", passed)
        await retry.run_once(found.deliverer)
        assert passed.await_count == 0
        await found.state(sid, "idle")
        await retry.run_once(found.deliverer)
        assert f"retry_failed session_id={sid} code={gate.RESTORING}" in found.log()
        assert found.guest.texts() == []
        assert (await row(found, sid) or ())[1:] == (0, at(T0 + FIRST), None)
        passed.side_effect = lambda _env, _sid, _vm, _prompt, line, **_limit: line
        await retry.run_once(found.deliverer)
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]

    run(store_dsn, body)


def test_a_resume_that_waits_for_the_hubs_next_order_is_tried_again(store_dsn: str, monkeypatch: Any) -> None:
    """ADR-818 section 5, through the real resume: the runner's own check refuses the order of a suspended session
    whose turn is due for its continuation, so the resume answers `retry` (`order_pending`). The session must be
    `suspended` again afterwards: this step resumes suspended sessions only and drops the retry of any other state.
    Red before: the session stayed `resuming`, the next run dropped its retry and nothing continued the turn."""
    monkeypatch.setattr(ordered, "NEXT_S", 90.0)  # the daemon's time for the hub's next order (the suites run with 0)

    async def body(found: FKit) -> None:
        found.kit.session_env.clock = lambda: 5000.0
        sid = await started(found, state_="suspended")
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        # the hub orders a token file this device does not have
        found.set_desired(state(listed(1, on_file("gone", 2))))
        for _run in range(2):
            await retry.run_once(found.deliverer)
            assert (await found.stored(sid)).state == "suspended"
            assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)  # still due
        assert found.log().count(f"resume_deferred session_id={sid} reason=order_pending") == 2
        assert await found.kit.of_kind("access_refused") == [{"session_id": sid, "seq": 2, "reason": "missing"}]
        assert (found.guest.texts(), found.guest.names().count("create_session")) == ([], 0)
        assert sid in found.deliverer.resumer.unsent
        # the hub's next order arrives with the next device state: the run resumes the session and continues its turn
        found.set_desired(state(listed(1, on_platform(3))))
        await retry.run_once(found.deliverer)
        assert (await found.stored(sid)).state == "resuming"
        assert found.guest.texts() == [retry.CONTINUATION]
        assert (await row(found, sid) or ())[1] == 1

    run(store_dsn, body)


def test_a_continuation_whose_device_has_no_room_is_reported_and_not_held(store_dsn: str) -> None:
    """The device has no room for the named VM (`capacity_exhausted`): the session fails with that fact and no later run
    tries it again here (rule E-110); where it goes on is the hub's decision."""

    async def body(found: FKit) -> None:
        sid = await started(found, state_="suspended")
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        found.set_desired(state(listed(1, on_platform(2))))
        found.kit.vms.error = RunnerError("capacity_exhausted", "memory")
        await retry.run_once(found.deliverer)
        assert (await found.stored(sid)).state == "failed"
        assert (await found.kit.transitions(sid))[-1] == ("failed", "capacity_exhausted")
        calls = len(found.kit.vms.calls)
        found.kit.vms.error = None  # room again
        await retry.run_once(found.deliverer)
        assert (found.guest.texts(), len(found.kit.vms.calls)) == ([], calls)

    run(store_dsn, body)


@pytest.mark.parametrize("person", [False, True])
def test_a_continuation_that_failed_after_the_resume_is_handed_once_the_session_is_idle(
    store_dsn: str, person: bool
) -> None:
    """The session was resumed for the continuation and its hand-over failed: the next run keeps the row due while the
    session is `resuming`, and the continuation follows once the resumed agent is ready (the resume carries
    `platform_wake`). A person's prompt still drops the row. Red before: that run dropped it, nothing continued the
    turn, and the session stayed `resuming` until the hub's watchdog."""

    async def body(found: FKit) -> None:
        sid = await started(found, state_="suspended")
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        found.set_desired(state(listed(1, on_platform(2))))  # the order the real resume provisions
        found.guest.prompt_errors.append(GuestUnreachable("prompts"))
        await retry.run_once(found.deliverer)
        stored = await found.stored(sid)
        assert (stored.state, stored.resume_reason) == ("resuming", records.PLATFORM_WAKE)
        if person:
            async with found.env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'pending')",
                    ("01a21df5-0000-7000-8000-0000000000aa", sid),
                )
        tried = len(found.guest.texts())
        await retry.run_once(found.deliverer)
        assert len(found.guest.texts()) == tried  # nothing is handed to a session whose agent is not ready
        if person:
            assert await row(found, sid) is None
            return
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)
        await found.state(sid, "idle")
        await retry.run_once(found.deliverer)
        assert found.guest.texts()[tried:] == [retry.CONTINUATION]
        assert (await row(found, sid) or ())[1] == 1

    run(store_dsn, body)


def test_an_unreachable_guest_or_vm_leaves_the_retry_due(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + FIRST
        found.guest.prompt_errors.append(GuestUnreachable("prompts"))
        await retry.run_once(found.deliverer)
        assert f"runner.model retry_failed session_id={sid} code=guest_unreachable" in found.log()
        assert (await row(found, sid) or ())[1:] == (0, at(T0 + FIRST), None)

        async def no_vm(_env: Any, _session: Any) -> None:
            return None

        monkeypatch.setattr(retry, "vm_running", no_vm)
        await retry.run_once(found.deliverer)
        assert (await row(found, sid) or ())[3] is None
        monkeypatch.undo()
        await retry.run_once(found.deliverer)
        assert (await row(found, sid) or ())[1] == 1
        await retry._continue(found.deliverer, "01a21df5-0000-7000-8000-0000000000bb")  # no row: nothing

    run(store_dsn, body)


def test_continuation_ids_are_stable_per_failure() -> None:
    first = retry.prompt_id(session_id(1), at(T0))
    assert first == retry.prompt_id(session_id(1), at(T0))
    assert first != retry.prompt_id(session_id(1), at(T0 + 1))
    assert first != retry.prompt_id(session_id(2), at(T0))
    assert speaker.check(speaker.PLATFORM_RETRY) == retry.LINE


def test_a_vanished_session_drops_its_retry(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + FIRST

        async def gone(_conn: Any, _sid: str, **_kw: Any) -> None:
            return None

        monkeypatch.setattr(records, "get", gone)
        await retry.run_once(found.deliverer)
        monkeypatch.undo()
        assert await row(found, sid) is None
        assert found.guest.texts() == []
        async with found.env.pool.connection() as conn:
            assert await acting.turn_actor(conn, sid) == ALICE  # nothing was handed over for it
        assert await found.env.rows("SELECT 1 FROM runner.platform_prompt WHERE session_id = %s", sid) == []

    run(store_dsn, body)


def hub_reads_retries(found: FKit, api: int = retry.REPORT_API) -> None:
    found.set_desired({**dict(found.kit.session_env.desired or {}), "model_fallback": {"api": api}})


def shown(seconds: float | None) -> str | None:
    return None if seconds is None else records.time_text(seconds)


def test_the_providers_retry_after_sets_the_wait_and_the_hub_shows_it(store_dsn: str) -> None:
    """Owner, 2026-12-10: a session ended its turn with "API Error: Request rejected (429) · This request would exceed
    your account's rate limit" and sat idle until someone prompted it. The continuation was due 60 s later, but nothing
    showed it, so the session looked stuck. Now the first wait follows the provider's `Retry-After` (at least
    `BACKOFF_S[0]`, 10 s), and the hub learns when the turn goes on and when nothing is due any more."""

    async def body(found: FKit) -> None:
        hub_reads_retries(found)
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 37)
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + 37), None)
        assert await waits(found) == [(sid, shown(T0 + 37))]
        assert f"retry_scheduled session_id={sid} stop_error=rate_limit attempt=1 due_s=37" in found.log()
        found.wall.now = T0 + FIRST
        await retry.run_once(found.deliverer)  # the provider's time has not come
        assert found.guest.texts() == []
        found.wall.now = T0 + 37
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]
        assert await waits(found) == [(sid, shown(T0 + 37)), (sid, None)]
        # the provider's time ended with that turn: the next refusal without one waits its own backoff
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 1, at(T0 + 37 + retry.BACKOFF_S[1]), None)

    run(store_dsn, body)


def test_a_provider_time_shorter_than_the_first_wait_keeps_the_first_wait(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 3)
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)
        assert await waits(found) == []  # an older hub hears nothing

    run(store_dsn, body)


@pytest.mark.parametrize("wait", [None, True, -1, "37", 1.5])
def test_only_whole_seconds_of_the_provider_count(store_dsn: str, wait: object) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        retry.note(found.kit.session_env, sid, wait)
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)

    run(store_dsn, body)


def test_a_provider_time_of_a_turn_that_ended_well_is_forgotten(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 600)
        await observe(found, sid, {"state": "idle", "at": "x"})  # Claude Code's own retry got through
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)

    run(store_dsn, body)


def test_the_access_order_never_moves_the_continuation_before_the_providers_time(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_reads_retries(found)
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 37)
        await failed(found, sid)
        env = found.kit.session_env
        async with found.env.pool.connection() as conn:
            await retry.align(env, conn, sid, T0 + 3600)  # the order waits longer
            await retry.align(env, conn, sid, T0 + 3600)  # the same time again: no second report
        assert (await row(found, sid) or ())[2] == at(T0 + 3600)
        async with found.env.pool.connection() as conn:
            await retry.align(env, conn, sid, None)  # the order waits no more: the provider's time, not the backoff
        assert (await row(found, sid) or ())[2] == at(T0 + 37)
        assert await waits(found) == [(sid, shown(T0 + 37)), (sid, shown(T0 + 3600)), (sid, shown(T0 + 37))]

    run(store_dsn, body)


def test_a_platform_prompt_that_hits_the_rate_limit_again_is_continued_as_well(store_dsn: str) -> None:
    """The wake of a finished subagent (a prompt of the platform, not of a person) takes the turn on before the
    continuation is due, and its own turn ends on the rate limit again: that turn is continued as well, and the hub
    sees the continuation end and the new one start - nothing waits for a person."""

    async def body(found: FKit) -> None:
        hub_reads_retries(found)
        sid = await started(found)
        await failed(found, sid)
        wake = "01a21df5-0000-7000-8000-0000000000aa"
        await observe(found, sid, {"state": "prompt_accepted", "prompt_id": wake, "at": "x"})
        assert await row(found, sid) is None
        found.wall.now = T0 + 5
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + 5 + FIRST), None)
        found.wall.now = T0 + 5 + FIRST
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]
        assert found.guest.sent() == [retry.prompt_id(sid, at(T0 + 5))]
        assert await waits(found) == [
            (sid, shown(T0 + FIRST)),
            (sid, None),
            (sid, shown(T0 + 5 + FIRST)),
            (sid, None),
        ]

    run(store_dsn, body)


def test_the_hub_hears_when_a_continuation_is_no_longer_due(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_reads_retries(found)
        sid = await started(found)
        env = found.kit.session_env
        await failed(found, sid)
        async with found.env.pool.connection() as conn:
            await retry.handed_over(env, conn, sid, at(T0 + 1))  # another continuation took the turn on
            await retry.handed_over(env, conn, sid, at(T0 + 2))  # once only
        await observe(found, sid, {"state": "idle", "at": "x"})  # that turn ended well: the row goes, nothing due
        await failed(found, sid)
        await observe(found, sid, {"state": "idle", "stop_error": "invalid_request", "at": "x"})
        assert await waits(found) == [(sid, shown(T0 + FIRST)), (sid, None), (sid, shown(T0 + FIRST)), (sid, None)]

    run(store_dsn, body)


def hub_orders(found: FKit, *entries: Any) -> None:
    """The device state lists `entries` with their access orders, from a hub that takes the retry's report."""
    desired = state(*entries)
    desired["model_fallback"] = {**hub_state.fallback(), "api": retry.REPORT_API}
    found.set_desired(desired)


def test_a_move_in_place_to_another_access_releases_the_providers_time(store_dsn: str) -> None:
    """Review 2 of #903: the provider's `Retry-After` holds for the access the refusal came from. The hub moves the
    main session to another subscription in place (a newer order of the same kind, no wait): the continuation is due
    at its own time on the new access at once, not when the old access's wait ends, and the hub hears the new time."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        env = found.kit.session_env
        retry.note(env, sid, 7200, 1)
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + 7200), None)
        async with found.env.pool.connection() as conn:  # the session runs on an entry of the pool
            await conn.execute("UPDATE runner.session SET model_access = 'subscription' WHERE id = %s", (sid,))
        session = await found.stored(sid)
        # the order the refusal came under: the provider's time holds
        hub_orders(found, listed(1, on_entry("a", seq=1)))
        assert await fallback.check(found.deliverer, session) is False
        assert (await row(found, sid) or ())[2] == at(T0 + 7200)
        assert await waits(found) == []
        # the hub moves the session to another file in place: due at its own time again, reported
        hub_orders(found, listed(1, on_entry("b", seq=2)))
        assert await fallback.check(found.deliverer, session) is False
        assert (await row(found, sid) or ())[2] == at(T0 + FIRST)
        assert f"runner.model retry_released session_id={sid} seq=2" in found.log()
        assert await waits(found) == [(sid, shown(T0 + FIRST))]
        found.wall.now = T0 + 900
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]

    run(store_dsn, body)


@pytest.mark.parametrize("child", [False, True])
def test_a_suspended_session_moved_to_another_access_drops_the_providers_time(store_dsn: str, child: bool) -> None:
    """ADR-818, amendment of 2026-12-31: a session suspended (by the idle timer) while its turn waits for the time the
    provider named follows its order like a running one. Red before: only `working` and `idle` sessions were aligned, so
    it kept the four hours of the used-up subscription after the hub had moved it to a free one."""

    async def body(found: FKit) -> None:
        sid = await child_of(found) if child else await started(found)
        number = 2 if child else 1
        retry.note(found.kit.session_env, sid, 14400, 1)
        await failed(found, sid)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_access = 'subscription' WHERE id = %s", (sid,))
        await found.state(sid, "suspended")
        due = at(T0 + 14400)
        # the order of the refusal and no order at all keep the provider's time
        hub_orders(found, listed(number, on_entry("a", seq=1)))
        await fallback.run_once(found.deliverer)
        hub_orders(found)
        await fallback.run_once(found.deliverer)
        assert (await row(found, sid) or ())[2] == due
        assert "retry_released" not in found.log()
        # a newer order that waits: a subagent waits until that order's end, a main session would only wait again
        waits_until = {"until": records.time_text(T0 + 3600), "dfx_choice": False}
        hub_orders(found, listed(number, on_entry("a", seq=2, wait=waits_until)))
        await fallback.run_once(found.deliverer)
        assert (await row(found, sid) or ())[2] == (at(T0 + 3600) if child else due)
        # the hub moves it to a free one: due at its own time, and the hub hears the time drop
        hub_orders(found, listed(number, on_entry("b", seq=3)))
        await fallback.run_once(found.deliverer)
        assert (await row(found, sid) or ())[2] == at(T0 + FIRST)
        assert f"runner.model retry_released session_id={sid} seq={2 if child else 3}" in found.log()
        assert (await waits(found))[-1] == (sid, shown(T0 + FIRST))
        assert "model_fallback_failed" not in found.log()

    run(store_dsn, body)


def test_a_subagent_follows_a_newer_order_and_the_wait_it_names(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        child = await child_of(found)
        env = found.kit.session_env
        retry.note(env, child, 7200, 1)
        await failed(found, child)
        session = await found.stored(child)
        # a newer order that waits: the hub's own, earlier end holds instead of the provider's time
        waits_until = {"until": records.time_text(T0 + 3600), "dfx_choice": False}
        hub_orders(found, listed(2, on_entry("b", seq=2, wait=waits_until)))
        assert await fallback.check(found.deliverer, session) is False
        assert (await row(found, child) or ())[2] == at(T0 + 3600)
        # the order waits no more: the session is on the other access, due at its own time
        hub_orders(found, listed(2, on_entry("b", seq=3)))
        assert await fallback.check(found.deliverer, session) is False
        assert (await row(found, child) or ())[2] == at(T0 + FIRST)
        found.wall.now = T0 + FIRST
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]

    run(store_dsn, body)


def test_which_orders_release_the_providers_time() -> None:
    assert retry._released(1, 2) is True
    assert retry._released(None, 2) is False  # the order of the refusal is not known yet: the wait holds
    assert retry._released(2, 2) is False  # the same order
    assert retry._released(3, 2) is False  # an older order (an entry that lags behind)
    assert retry._released(1, None) is False  # no order


def test_a_refusal_of_an_unknown_order_is_released_by_the_next_newer_one(store_dsn: str) -> None:
    """The first order seen after such a refusal keeps the provider's time, also when it is seen again; the hub's next
    order ends it. Red before: the wait could never be released, so the turn stayed held for hours on a free access."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 7200, None)
        await failed(found, sid)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_access = 'subscription' WHERE id = %s", (sid,))
        session = await found.stored(sid)
        for name, seq, due in (("a", 4, 7200), ("a", 4, 7200), ("b", 5, FIRST)):
            hub_orders(found, listed(1, on_entry(name, seq=seq)))
            assert await fallback.check(found.deliverer, session) is False
            assert (await row(found, sid) or ())[2] == at(T0 + due)
        assert f"runner.model retry_released session_id={sid} seq=5" in found.log()

    run(store_dsn, body)


@pytest.mark.parametrize(("observed", "listed_seq"), [(None, 1), (None, 2), (1, 1), (3, 2)])
def test_an_unknown_the_same_or_an_older_order_keeps_the_providers_time(
    store_dsn: str, observed: int | None, listed_seq: int
) -> None:
    """Review 1 of #903 at 330b9ae: a refusal whose order is not known (the gateway held none, e.g. after a daemon
    restart) released the provider's wait for any order - also the one the session still runs on, so the turn was
    continued after 10 s on the used-up access. Only an order newer than the one it is bound to releases it."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 7200, observed)
        await failed(found, sid)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_access = 'subscription' WHERE id = %s", (sid,))
        session = await found.stored(sid)
        hub_orders(found, listed(1, on_entry("a", seq=listed_seq)))
        assert await fallback.check(found.deliverer, session) is False
        assert (await row(found, sid) or ())[2] == at(T0 + 7200)
        assert "retry_released" not in found.log()

    run(store_dsn, body)


def test_the_providers_wait_counts_for_at_most_the_longest_limit(store_dsn: str) -> None:
    """Review 2 of #903 at fc2f21b: the wait is the untrusted guest's word, so it holds the continuation for at most
    `LIMIT_WAIT_S` (8 days, the longest limit of a subscription; the hub bounds its mark the same)."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 999_999_999, 1)
        await failed(found, sid)
        assert retry.LIMIT_WAIT_S == 8 * 86400
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + retry.LIMIT_WAIT_S), None)

    run(store_dsn, body)


def test_a_refusal_the_turn_went_on_after_holds_no_later_failure(store_dsn: str) -> None:
    """Review 2 of #903 at db5b3da: refused with an hour's `Retry-After`, then answered (the turn went on), then the
    turn ends on another retryable error: no provider's time holds that continuation. A refusal that is the turn's
    last request still holds it (`test_the_providers_retry_after_sets_the_wait_and_the_hub_shows_it`)."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        env = found.kit.session_env
        retry.note(env, sid, 3600, 1)
        retry.answered(env, sid, 200, None)
        await failed(found, sid, "overloaded")
        assert await row(found, sid) == ("overloaded", 0, at(T0 + FIRST), None)

    run(store_dsn, body)
