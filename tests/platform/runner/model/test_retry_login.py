"""U-RUN-model retry (ADR-4686): a subagent whose sign-in the provider refused keeps its turn until the sign-in works
again, and a prompt of the platform handed over between two tries never starts the count anew. The refusals of the
subagents of 2026-12-31 (12:04 UTC) and the end of a turn without an error of the same day (09:34 UTC) are rebuilt."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_runner.model import access, retry, revocation
from agent_runner.prompts import speaker

from .fallback_kit import T0, FKit
from .test_retry import (
    LOGIN_WAITS,
    at,
    child_of,
    counts,
    failed,
    observe,
    orders_login,
    refused_before_the_first_state,
    row,
    run,
    shown,
    started,
    waits,
)
from .test_retry_schedule import RETRY, due, exhausted, hub_sends

LOGIN = retry.LOGIN_REFUSED
OTHER = "01a21df5-0000-7000-8000-0000000000b1"
"""The ID of another prompt than the continuation."""


def signed_in(found: FKit, sid: str, stamp: str) -> None:
    """The gateway of the session holds the credential `stamp`."""
    access.provisions(found.kit.session_env.context).stamps[sid] = stamp  # type: ignore[assignment]


async def look(found: FKit, sid: str, until: float | None = None) -> Any:
    """One run of the reconcile step for the session; the time its continuation is due then."""
    async with found.env.pool.connection() as conn:
        await retry.align(found.kit.session_env, conn, sid, until)
    return (await row(found, sid) or ())[2]


async def refused_child(found: FKit) -> str:
    """A subagent whose sign-in the provider refused now, with the credential `former`, after three tries: it waits for
    the longest time of the schedule."""
    hub_sends(found, RETRY)
    child = await child_of(found)
    signed_in(found, child, "former")
    await failed(found, child, LOGIN)
    await exhausted(found, child, 3)
    await failed(found, child, LOGIN)
    return child


def first_after(sid: str, renewed_at: float) -> Any:
    """The first wait of the schedule after the sign-in was renewed, with the session's place for its failure at T0."""
    spread = round(RETRY["waits"][0]["spread_s"] * retry._fraction(sid, at(T0)), 3)
    return at(renewed_at) + timedelta(seconds=RETRY["waits"][0]["after_s"]) + timedelta(seconds=spread)


def test_a_refused_sign_in_takes_the_growing_waits_with_a_count_of_its_own(store_dsn: str) -> None:
    """A renewal is over in seconds, so the first tries come soon, also after a long rate limit; then the longest wait
    repeats. A rate limit that follows waits by the whole chain."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        child = await child_of(found)
        signed_in(found, child, "former")
        await failed(found, child)
        await exhausted(found, child, 200)
        for own in range(5):
            await failed(found, child, LOGIN)
            expected = due(child, T0, own)
            assert await row(found, child) == (LOGIN, 200, expected, None)
            assert await counts(found, child) == (200, own)
            assert await look(found, child) == expected
            await exhausted(found, child, own + 1)
        await failed(found, child)
        assert await row(found, child) == ("rate_limit", 200, due(child, T0, 3), None)
        await failed(found, child, LOGIN)  # another error between two refused logins gives none of them back
        assert await counts(found, child) == (200, 5)

    run(store_dsn, body)


def test_a_login_refused_before_the_first_device_state_follows_the_schedule(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        child = await refused_before_the_first_state(found)
        hub_sends(found, RETRY)
        await retry.run_once(found.deliverer)
        assert await row(found, child) == (LOGIN, 0, due(child, T0, 0), None)
        assert await waits(found) == []  # it waits for the person who can sign in
        found.wall.now = due(child, T0, 0).timestamp()
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]
        assert await counts(found, child) == (0, 1)

    run(store_dsn, body)


async def look_under(found: FKit, sid: str, seq: int) -> Any:
    """Like `look`, while the session's access order is `seq`."""
    async with found.env.pool.connection() as conn:
        await retry.align(found.kit.session_env, conn, sid, None, seq)
    return (await row(found, sid) or ())[2]


@pytest.mark.parametrize("undecided", [False, True])
def test_the_hubs_schedule_ignores_the_providers_time_after_a_refused_login(store_dsn: str, undecided: bool) -> None:
    """The provider's `Retry-After` is about its limits and says nothing about the sign-in: the schedule alone decides,
    whether the login was refused after the first device state or before it, and under the same order."""

    async def body(found: FKit) -> None:
        child = await child_of(found)
        env = found.kit.session_env
        hub_sends(found, RETRY)
        scheduled = env.desired
        env.desired = None if undecided else scheduled
        retry.note(env, child, 7200, 4)
        await failed(found, child, LOGIN)
        env.desired = scheduled
        await retry.run_once(found.deliverer)
        assert await row(found, child) == (LOGIN, 0, due(child, T0, 0), None)
        for seq in (4, 5):
            assert await look_under(found, child, seq) == due(child, T0, 0)
        found.wall.now = due(child, T0, 0).timestamp()
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]

    run(store_dsn, body)


def test_without_the_schedule_the_providers_time_holds_until_a_newer_order(store_dsn: str) -> None:
    """Towards a hub that sends `child_login` alone the mechanism is unchanged: the time holds from the refusal on."""

    async def body(found: FKit) -> None:
        orders_login(found)
        child = await child_of(found)
        retry.note(found.kit.session_env, child, 7200, 4)
        await failed(found, child, LOGIN)
        assert await row(found, child) == (LOGIN, 0, at(T0 + 7200), None)
        assert await look_under(found, child, 4) == at(T0 + 7200)
        assert await look_under(found, child, 5) == at(T0 + LOGIN_WAITS[0])

    run(store_dsn, body)


def test_a_hub_without_the_schedule_hears_the_time(store_dsn: str) -> None:
    """Only a hub with the schedule shows the wait for the person who can sign in; an older one is told when the turn
    goes on, also when the order moves it."""

    async def body(found: FKit) -> None:
        orders_login(found)
        desired = dict(found.kit.session_env.desired or {})
        found.set_desired({**desired, "model_fallback": {**desired["model_fallback"], "api": retry.REPORT_API}})
        child = await child_of(found)
        await failed(found, child, LOGIN)
        assert await waits(found) == [(child, shown(T0 + LOGIN_WAITS[0]))]
        assert await look(found, child, T0 + 3600) == at(T0 + 3600)
        assert (await waits(found))[-1] == (child, shown(T0 + 3600))

    run(store_dsn, body)


def test_a_refused_sign_in_goes_on_right_after_its_renewal(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        child = await refused_child(found)
        longest = due(child, T0, 3)
        assert await row(found, child) == (LOGIN, 0, longest, None)
        assert await counts(found, child) == (0, 3)
        assert await look(found, child) == longest  # nobody signed in
        assert await waits(found) == []  # it is a wait for a person: no time of its own goes to the hub
        found.wall.now = T0 + 300
        signed_in(found, child, "renewed")
        expected = first_after(child, T0 + 300)
        assert await look(found, child) == expected
        found.wall.now += 5
        assert await look(found, child) == expected  # seen once: the time stays
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == []
        found.wall.now = expected.timestamp()
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.LOGIN_CONTINUATION]
        assert found.guest.speakers() == [speaker.PLATFORM_MODEL_CONTINUATION]
        assert found.guest.sent() == [retry.prompt_id(child, at(T0))]
        await observe(found, child, {"state": "idle", "at": "x"})  # answered
        assert await row(found, child) is None
        assert getattr(found.kit.session_env, retry.LOGIN_WAITS) == {}

    run(store_dsn, body)


def test_a_renewal_just_before_the_refusal_counts(store_dsn: str) -> None:
    """The refused request still carried the former token: the gateway already holds the new one."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        child = await refused_child(found)
        revocation.provisioned(env.context, child, env.clock() - 1)
        assert await look(found, child) == first_after(child, T0)

    run(store_dsn, body)


def test_a_renewed_sign_in_still_waits_for_the_end_the_order_names(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        child = await refused_child(found)
        signed_in(found, child, "renewed")
        spread = first_after(child, T0) - at(T0 + 10)
        assert await look(found, child, T0 + 3600) == at(T0 + 3600) + spread
        assert await look(found, child) == first_after(child, T0)

    run(store_dsn, body)


def test_after_a_restart_the_first_credential_counts_once(store_dsn: str) -> None:
    """The restarted daemon does not know which credential was refused: it tries the one it finds, and a further
    refusal waits for another one."""

    async def body(found: FKit) -> None:
        child = await refused_child(found)
        delattr(found.kit.session_env, retry.LOGIN_WAITS)
        found.wall.now = T0 + 60
        expected = first_after(child, T0 + 60)
        assert await look(found, child) == expected
        found.wall.now = expected.timestamp()
        await retry.run_once(found.deliverer)
        now = found.wall.now
        await failed(found, child, LOGIN)
        assert await look(found, child) == due(child, now, 4)
        assert await counts(found, child) == (0, 4)

    run(store_dsn, body)


def test_a_refused_sign_in_is_given_up_after_the_hubs_count(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        child = await refused_child(found)
        await exhausted(found, child, RETRY["attempts"][LOGIN])
        await failed(found, child, LOGIN)
        assert await row(found, child) is None
        assert f"retry_exhausted session_id={child} stop_error={LOGIN}" in found.log()

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["main session", "a hub without attempts"])
def test_whose_refused_sign_in_is_not_continued_here(store_dsn: str, case: str) -> None:
    """A main session goes on by `model.revocation` and the hub's wake; a schedule that names no attempts for the class
    continues no subagent. Towards a hub without a schedule `test_retry` covers the waits of its `child_login`."""

    async def body(found: FKit) -> None:
        attempts = {name: count for name, count in RETRY["attempts"].items() if name != LOGIN}
        if case == "main session":
            hub_sends(found, RETRY)
        else:
            hub_sends(found, {**RETRY, "attempts": attempts})
        sid = await started(found) if case == "main session" else await child_of(found)
        await failed(found, sid, LOGIN)
        assert await row(found, sid) is None

    run(store_dsn, body)


async def accepted(found: FKit, sid: str, cause: str | None) -> None:
    """The agent took another prompt: the platform's with `cause`, or a person's (None)."""
    if cause is not None:
        async with found.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, cause) VALUES (%s, %s, %s)"
                " ON CONFLICT (prompt_id) DO NOTHING",
                (OTHER, sid, cause),
            )
    await observe(found, sid, {"state": "prompt_accepted", "prompt_id": OTHER, "at": "x"})


def test_wakes_between_two_tries_start_no_count_anew(store_dsn: str) -> None:
    """Several wakes while a continuation was due started a turn each, and every one of them set the count and the wait
    back to the first: the session asked the provider every few minutes instead of ever more seldom."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        sid = await started(found)
        await failed(found, sid)
        await exhausted(found, sid, 2)
        for _wake in range(3):
            await accepted(found, sid, "wait")
            found.wall.now += 120
            await retry.run_once(found.deliverer)
            assert found.guest.texts() == []  # the wake took the turn on: no second one
            now = found.wall.now
            await failed(found, sid)  # and the provider refuses it
            assert (await row(found, sid) or ())[1:4] == (2, due(sid, now, 2), None)

    run(store_dsn, body)


@pytest.mark.parametrize("cause", [None, "credit", "model"])
def test_a_person_or_the_end_of_a_pause_starts_the_count_anew(store_dsn: str, cause: str | None) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found)
        await failed(found, sid)
        await accepted(found, sid, cause)
        assert await row(found, sid) is None

    run(store_dsn, body)


def test_a_turn_that_ended_without_an_error_is_done_and_the_next_refusal_is_not(store_dsn: str) -> None:
    """Session 01a2cad4-f1f7: refused, continued, its final report at 09:31 and `idle` without a reason at 09:34 - the
    end of a done turn, which nothing continues. The next instruction refused with the provider's name is continued."""

    async def body(found: FKit) -> None:
        hub_sends(found, RETRY)
        child = await child_of(found)
        await failed(found, child)
        found.wall.now = due(child, T0, 0).timestamp()
        await retry.run_once(found.deliverer)
        await failed(found, child, None)
        assert await row(found, child) is None
        found.wall.now += 86400
        await retry.run_once(found.deliverer)
        assert len(found.guest.texts()) == 1
        await failed(found, child)
        assert await row(found, child) is not None

    run(store_dsn, body)


def test_the_runner_has_no_wait_of_its_own_after_a_refused_sign_in() -> None:
    assert not retry.retryable(LOGIN)
    assert retry.backoff(LOGIN, 0) is None
    assert [retry.backoff(LOGIN, attempts, (10.0, 180.0)) for attempts in range(3)] == [10.0, 180.0, None]
