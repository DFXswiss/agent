"""U-RUN-model retry (ADR-4686): the runner continues a refused turn by the schedule the hub sends
(`model_fallback.retry`): its waits, its spread, its counts and the time after which a continued turn starts the count
anew. A hub that sends none, or one this runner cannot read, leaves the runner's own schedule. The refusals of the named
subagents of 2026-12-31 are rebuilt with their recorded times."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from typing import Any

import pytest

from agent_runner.model import policy, retry

from ..sessions.kit import session_id
from .fallback_kit import T0, FKit
from .test_retry import at, child_of, failed, observe, row, run, shown, started, waits

RETRY: dict[str, Any] = {
    "waits": [
        {"after_s": 10, "spread_s": 60},
        {"after_s": 180, "spread_s": 180},
        {"after_s": 600, "spread_s": 600},
        {"after_s": 900, "spread_s": 900},
    ],
    "attempts": {"rate_limit": 515, "overloaded": 67, "server_error": 67},
    "worked_s": 900,
}
"""The schedule of the hub (`agent_hub.models.refusals.body`, pinned in `tests/platform/hub/device/test_state.py`)."""


def hub_sends(found: FKit, schedule: Any, api: int = policy.CONTINUATIONS_API) -> None:
    desired = dict(found.kit.session_env.desired or {})
    found.set_desired({**desired, "model_fallback": {"api": api, "retry": schedule}})


def due(sid: str, failed_at: float, attempt: int) -> Any:
    """The time the schedule gives the session for its refusal of `failed_at`."""
    step = RETRY["waits"][min(attempt, 3)]
    spread = round(step["spread_s"] * retry._fraction(sid, at(failed_at)), 3)
    return at(failed_at) + timedelta(seconds=step["after_s"]) + timedelta(seconds=spread)


async def exhausted(found: FKit, sid: str, attempts: int) -> None:
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.turn_retry SET attempts = %s WHERE session_id = %s", (attempts, sid))


def test_the_waits_grow_by_the_hubs_schedule_and_the_last_one_repeats(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await started(found)
        for attempt in range(6):
            now = found.wall.now
            await failed(found, sid, "overloaded")
            expected = due(sid, now, attempt)
            assert await row(found, sid) == ("overloaded", attempt, expected, None)
            assert (await waits(found))[-1] == (sid, shown(expected.timestamp()))
            found.wall.now = expected.timestamp()
            await retry.run_once(found.deliverer)
            assert len(found.guest.texts()) == attempt + 1
            found.wall.now += 5  # refused again at once: the same chain

    run(store_dsn, body)


@pytest.mark.parametrize("error", ["rate_limit", "overloaded", "server_error"])
@pytest.mark.parametrize("child", [False, True])
def test_each_error_ends_after_the_hubs_count(store_dsn: str, error: str, child: bool) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await child_of(found) if child else await started(found)
        await failed(found, sid, error)
        await exhausted(found, sid, RETRY["attempts"][error] - 1)
        await failed(found, sid, error)
        assert await row(found, sid) is not None  # the last one
        await exhausted(found, sid, RETRY["attempts"][error])
        await failed(found, sid, error)
        assert await row(found, sid) is None
        assert f"retry_exhausted session_id={sid} stop_error={error}" in found.log()

    run(store_dsn, body)


@pytest.mark.parametrize(("worked", "attempt"), [(899, 1), (900, 0)])
def test_a_continued_turn_that_worked_long_starts_the_count_anew(store_dsn: str, worked: int, attempt: int) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await started(found)
        await failed(found, sid)
        found.wall.now = due(sid, T0, 0).timestamp()
        await retry.run_once(found.deliverer)
        found.wall.now += worked
        now = found.wall.now
        await failed(found, sid)
        assert (await row(found, sid) or ())[1:3] == (attempt, due(sid, now, attempt))

    run(store_dsn, body)


def test_sessions_that_wait_for_the_same_moment_start_apart(store_dsn: str) -> None:
    """The end the order names, and the provider's own time, are the same for all sessions of an account: the spread
    is added after them, the same after every look and so after a restart."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        until = T0 + 3600
        starts = []
        for n in (1, 3):
            sid = await started(found, n)
            await failed(found, sid)
            for _look in range(2):
                async with found.env.pool.connection() as conn:
                    await retry.align(found.kit.session_env, conn, sid, until)
            spread = round(60 * retry._fraction(sid, at(T0)), 3)
            assert (await row(found, sid) or ())[2] == at(until) + timedelta(seconds=spread)
            starts.append((await row(found, sid) or ())[2])
        assert starts[0] != starts[1]
        noted = await started(found, 4)
        retry.note(found.kit.session_env, noted, 7200)
        await failed(found, noted)
        spread = round(60 * retry._fraction(noted, at(T0)), 3)
        assert (await row(found, noted) or ())[2] == at(T0 + 7200) + timedelta(seconds=spread)

    run(store_dsn, body)


def test_the_places_of_many_sessions_fill_the_spread() -> None:
    places = [retry._fraction(session_id(n), at(T0)) for n in range(1, 401)]
    assert all(0 <= place < 1 for place in places)
    assert {int(place * 10) for place in places} == set(range(10))
    assert places == [retry._fraction(session_id(n), at(T0)) for n in range(1, 401)]
    assert retry._fraction(session_id(1), at(T0)) != retry._fraction(session_id(1), at(T0 + 1))


def test_a_shorter_schedule_leaves_a_recorded_continuation_due(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await started(found)
        await failed(found, sid)
        before = await row(found, sid)
        none = deepcopy(RETRY)
        none["attempts"] = {}
        hub_sends(found, none)
        async with found.env.pool.connection() as conn:
            await retry.align(found.kit.session_env, conn, sid, T0 + 3600)
        assert await row(found, sid) == before

    run(store_dsn, body)


@pytest.mark.parametrize("schedule", [None, {**RETRY, "waits": []}, {**RETRY, "waits": [{"after_s": 1}]}])
def test_without_a_readable_schedule_the_runners_own_holds(store_dsn: str, schedule: Any) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, schedule)
        sid = await started(found)
        await failed(found, sid)
        assert (await row(found, sid) or ())[2] == at(T0 + retry.BACKOFF_S[0])

    run(store_dsn, body)


@pytest.mark.parametrize(
    "found",
    [
        None,
        {},
        {"model_fallback": {"api": 5, "retry": RETRY}},
        {"model_fallback": {"api": 6}},
        {"model_fallback": {"api": 6, "retry": []}},
        {"model_fallback": {"api": 6, "retry": {**RETRY, "attempts": [1]}}},
        {"model_fallback": {"api": 6, "retry": {**RETRY, "worked_s": True}}},
        {"model_fallback": {"api": 6, "retry": {**RETRY, "worked_s": "900"}}},
        {"model_fallback": {"api": 6, "retry": {**RETRY, "worked_s": -1}}},
    ],
)
def test_what_is_no_schedule(found: Any) -> None:
    assert policy.continuations(found) is None


def test_the_schedule_as_the_runner_reads_it() -> None:
    read = policy.continuations({"model_fallback": {"api": 6, "retry": RETRY}})
    assert read == policy.Continuations(
        ((10.0, 60.0), (180.0, 180.0), (600.0, 600.0), (900.0, 900.0)), RETRY["attempts"], 900.0
    )


def clock(text: str) -> int:
    """Seconds of the day, one day later for the times after midnight."""
    hours, minutes, seconds = (int(part) for part in text.split(":"))
    return hours * 3600 + minutes * 60 + seconds + (0 if hours >= 12 else 86400)


SUBAGENTS = {
    "01a2b1d1-1cc6": (
        ["23:55:57", "00:39:01", "01:12:15", "02:08:41", "02:25:06", "02:45:11", "04:09:31", "04:45:20"],
    ),
    "01a2bd7f": (["02:08:19", "02:24:59", "02:45:05"], ["02:25:24", "02:45:14"]),
    "01a2c234": (["02:24:41"],),
    "01a2c205-ddf7": (["02:08:35"], ["02:45:38", "02:52:31", "04:16:52", "04:44:34"]),
}
"""The times (UTC) at which the subagents of the named tasks were refused with HTTP 429, from their messages."""


@pytest.mark.parametrize("case", SUBAGENTS)
def test_the_refused_subagents_of_the_named_tasks_go_on(store_dsn: str, case: str) -> None:
    """Each recorded refusal is continued by its runner without a person, none is given up, and the instruction's turn
    stays open until it is answered."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        for n, times in enumerate(SUBAGENTS[case], start=2):
            child = await child_of(found, n)
            for index, text in enumerate(times):
                found.wall.now = max(found.wall.now, T0 + clock(text) - clock(times[0]))
                refused_at = found.wall.now
                await failed(found, child)
                due_at = (await row(found, child) or ())[2]
                assert 10 <= due_at.timestamp() - refused_at <= 1800
                found.wall.now = due_at.timestamp()
                await retry.run_once(found.deliverer)
                assert (await row(found, child) or ())[3] == due_at
                assert len(found.guest.texts()) == index + 1
            await observe(found, child, {"state": "idle", "at": "x"})  # answered at last
            assert await row(found, child) is None
            found.wall.now = T0
        assert "retry_exhausted" not in found.log()

    run(store_dsn, body)
