"""U-RUN-model retry (FIX-02): a turn Claude Code ended with a retryable `StopFailure` (`rate_limit`, `overloaded`,
`server_error`) is continued by the platform after a backoff - three times, a rate limit for as long as a
subscription's limit lasts -, with the platform's sender line and the person of the interrupted turn, for main
sessions and subagents; a person's prompt, a normal turn end, another error or an ended session leave it alone, a
credit or model pause keeps it due, and a turn another continuation took on is not continued again. Real session
starts against the fake guest over a real store; the deliverer of the prompt area holds the session locks."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.model import limits, ordered, retry
from agent_runner.model import session_state as model_state
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED, RETRY
from agent_runner.registry import ROOT_PACKAGE
from agent_runner.sessions import records
from agent_runner.sessions.extensions import state_observers
from agent_runner.subagents import instructions

from ..sessions.kit import session_id
from .fallback_kit import T0, FKit, fallback_kit, listed, on_file, on_platform, state
from .kit import ALICE, model_env


def run(dsn: str, body: Any) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, None) as found:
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


def at(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def test_the_observer_is_registered() -> None:
    names = [observer.name for observer in state_observers(ROOT_PACKAGE)]
    assert "model.retry" in names
    assert model_state.OBSERVERS[0].handle is retry.observe


def test_a_rate_limited_turn_is_continued_for_its_person_after_the_backoff(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + 60), None)
        assert f"runner.model retry_scheduled session_id={sid} stop_error=rate_limit attempt=1" in found.log()
        await retry.run_once(found.deliverer)  # not due yet
        assert found.guest.texts() == []
        found.wall.now = T0 + 60
        await retry.run_once(found.deliverer)
        continued = retry.prompt_id(sid, at(T0))
        assert found.guest.sent() == [continued]
        assert found.guest.texts() == [retry.CONTINUATION]
        assert found.guest.speakers() == [speaker.PLATFORM_RETRY]
        assert await row(found, sid) == ("rate_limit", 1, at(T0 + 60), at(T0 + 60))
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
    continues the session once it no longer does; the retry reports no wait to the hub (a wait there means the
    session holds its prompts, which a retry does not)."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + 60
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
        found.wall.now = T0 + 60
        async with found.env.pool.connection() as conn:
            await retry.handed_over(conn, sid, at(T0 + 30))
            await retry.handed_over(conn, sid, at(T0 + 50))  # handed over once: the time stays
            assert not await retry.waiting(conn, sid)
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + 60), at(T0 + 30))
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
        found.wall.now = T0 + 60
        async with found.env.pool.connection() as conn:  # the other continuation, after this run listed the row
            await retry.handed_over(conn, sid, at(T0 + 60))
        async with found.deliverer.lock(sid):
            await retry._continue(found.deliverer, sid)
        assert found.guest.texts() == []
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + 60), at(T0 + 60))

    run(store_dsn, body)


def test_a_subagents_turn_is_continued_too_and_ends_when_the_retry_is_given_up(store_dsn: str) -> None:
    """Reviewer subagents failed on the rate limit and had to be started again: a child's turn is continued like a
    main session's, and when the platform gives up the child's instruction turn ends, so the child fails as before
    (`subagents.turns`)."""

    async def body(found: FKit) -> None:
        child = await child_of(found)
        await failed(found, child)
        assert await row(found, child) == ("rate_limit", 0, at(T0 + 60), None)
        found.wall.now = T0 + 60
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


def test_a_suspended_subagent_is_left_to_its_own_area(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        child = await child_of(found, state_="suspended")
        await failed(found, child)
        found.wall.now = T0 + 60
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
            await retry.align(conn, sid, T0 + 3600)  # no row: nothing
        await failed(found, sid)
        async with found.env.pool.connection() as conn:
            assert await retry.waiting(conn, sid)
            assert await retry.is_continuation(conn, sid, retry.prompt_id(sid, at(T0)))
            assert not await retry.is_continuation(conn, sid, "01a21df5-0000-7000-8000-000000000001")
            assert not await retry.is_continuation(conn, sid, None)
            await retry.align(conn, sid, T0 + 3600)
        assert (await row(found, sid) or ())[2] == at(T0 + 3600)
        async with found.env.pool.connection() as conn:
            await retry.align(conn, sid, T0 + 30)  # a release before the backoff: the backoff
        assert (await row(found, sid) or ())[2] == at(T0 + 60)
        async with found.env.pool.connection() as conn:
            await retry.align(conn, sid, T0 + 3600)
            await retry.align(conn, sid, None)  # the access is free again: back to the backoff
        assert (await row(found, sid) or ())[2] == at(T0 + 60)
        found.wall.now = T0 + 60
        await retry.run_once(found.deliverer)
        async with found.env.pool.connection() as conn:
            assert not await retry.waiting(conn, sid)  # continued
            await retry.align(conn, sid, T0 + 7200)  # a continued row is not moved
        assert (await row(found, sid) or ())[2] == at(T0 + 60)

    run(store_dsn, body)


def test_which_errors_are_retried() -> None:
    assert [retry.retryable(error) for error in ("rate_limit", "overloaded", "server_error")] == [True] * 3
    assert [retry.retryable(error) for error in ("unknown", None, 429, ["rate_limit"])] == [False] * 4


@pytest.mark.parametrize("case", ["working", "stopped", "person"])
def test_a_due_retry_is_dropped_when_the_session_moved_on(store_dsn: str, case: str) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + 60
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
        found.wall.now = T0 + 60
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
        found.wall.now = T0 + 60
        # the hub orders a token file this device does not have
        found.set_desired(state(listed(1, on_file("gone", 2))))
        for _run in range(2):
            await retry.run_once(found.deliverer)
            assert (await found.stored(sid)).state == "suspended"
            assert await row(found, sid) == ("rate_limit", 0, at(T0 + 60), None)  # still due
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


def test_an_unreachable_guest_or_vm_leaves_the_retry_due(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = T0 + 60
        found.guest.prompt_errors.append(GuestUnreachable("prompts"))
        await retry.run_once(found.deliverer)
        assert f"runner.model retry_failed session_id={sid} code=guest_unreachable" in found.log()
        assert (await row(found, sid) or ())[1:] == (0, at(T0 + 60), None)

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
        found.wall.now = T0 + 60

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
