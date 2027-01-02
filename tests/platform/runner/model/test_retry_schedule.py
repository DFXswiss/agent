"""U-RUN-model retry (ADR-4686): the runner continues a refused turn by the schedule the hub sends
(`model_fallback.retry`): its waits, its spread, its counts and the time after which a continued turn starts the count
anew. A hub that sends none, or one this runner cannot read, leaves the runner's own schedule. The refusals of the named
subagents of 2026-12-31 are rebuilt with their recorded times."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner.model import fallback, limits, policy, retry
from agent_runner.sessions.records import time_text

from ..sessions.kit import session_id
from .fallback_kit import T0, FKit, listed, on_entry
from .test_orders import case as with_kit
from .test_orders import obeying, waiting
from .test_orders import started as ordered_start
from .test_retry import at, child_of, failed, observe, row, run, shown, started, waits

RETRY: dict[str, Any] = {
    "waits": [
        {"after_s": 10, "spread_s": 60},
        {"after_s": 180, "spread_s": 180},
        {"after_s": 600, "spread_s": 600},
        {"after_s": 900, "spread_s": 900},
    ],
    "attempts": {"rate_limit": 515, "overloaded": 67, "server_error": 67, "authentication_failed": 515},
    "within_s": {"rate_limit": 691200, "overloaded": 86400, "server_error": 86400, "authentication_failed": 691200},
    "worked_s": 900,
    "pace": {"answer_s": 60, "refused_s": 300},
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
    """`attempts` continuations went after the errors of the row's kind: a refused login has a count of its own."""
    async with found.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.turn_retry SET attempts = CASE WHEN stop_error = %s THEN attempts ELSE %s END,"
            " login_attempts = CASE WHEN stop_error = %s THEN %s ELSE login_attempts END WHERE session_id = %s",
            (retry.LOGIN_REFUSED, attempts, retry.LOGIN_REFUSED, attempts, sid),
        )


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


@pytest.mark.parametrize("child", [False, True])
def test_each_class_is_judged_by_its_own_count(store_dsn: str, child: bool) -> None:
    """One overload after a long rate limit is the first of its class; the wait stays where the schedule had come."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await child_of(found) if child else await started(found)
        await failed(found, sid)
        await exhausted(found, sid, 200)
        await failed(found, sid, "overloaded")
        assert await row(found, sid) == ("overloaded", 200, due(sid, T0, 3), None)
        async with found.env.pool.connection() as conn:  # a look at the access order keeps it
            await retry.align(found.kit.session_env, conn, sid, None)
        assert await row(found, sid) == ("overloaded", 200, due(sid, T0, 3), None)
        await exhausted(found, sid, 200 + RETRY["attempts"]["overloaded"])
        await failed(found, sid, "overloaded")
        assert await row(found, sid) is None
        assert f"retry_exhausted session_id={sid} stop_error=overloaded" in found.log()

    run(store_dsn, body)


def test_classes_that_take_turns_end_at_the_largest_count(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await started(found)
        for attempts in range(RETRY["attempts"]["rate_limit"]):
            await failed(found, sid, ("rate_limit", "overloaded")[attempts % 2])
            assert (await row(found, sid) or ())[1] == attempts
            await exhausted(found, sid, attempts + 1)
        await failed(found, sid, "server_error")
        assert await row(found, sid) is None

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
    """It still waits for its access like any other, and is back at its own time once the order waits no more."""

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
        assert (await row(found, sid) or ())[2] == at(T0 + 3600)
        async with found.env.pool.connection() as conn:
            await retry.align(found.kit.session_env, conn, sid, None)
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
        {"model_fallback": {"api": 6, "retry": {**RETRY, "pace": {"answer_s": 60}}}},
        {"model_fallback": {"api": 6, "retry": {**RETRY, "within_s": [1]}}},
        {"model_fallback": {"api": 6, "retry": {**RETRY, "within_s": {"overloaded": "1"}}}},
    ],
)
def test_what_is_no_schedule(found: Any) -> None:
    assert policy.continuations(found) is None


def test_the_schedule_as_the_runner_reads_it() -> None:
    read = policy.continuations({"model_fallback": {"api": 6, "retry": RETRY}})
    assert read == policy.Continuations(
        ((10.0, 60.0), (180.0, 180.0), (600.0, 600.0), (900.0, 900.0)),
        RETRY["attempts"],
        900.0,
        60.0,
        300.0,
        RETRY["within_s"],
    )
    older = policy.continuations({"model_fallback": {"api": 6, "retry": without_bounds()}})
    assert older is not None
    assert older.within == {}


HOUR = 3600
DAY = 24 * HOUR


def without_bounds() -> dict[str, Any]:
    """The schedule of a hub that bounds the continuations by their number alone."""
    return {name: value for name, value in RETRY.items() if name != "within_s"}


def last_try(sid: str, failed_at: float, end: float, attempt: int = 0) -> Any:
    """The try at the `end` of the refusals, at the session's own place in the spread of this attempt."""
    spread = RETRY["waits"][min(attempt, 3)]["spread_s"]
    return at(end) + timedelta(seconds=round(spread * retry._fraction(sid, at(failed_at)), 3))


@pytest.mark.parametrize("error", ["server_error", "overloaded"])
@pytest.mark.parametrize("child", [False, True])
def test_a_long_wait_the_provider_names_never_outlasts_the_bound(store_dsn: str, error: str, child: bool) -> None:
    """A provider that names two days is asked once more when the day of the class is over, and not after that; the
    end is stored, so a daemon that started anew in between keeps it."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        env = found.kit.session_env
        sid = await child_of(found) if child else await started(found)
        retry.note(env, sid, 48 * HOUR)
        await failed(found, sid, error)
        last = last_try(sid, T0, T0 + DAY)
        assert await row(found, sid) == (error, 0, last, None)
        retry._reported(env).clear()
        retry._provider_waits(env).clear()
        async with found.env.pool.connection() as conn:  # a look at the access order keeps the end
            await retry.align(env, conn, sid, None)
        assert await row(found, sid) == (error, 0, last, None)
        assert await continued(found, T0 + DAY - 1) == 0
        assert await continued(found, last.timestamp()) == 1
        found.wall.now += 5
        retry.note(env, sid, 48 * HOUR)
        await failed(found, sid, error)
        assert await row(found, sid) is None
        assert f"retry_exhausted session_id={sid} stop_error={error} attempts=1" in found.log()

    run(store_dsn, body)


def test_an_older_hub_bounds_no_time(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, without_bounds())
        sid = await started(found)
        retry.note(found.kit.session_env, sid, 48 * HOUR)
        await failed(found, sid, "server_error")
        assert (await row(found, sid) or ())[2] == last_try(sid, T0, T0 + 48 * HOUR)

    run(store_dsn, body)


Refused = tuple[float, str]


@pytest.mark.parametrize(
    ("refusals", "goes_on"),
    [
        ([(0, "overloaded"), (DAY - 1, "overloaded")], True),
        ([(0, "overloaded"), (DAY, "overloaded")], False),
        # another class in between begins the time of the class anew, not the one of all of them
        ([(0, "overloaded"), (20 * HOUR, "rate_limit"), (30 * HOUR, "overloaded")], True),
        ([(0, "overloaded"), (20 * HOUR, "rate_limit"), (30 * HOUR, "overloaded"), (54 * HOUR, "overloaded")], False),
        ([(0, "rate_limit"), (8 * DAY - 1, "overloaded")], True),
        ([(0, "rate_limit"), (8 * DAY - 1, "overloaded"), (8 * DAY, "server_error")], False),
        # a refused login keeps its own time over the other classes
        ([(0, "authentication_failed"), (HOUR, "rate_limit"), (2 * DAY - 1, "authentication_failed")], True),
        ([(0, "authentication_failed"), (HOUR, "rate_limit"), (2 * DAY, "authentication_failed")], False),
    ],
)
def test_the_refusals_end_by_their_time(store_dsn: str, refusals: list[Refused], goes_on: bool) -> None:
    """The time of a class and the time of all refusals together, each counted from its first refusal."""
    within = {**RETRY["within_s"], "authentication_failed": 2 * DAY}

    async def body(found: FKit) -> None:
        hub_sends(found, {**RETRY, "within_s": within})
        child = await child_of(found)
        for after, error in refusals:
            assert after == 0 or await row(found, child) is not None
            found.wall.now = T0 + after
            await failed(found, child, error)
        assert (await row(found, child) is not None) == goes_on

    run(store_dsn, body)


def test_a_turn_that_worked_begins_the_time_anew(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await started(found)
        await failed(found, sid, "overloaded")
        assert await continued(found, T0 + 100) == 1
        found.wall.now = T0 + HOUR
        await failed(found, sid, "overloaded")
        found.wall.now = T0 + DAY
        await failed(found, sid, "overloaded")
        assert await row(found, sid) is not None
        found.wall.now = T0 + HOUR + DAY
        await failed(found, sid, "overloaded")
        assert await row(found, sid) is None

    run(store_dsn, body)


def test_the_wait_the_order_names_is_followed_past_the_bound(store_dsn: str) -> None:
    """The hub orders that wait itself, so the turn goes on once it ends; its next refusal is given up."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await started(found)
        await failed(found, sid, "server_error")
        async with found.env.pool.connection() as conn:
            await retry.align(found.kit.session_env, conn, sid, T0 + 2 * DAY)
        due_at = last_try(sid, T0, T0 + 2 * DAY)
        assert (await row(found, sid) or ())[2] == due_at
        assert await continued(found, due_at.timestamp()) == 1
        await failed(found, sid, "server_error")
        assert await row(found, sid) is None

    run(store_dsn, body)


async def on_access(found: FKit, sid: str, key: str | None, label: str = "operator") -> None:
    """The session runs on the access `key`."""
    async with found.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.session SET model_access = 'subscription', model_label = %s, model_key = %s WHERE id = %s",
            (label, key, sid),
        )


async def refused_together(found: FKit, keys: list[str | None], error: str = "rate_limit") -> list[str]:
    """One session per access of `keys`, refused a second apart; all of them are due at `T0 + 100`."""
    sessions = []
    for n, key in zip((1, 3, 4), keys, strict=False):
        sid = await started(found, n)
        await on_access(found, sid, key)
        await failed(found, sid, error)
        found.wall.now += 1
        sessions.append(sid)
    found.wall.now = T0 + 100
    return sessions


async def continued(found: FKit, now: float) -> int:
    """How many continuations were handed over once the runner looked at `now`."""
    found.wall.now = now
    await retry.run_once(found.deliverer)
    return len(found.guest.texts())


def test_the_sessions_on_one_access_share_one_answer(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        *others, last = await refused_together(found, ["operator:x"] * 3)
        assert await continued(found, T0 + 100) == 1  # one asks, the others wait for its answer
        assert (await row(found, last) or ())[3] == at(T0 + 100)
        assert await continued(found, T0 + 104) == 1
        found.wall.now = T0 + 105
        await failed(found, last)
        assert await continued(found, T0 + 280) == 1  # its refusal holds the others
        assert await continued(found, T0 + 406) == 2
        assert await continued(found, T0 + 465) == 2
        assert await continued(found, T0 + 526) == 4  # that turn goes on: the limit ended for all
        assert sorted([(await row(found, sid) or ())[3] for sid in others]) == [at(T0 + 406), at(T0 + 526)]

    run(store_dsn, body)


@pytest.mark.parametrize("child", [False, True])
def test_the_hub_hears_the_end_of_every_hold_once(store_dsn: str, child: bool) -> None:
    """A due continuation that is held names the end of the hold, else the hub would show a wait for a person although
    the platform goes on (KONZEPT E-106). The newest refusal on the access holds the sessions refused before it, so the
    session refused last asks, also when another one is due first (ADR-4686 section 1)."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        env = found.kit.session_env
        waits_for, asks = await refused_together(found, ["operator:x"] * 2)  # refused at `T0` and a second later
        assert due(waits_for, T0, 0) < due(asks, T0 + 1, 0)
        if child:
            async with found.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET depth = 1")
        before = await waits(found)
        assert await continued(found, T0 + 100) == 1
        refusal_hold = (waits_for, shown(T0 + 1 + 300))
        assert (await waits(found))[len(before) :] == [refusal_hold, (asks, None)]
        ends = at(T0 + 100) + timedelta(seconds=60 + 60 * retry._fraction(waits_for, at(T0)))
        answer_hold = (waits_for, shown(ends.timestamp()))
        for later in (105, 110):  # the hold moves to the awaited answer, named once, and the row keeps its own time
            assert await continued(found, T0 + later) == 1
            assert (await waits(found))[len(before) :] == [refusal_hold, (asks, None), answer_hold]
        assert (await row(found, waits_for) or ())[2:] == (due(waits_for, T0, 0), None)
        retry._reported(env).clear()  # a restarted daemon names it once more
        assert await continued(found, T0 + 115) == 1
        assert (await waits(found))[len(before) :] == [refusal_hold, (asks, None), answer_hold, answer_hold]
        found.wall.now = T0 + 120
        await failed(found, asks)  # refused: the hold moves
        assert await continued(found, T0 + 125) == 1
        assert (await waits(found))[-1] == (waits_for, shown(T0 + 420))
        assert await continued(found, T0 + 421) == 2
        named = await waits(found)
        assert (waits_for, None) in named[-2:]
        await retry.report_hold(env, waits_for, at(T0 + 500))  # handed over meanwhile: nothing is held
        assert await waits(found) == named

    run(store_dsn, body)


@pytest.mark.parametrize("apart", ["other access", "no key", "overloaded", "older hub"])
def test_what_shares_no_answer(store_dsn: str, apart: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY, 5 if apart == "older hub" else policy.CONTINUATIONS_API)
        keys: list[str | None] = [None, None] if apart == "no key" else ["operator:x", "operator:x"]
        if apart == "other access":
            keys = ["operator:x", "operator:y"]
        await refused_together(found, keys, "overloaded" if apart == "overloaded" else "rate_limit")
        assert await continued(found, T0 + 100) == 2

    run(store_dsn, body)


def test_a_session_is_never_held_for_long_and_never_before_a_person(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        env = found.kit.session_env
        first, second = await refused_together(found, ["operator:x"] * 2)
        found.wall.now = T0 + 800
        await failed(found, second)
        found.wall.now = T0 + 900
        own = (await row(found, first) or ())[2]
        assert await retry.held(env, first) == own + timedelta(seconds=900)
        found.wall.now = T0 + 1000  # the longest wait past its own time
        assert await retry.held(env, first) is None
        assert await retry.held(env, session_id(9)) is None  # nothing is due for it
        found.wall.now = T0 + 900
        async with found.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'pending')",
                ("01a21df5-0000-7000-8000-0000000000aa", first),
            )
        assert await retry.held(env, first) is None
        assert await retry._access_key(env, session_id(9)) is None
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_label = NULL WHERE id = %s", (second,))
        assert await retry._access_key(env, second) == limits.own_key((await found.stored(second)).owner_id or "")

    run(store_dsn, body)


def test_the_sessions_whose_wait_ended_together_share_one_answer(store_dsn: str, tmp_path: Path) -> None:
    """Main sessions that waited for the same access order: the first one asks, the others follow its answer."""

    async def body(found: FKit) -> None:
        sessions = []
        for n in (1, 3):
            sid = await ordered_start(found, n, on_entry("a"))
            await found.state(sid, "idle")
            sessions.append(sid)
        schedule = {"model_fallback": {"api": policy.CONTINUATIONS_API, "retry": RETRY}}
        found.set_desired({**obeying(*(listed(n, on_entry("a")) for n in (1, 3))), **schedule})
        for sid in sessions:
            await failed(found, sid)
            found.wall.now += 1
        until = {"wait": waiting(T0 + 3600)}
        found.set_desired({**obeying(*(listed(n, {**on_entry("a", 2), **until}) for n in (1, 3))), **schedule})
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == []
        found.set_desired({**obeying(*(listed(n, on_entry("a", 3)) for n in (1, 3))), **schedule})
        for now, texts in ((T0 + 3600, 1), (T0 + 3630, 1), (T0 + 3720, 2)):
            found.wall.now = now
            await fallback.run_once(found.deliverer)
            assert found.guest.texts() == [fallback.AVAILABLE] * texts
            if texts == 1:  # the hub hears until when the other one is held
                ends = (await waits(found))[-1][1]
                assert ends is not None
                assert time_text(T0 + 3660) <= ends <= time_text(T0 + 3720)

    with_kit(store_dsn, tmp_path, body)


def clock(text: str) -> int:
    """Seconds of the day, one day later for the times after midnight."""
    hours, minutes, seconds = (int(part) for part in text.split(":"))
    return hours * 3600 + minutes * 60 + seconds + (0 if hours >= 12 else 86400)


SUBAGENTS = {
    "01a2b1d1-1cc6": (
        ["23:55:57", "00:39:01", "01:12:15", "01:41:26", "02:08:41", "02:25:06", "02:45:11", "04:09:31", "04:45:20"],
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
