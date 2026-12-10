"""U-RUN-model (KOR-50, ADR-081 sections 4 and 5): running sessions on a used-up access - moved in place to another
operator file, paused and resumed at once on another kind of access with the switch sentence, or suspended with
`model_quota_exhausted`, `wait_until` and `dfx_choice` until an access is allowed again, then continued by themselves;
a turn the provider's rate limit ended is continued, also a subagent's (no longer ended); credit first; the reconcile
step and the daemon task `model_fallback`.

Real session starts and resumes against the fake guest over the credential hub and a real store; the deliverer of the
prompt area holds the session locks."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent_runner.billing import pause as credit
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.model import fallback, gateways, limits, pauses, reconcile, retry, tasks
from agent_runner.model.limits import EXHAUSTED, Limit
from agent_runner.prompts.deliver import Deliverer, install
from agent_runner.prompts.resume import ENDED, RETRY
from agent_runner.reconcile.engine import Run
from agent_runner.vm import records as vm_records

from ..credentials.continued import continued_audits, continued_request, set_turn
from ..credentials.kit import BOB
from ..sessions.kit import desired, session_id
from .fallback_kit import AT, HOUR, T0, FKit, entry, fallback_kit, state
from .kit import ALICE, TOKEN, api_key_body, model_env, store_record
from .test_operator import pool_dir, token

OWN = limits.own_key(ALICE)
UNTIL = "2026-11-18 12:07 UTC"
Body = Callable[[FKit], Awaitable[None]]


def run(dsn: str, tmp_path: Path | None, body: Body, **options: Any) -> None:
    async def main() -> None:
        async with model_env(dsn) as env:
            directory = None if tmp_path is None else pool_dir(tmp_path)
            async with fallback_kit(env, directory, **options) as found:
                await body(found)

    asyncio.run(main())


async def mark(found: FKit, key: str, until: float = AT + HOUR, readable: bool = True) -> None:
    await limits.mark(found.context, Limit(key, EXHAUSTED, until, readable, T0))


async def running(found: FKit, n: int = 1, state_: str = "working", **overrides: Any) -> str:
    assert (await found.start(n, **overrides)).started, found.log()
    await found.state(session_id(n), state_)
    found.guest.calls.clear()
    return session_id(n)


def controls(found: FKit, sid: str) -> list[str]:
    return [value[1] for name, value in found.guest.calls if name == "control" and value[0] == sid]


async def transitions(found: FKit, sid: str) -> list[dict[str, Any]]:
    return [body for body in await found.kit.of_kind("session_transition") if body["session_id"] == sid]


def test_a_used_up_operator_file_with_another_one_is_left_to_the_renewal(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        assert found.pool.bindings == {sid: "a"}
        await mark(found, limits.operator_key("a"))
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == []
        assert await found.pause_row(sid) is None
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert [c["auth_value"] for _s, c in found.credentials()] == [f"Bearer {token(2)}"]

    run(store_dsn, tmp_path, body, own=False)


@pytest.mark.parametrize("state_", ["working", "idle"])
def test_another_kind_of_access_pauses_and_resumes_at_once(store_dsn: str, tmp_path: Path, state_: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_=state_)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        reasons = [(t["state"], t["reason"]) for t in await transitions(found, sid)]
        assert ("suspended", "model_switched") in reasons
        assert await found.pause_row(sid) is None  # ended
        if state_ == "idle":
            assert controls(found, sid) == ["suspend"]
            assert found.guest.texts() == []  # stays suspended until its next prompt
            assert (await found.stored(sid)).state == "suspended"
            return
        assert controls(found, sid) == ["interrupt", "suspend"]
        assert [c["auth_value"] for _s, c in found.credentials()] == [f"Bearer {token(1)}"]
        assert found.guest.texts() == [
            "The platform switched this session's model access from the own Claude subscription to the organization's"
            f" Claude subscription because the own Claude subscription is used up until {UNTIL}."
            " Continue the interrupted work."
        ]
        assert f"runner.model model_continued session_id={sid} from=subscription to=operator" in found.log()
        assert pauses.holding(found.context) == set()

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_nothing_allowed_suspends_with_the_wait_and_continues_after_a_consent(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"], last["wait_until"], last["dfx_choice"]) == (
            "suspended",
            "model_quota_exhausted",
            "2026-11-18T12:07:00.000Z",
            True,
        )
        assert sid in pauses.holding(found.context)
        assert credit.deferred(found.kit.session_env, await found.stored(sid))
        await fallback.run_once(found.deliverer)  # still waiting: nothing changes
        assert controls(found, sid) == ["interrupt", "suspend"]
        # the task's consent allows the operator's pool: resumed with the switch sentence
        found.set_desired(state(entry(1, consent=True)))
        await fallback.run_once(found.deliverer)
        assert found.guest.texts()[-1].startswith("The platform switched this session's model access from the own")
        assert sid not in pauses.holding(found.context)
        assert await found.pause_row(sid) is None
        await found.env.sync.pusher.drain()  # the contract-checking hub takes the transitions

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


def test_a_wait_ends_by_itself_at_its_release_time(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        last = (await transitions(found, sid))[-1]
        assert "wait_until" not in last  # an older hub: no new fields
        assert (last["reason"], last.get("dfx_choice")) == ("model_quota_exhausted", None)
        # an earlier release becomes known: the wait follows it
        await mark(found, OWN, AT + 600)
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.until == datetime.fromtimestamp(AT + 600, UTC)
        found.wall.now = AT + 600
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.AVAILABLE]
        assert [c["auth_value"] for _s, c in found.credentials()] == [f"Bearer {TOKEN}"]
        assert await found.pause_row(sid) is None

    run(store_dsn, None, body, desired_state=state(entry(1), api=False))


async def retry_due(found: FKit, sid: str) -> datetime | None:
    rows = await found.env.rows("SELECT due_at FROM runner.turn_retry WHERE session_id = %s", sid)
    return rows[0][0] if rows else None


@pytest.mark.parametrize("api", [True, False])
def test_a_subagent_on_a_used_up_access_is_not_stopped_and_continued_at_the_release(store_dsn: str, api: bool) -> None:
    """A subagent's turn the provider's rate limit ended is no longer stopped (`model_quota_exhausted` made reviewers
    fail and be started again): its continuation waits while its access is used up, follows a release that moves, and
    is due at once when the access is free again earlier (review 2: a release time stored once kept it waiting)."""

    async def body(found: FKit) -> None:
        parent = await running(found)
        child = await running(found, 2, state_="idle", depth=1, parent_session_id=parent)
        journal = SimpleNamespace(env=found.kit.session_env)
        async with found.env.pool.connection() as conn:
            await retry.observe(journal, conn, await found.stored(child), {"state": "idle", "stop_error": "rate_limit"})
        assert await retry_due(found, child) == datetime.fromtimestamp(T0 + retry.BACKOFF_S[0], UTC)
        await mark(found, OWN)
        found.set_desired(state(entry(1), api=api))
        await fallback.run_once(found.deliverer)
        assert [t for t in await transitions(found, child) if t["state"] in ("stopping", "stopped", "failed")] == []
        assert "model_subagent_stopped" not in found.log()
        assert await retry_due(found, child) == datetime.fromtimestamp(AT + HOUR, UTC)
        await mark(found, OWN, AT + 600)  # an earlier release becomes known: the continuation follows it
        await fallback.run_once(found.deliverer)
        assert await retry_due(found, child) == datetime.fromtimestamp(AT + 600, UTC)
        assert controls(found, child) == []
        # the access is free again before that release: due at its own backoff time, continued by the next run
        await limits.release(found.context, [OWN])
        found.wall.now = T0 + 300
        await fallback.run_once(found.deliverer)
        assert await retry_due(found, child) == datetime.fromtimestamp(T0 + retry.BACKOFF_S[0], UTC)
        await retry.run_once(found.deliverer)
        sent = [value[2] for name, value in found.guest.calls if name == "register_prompt" and value[0] == child]
        assert sent == [retry.CONTINUATION]
        await fallback.run_once(found.deliverer)  # handed over: nothing to align
        assert await retry_due(found, child) == datetime.fromtimestamp(T0 + retry.BACKOFF_S[0], UTC)

    run(store_dsn, None, body)


def test_a_rate_limited_idle_turn_on_a_used_up_access_is_continued_once_capacity_is_back(store_dsn: str) -> None:
    """The production failure of 2026-12-07/08: the turn ended on the provider's `429` (idle, its continuation due),
    the access was confirmed used up and the session paused for the wait. Before the fix the pause counted the idle
    session as not interrupted and ended silently at the release, while the continuation was dropped because the pause
    held the session - the task stayed idle until a person wrote. Now the pause continues it."""

    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        journal = SimpleNamespace(env=found.kit.session_env)
        async with found.env.pool.connection() as conn:
            await retry.observe(journal, conn, await found.stored(sid), {"state": "idle", "stop_error": "rate_limit"})
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted) == (pauses.WAIT, True)
        assert controls(found, sid) == ["suspend"]
        found.wall.now = T0 + retry.BACKOFF_S[0]
        await retry.run_once(found.deliverer)  # the pause holds the session: the continuation stays due
        assert found.guest.texts() == []
        assert await retry_due(found, sid) is not None
        found.wall.now = AT + HOUR
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.AVAILABLE]
        assert await found.pause_row(sid) is None
        # the daemon task runs the retries right after, the resumed session idle before it accepted the sentence: the
        # turn was handed over, it is not continued twice
        await found.state(sid, "idle")
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.AVAILABLE]
        # the continuation's acceptance ends the retry
        continued = fallback.prompt_id(sid, pause.paused_at)
        async with found.env.pool.connection() as conn:
            await retry.observe(
                journal, conn, await found.stored(sid), {"state": "prompt_accepted", "prompt_id": continued}
            )
        assert await retry_due(found, sid) is None

    run(store_dsn, None, body, desired_state=state(entry(1), api=False))


def test_a_resume_that_ended_the_session_ends_the_pause_without_a_sentence(store_dsn: str, monkeypatch: Any) -> None:
    """The resume at the release ended the session (`ENDED`): the pause ends, nothing is handed over, and the retry of
    its rate-limited turn is not marked handed over (the session ended: the retry drops it)."""

    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        journal = SimpleNamespace(env=found.kit.session_env)
        async with found.env.pool.connection() as conn:
            await retry.observe(journal, conn, await found.stored(sid), {"state": "idle", "stop_error": "rate_limit"})
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        assert (await found.stored(sid)).state == "suspended"
        resume = AsyncMock(return_value=ENDED)
        monkeypatch.setattr(found.deliverer.resumer, "resume", resume)
        found.wall.now = AT + HOUR
        await fallback.run_once(found.deliverer)
        assert resume.await_count == 1
        assert await found.pause_row(sid) is None
        assert found.guest.texts() == []
        async with found.env.pool.connection() as conn:
            assert await retry.waiting(conn, sid)

    run(store_dsn, None, body, desired_state=state(entry(1), api=False))


def test_without_any_release_time_a_session_is_left_alone(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref="subscription")
        await mark(found, OWN)
        del found.env.hub.records[(ALICE, "claude_subscription")]  # the owner removed the record meanwhile
        async with found.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == []
        assert await found.pause_row(sid) is None

    run(store_dsn, None, body)


def test_a_waiting_start_is_suspended_once_its_agent_is_up(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        await mark(found, OWN)
        assert (await found.start()).started
        sid = session_id()
        await fallback.run_once(found.deliverer)  # still starting: not asked yet
        assert controls(found, sid) == []
        await found.state(sid, "prompt_delivering")
        await fallback.run_once(found.deliverer)  # the hub refuses a start state going straight to `suspended`
        assert controls(found, sid) == []
        assert sid in pauses.holding(found.context)
        await found.state(sid, "idle")
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["suspend"]
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.suspended
        # the time is up: the pause ends, the session stays suspended until its prompt is delivered
        found.wall.now = AT + HOUR
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert found.guest.texts() == []
        assert not credit.deferred(found.kit.session_env, await found.stored(sid))

    run(store_dsn, None, body)


def test_a_waiting_start_whose_access_is_free_again_is_never_suspended(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        await mark(found, OWN)
        assert (await found.start()).started
        sid = session_id()
        await found.state(sid, "prompt_delivering")
        found.wall.now = AT + HOUR
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == []
        assert await found.pause_row(sid) is None

    run(store_dsn, None, body)


def test_a_pause_of_a_session_suspended_meanwhile_and_failing_guests(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        await mark(found, OWN)
        assert (await found.start()).started
        sid = session_id()
        await found.state(sid, "suspended")  # the idle rule suspended it meanwhile
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.suspended
        assert controls(found, sid) == []
        # a running session whose guest cannot be reached: tried again
        other = await running(found, 2)
        found.guest.fail["control"] = GuestUnreachable("control")
        await fallback.run_once(found.deliverer)
        assert "model_interrupt_failed session_id=" + other in found.log()
        pause = await found.pause_row(other)
        assert pause is not None
        assert not pause.suspended
        del found.guest.fail["control"]
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(other)
        assert pause is not None
        assert pause.suspended

    run(store_dsn, None, body)


def test_a_switch_whose_resume_must_wait_or_fails(store_dsn: str, tmp_path: Path, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        monkeypatch.setattr(found.deliverer.resumer, "resume", AsyncMock(return_value=RETRY))
        await fallback.run_once(found.deliverer)
        assert sid in pauses.holding(found.context)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.suspended) == ("switch", True)
        # the guest takes no prompt now: tried again
        monkeypatch.undo()
        found.guest.prompt_errors.append(GuestUnreachable("prompts"))
        await fallback.run_once(found.deliverer)
        assert f"runner.model model_continue_failed session_id={sid}" in found.log()
        await fallback.run_once(found.deliverer)
        assert len(found.guest.texts()) == 2  # the same prompt ID both times
        assert len(set(found.guest.sent())) == 1
        assert await found.pause_row(sid) is None

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_a_switch_whose_resume_fails_ends_the_pause(store_dsn: str, tmp_path: Path, monkeypatch: Any) -> None:
    """The interrupted session cannot be resumed (its sandbox failed): the pause ends without the sentence; the session
    is left to its failure."""

    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        failed = AsyncMock(return_value="sandbox_failed")
        monkeypatch.setattr(found.deliverer.resumer, "resume", failed)
        await fallback.run_once(found.deliverer)
        assert failed.await_count == 1
        assert await found.pause_row(sid) is None
        assert sid not in pauses.holding(found.context)
        assert found.guest.texts() == []
        assert f"model_pause_ended session_id={sid}" in found.log()

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_a_resumed_session_whose_vm_stopped_is_tried_again(store_dsn: str, tmp_path: Path, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)

        async def resume(_session: Any) -> str:
            async with found.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.vm SET state = 'stopped'")
            return "resumed"

        monkeypatch.setattr(found.deliverer.resumer, "resume", resume)
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == []
        pause = await found.pause_row(sid)
        assert pause is not None

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_credit_first(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        session = await found.stored(sid)
        # the organization's credit runs out while the session waits: both records, no guest call
        exhausted = {"api": 1, "active": True, "orgs": {desired().org_id: {"exhausted": True}}}
        await credit.enforce(found.deliverer, {"billing": exhausted})
        rows = await found.env.rows("SELECT interrupted, resumed_at FROM runner.credit_pause")
        assert rows == [(True, None)]
        assert controls(found, sid) == ["interrupt", "suspend"]
        # the quota is back first: the credit still holds the session
        found.wall.now = AT + HOUR
        await fallback.run_once(found.deliverer)
        assert sid in pauses.holding(found.context)
        assert await credit.credit_holds(found.kit.session_env, session)
        # credit back while a model pause holds another session: that one is not continued by the credit
        pauses.holding(found.context).add(sid)
        await credit.enforce(found.deliverer, {"billing": {**exhausted, "orgs": {}}})
        assert found.guest.texts() == []
        pauses.holding(found.context).discard(sid)
        await credit.enforce(found.deliverer, {"billing": {**exhausted, "orgs": {}}})
        assert found.guest.texts() == [credit.CONTINUATION]  # one continuation for both pauses
        assert await found.pause_row(sid) is None
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [credit.CONTINUATION]

    run(store_dsn, None, body)


def test_ended_sessions_lose_their_pause_and_a_failing_session_is_logged(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        await found.state(sid, "stopped")
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert sid not in pauses.holding(found.context)
        other = await running(found, 2)

        async def broken(_deliverer: Any, _session: Any) -> bool:
            raise RuntimeError("store")

        monkeypatch.setattr(fallback, "check", broken)
        monkeypatch.setattr(fallback, "carry_on", lambda *_args: broken(None, None))
        await fallback.run_once(found.deliverer)
        assert f"runner.model model_fallback_failed session_id={other} error=RuntimeError" in found.log()
        found.kit.session_env.context = None
        await fallback.run_once(found.deliverer)

    run(store_dsn, None, body)


def test_after_a_restart_the_open_waits_hold_their_prompts(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        delattr(found.context, pauses.ATTRIBUTE)  # a new daemon
        delattr(found.context, limits.ATTRIBUTE)
        limits.limits_for(found.context).wall = found.wall
        await fallback.run_once(found.deliverer)
        assert sid in pauses.holding(found.context)

    run(store_dsn, None, body)


def test_the_sentences() -> None:
    at = datetime.fromtimestamp(AT + HOUR, UTC)
    assert fallback.sentence("platform", "platform", at) == fallback.AVAILABLE
    removed = fallback.sentence("operator", "platform", None)  # ADR-081 section 4 point 9
    assert removed.endswith(
        "because the organization's Claude subscription was removed. Continue the interrupted work."
    )
    assert UNTIL in fallback.sentence("api_key", "platform", at)
    assert fallback.prompt_id("s", at) == fallback.prompt_id("s", at) != fallback.prompt_id("t", at)


def test_the_reconcile_step_and_the_daemon_task(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        names = [(step.order, step.name) for step in reconcile.STEPS]
        assert names == [(75, "model"), (57, "model_fallback")]
        sid = await running(found)
        await mark(found, OWN)
        context = found.context
        await reconcile.fallback_step(Run(context=context, sync=None, book=None, desired=None))  # type: ignore[arg-type]
        assert controls(found, sid) == []
        await reconcile.fallback_step(Run(context=context, sync=None, book=None, desired={}))  # type: ignore[arg-type]
        assert controls(found, sid) == ["interrupt", "suspend"]
        monkeypatch.setattr(reconcile, "deliverer_for", lambda _context: None)
        await reconcile.fallback_step(Run(context=context, sync=None, book=None, desired={}))  # type: ignore[arg-type]

    run(store_dsn, None, body)


def test_the_daemon_task_runs_every_few_seconds_and_logs_failing_rounds(monkeypatch: Any) -> None:
    async def main() -> None:
        stopping = asyncio.Event()
        sleeps: list[float] = []
        seen: list[Any] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 3:
                stopping.set()

        async def run_once(deliverer: Any) -> None:
            seen.append(deliverer)
            if len(seen) == 1:
                raise RuntimeError("round")

        retried: list[Any] = []

        async def retry_once(deliverer: Any) -> None:
            retried.append(deliverer)
            if len(retried) == 2:
                raise ValueError("retry round")

        # each round asks for the deliverer once per step: the fallback, then the retry of FIX-02
        deliverers = iter([None, None, "d1", "d1", "d2", "d2"])
        monkeypatch.setattr(tasks, "deliverer_for", lambda _context: next(deliverers))
        monkeypatch.setattr(fallback, "run_once", run_once)
        monkeypatch.setattr(retry, "run_once", retry_once)
        log = io.StringIO()
        context = SimpleNamespace(stopping=stopping, host=SimpleNamespace(sleep=sleep), log=log)
        await tasks.run_fallback(context)
        assert (seen, retried, sleeps) == (["d1", "d2"], ["d1", "d2"], [fallback.TICK_S] * 3)
        assert log.getvalue() == (
            "runner.model model_fallback_tick_failed error=RuntimeError\n"
            "runner.model model_retry_tick_failed error=ValueError\n"
        )

    asyncio.run(main())


def test_sessions_that_cannot_run_out_or_changed_meanwhile_are_left_alone(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        keyed = await running(found, 1, model_access_pref="api_key")
        sid = await running(found, 2, model_access_pref="subscription", state_="idle")
        await mark(found, OWN)
        assert not await fallback.check(found.deliverer, await found.stored(keyed))
        assert controls(found, keyed) == []

        # a session that moved on while its pause waited for the lock
        class Changing:
            def __init__(self, session_id: str) -> None:
                self.session_id = session_id

            async def __aenter__(self) -> None:
                await found.state(self.session_id, "stopping")

            async def __aexit__(self, *_exc: object) -> None:
                return None

        monkeypatch.setattr(found.deliverer, "lock", Changing)
        assert not await fallback.check(found.deliverer, await found.stored(sid))
        assert await found.pause_row(sid) is None
        # an idle session whose guest does not suspend: tried again
        monkeypatch.undo()
        await found.state(sid, "idle")
        found.guest.fail["control"] = GuestUnreachable("control")
        assert await fallback.check(found.deliverer, await found.stored(sid))
        assert f"model_suspend_failed session_id={sid}" in found.log()
        # a transition that is no transition any more only marks the pause
        await found.state(sid, "suspended")
        before = len(await transitions(found, sid))
        await fallback.suspend(found.kit.session_env, sid, "model_quota_exhausted", {})
        assert len(await transitions(found, sid)) == before
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.suspended

    run(store_dsn, None, body)


def test_a_wait_without_any_access_left_keeps_waiting(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref="subscription")
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        del found.env.hub.records[(ALICE, "claude_subscription")]
        async with found.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        await fallback.run_once(found.deliverer)
        assert sid in pauses.holding(found.context)
        assert await found.pause_row(sid) is not None

    run(store_dsn, None, body)


def test_a_session_resumed_meanwhile_gets_its_sentence_without_a_second_resume(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        await found.state(sid, "idle")  # a prompt resumed it meanwhile
        found.wall.now = AT + HOUR
        found.guest.calls.clear()
        await fallback.run_once(found.deliverer)
        assert "create_session" not in found.guest.names()
        assert found.guest.texts() == [fallback.AVAILABLE]

    run(store_dsn, None, body)


def test_an_operator_file_without_another_one_pauses_its_session(store_dsn: str, tmp_path: Path) -> None:
    """DFX access would be allowed, but the session is bound to the Claude family (ADR-791): it waits for the earliest
    release of its own family and is never moved to DFX access."""

    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, limits.operator_key("a"))
        await mark(found, limits.operator_key("b"))
        await fallback.run_once(found.deliverer)
        assert "suspend" in controls(found, sid)
        assert found.guest.texts() == []
        assert found.credentials() == []
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.until, pause.dfx_choice) == (datetime.fromtimestamp(AT + HOUR, UTC), False)

    run(store_dsn, tmp_path, body, own=False, desired_state=state(entry(1)))


@pytest.mark.parametrize("used_up", ["a", "b"])
def test_a_start_takes_the_usable_subscription_and_never_waits_on_the_used_up_one(
    store_dsn: str, tmp_path: Path, used_up: str
) -> None:
    """2026-12-01 (owner: "es gibt keine knappheit"): two subscriptions, one used up, one usable - the session starts
    at once on the usable one: no wait, no pause, its first prompt is not held."""

    async def body(found: FKit) -> None:
        await mark(found, limits.operator_key(used_up), until=AT + 2 * HOUR)
        usable, n = ("b", 2) if used_up == "a" else ("a", 1)
        assert (await found.start()).started, found.log()
        sid = session_id()
        assert found.pool.bindings == {sid: usable}
        assert [c["auth_value"] for _s, c in found.credentials()] == [f"Bearer {token(n)}"]
        assert await found.pause_row(sid) is None
        assert sid not in pauses.holding(found.context)
        assert "model_wait" not in found.log()
        assert f"runner.model operator_subscription session_id={sid} file={usable}" in found.log()

    run(store_dsn, tmp_path, body, own=False)


def test_a_start_waits_only_when_no_subscription_is_usable_and_says_why(store_dsn: str, tmp_path: Path) -> None:
    """Both used up: the session waits for the earlier release, and the log names every entry with its reason."""

    async def body(found: FKit) -> None:
        await mark(found, limits.operator_key("a"), until=AT + 2 * HOUR)
        await mark(found, limits.operator_key("b"), until=AT + HOUR)
        # the preference `subscription`: own subscription, then the pool - no DFX access after it
        assert (await found.start(model_access_pref="subscription")).started, found.log()
        sid = session_id()
        assert found.pool.bindings == {sid: "b"}  # the earliest release
        assert f"model_wait session_id={sid}" in found.log()
        assert "runner.model operator_pool_empty problem=none skipped=a:exhausted,b:exhausted" in found.lines

    run(store_dsn, tmp_path, body, own=False)


def test_an_exhausted_org_holds_the_session_for_credit(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        exhausted = {"api": 1, "active": True, "orgs": {desired().org_id: {"exhausted": True}}}
        found.set_desired(state(billing=exhausted))
        assert await credit.credit_holds(found.kit.session_env, await found.stored(sid))

    run(store_dsn, None, body)


def test_a_waiting_start_ends_its_pause_when_another_access_is_allowed(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        await mark(found, OWN)
        assert (await found.start()).started
        sid = session_id()
        await found.state(sid, "prompt_delivering")
        await fallback.run_once(found.deliverer)
        assert sid in pauses.holding(found.context)
        found.set_desired(state(entry(1, consent=True)))
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == []
        assert await found.pause_row(sid) is None
        assert sid not in pauses.holding(found.context)

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


async def vm_row(found: FKit) -> Any:
    row = await vm_records.get(found.env.pool, "vm-00000001")
    assert row is not None
    return row


@pytest.mark.parametrize("actor", [BOB, None])
def test_the_move_to_another_access_keeps_the_person_of_the_interrupted_turn(
    store_dsn: str, tmp_path: Path, actor: str | None
) -> None:
    """HOT-28: bob instructs the running turn in alice's task; the own subscription is used up, the session moves to
    the operator's pool and the platform continues it - a `github.*` step after it acts for bob (a turn without a
    person stays without one). The sentence carries the platform's sender line; the audit names the person."""

    async def body(found: FKit) -> None:
        sid = await running(found)
        await set_turn(found.env.pool, sid, actor)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        assert found.guest.texts()[-1].startswith("The platform switched this session's model access")
        assert found.guest.speakers() == [fallback.LINE]
        assert fallback.LINE.startswith("agent.dfx.swiss instruction from: the platform (not a person): ")
        (prompt_id,) = found.guest.sent()
        op = await continued_request(found.kit.session_env, await vm_row(found), sid, prompt_id)
        assert op.actor_id == actor
        assert continued_audits(await found.env.audits()) == [
            {"cause": "model", "continuation_id": prompt_id, "triggered_by": actor}
        ]
        assert f"model_continued session_id={sid} from=subscription to=operator acting={actor or '-'}" in found.log()
        await found.env.sync.pusher.drain()  # the contract-checking hub takes the audit

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True)))


def test_a_wait_continued_after_a_restart_and_a_resume_keeps_the_person(store_dsn: str, tmp_path: Path) -> None:
    """HOT-28: the turn of bob waits for model quota; the daemon restarts meanwhile (a new deliverer, nothing held in
    memory) and the session's turn state changes; once the task's consent allows another access of its family (the
    organization's pool, ADR-791) the session is resumed and continued - for bob, from the recorded pause."""

    async def body(found: FKit) -> None:
        sid = await running(found)
        await set_turn(found.env.pool, sid, BOB)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted, pause.actor_id) == ("wait", True, BOB)
        assert found.guest.texts() == []
        # restart: a new deliverer and no model pause state in memory; the turn state no longer names bob
        setattr(found.context, pauses.ATTRIBUTE, None)
        deliverer = install(found.context, Deliverer(found.kit.session_env, idle_seconds=3600.0))
        await set_turn(found.env.pool, sid, None)
        found.guest.calls.clear()
        found.set_desired(state(entry(1, consent=True)))
        await fallback.run_once(deliverer)
        assert "create_session" in found.guest.names()  # resumed
        assert found.guest.speakers() == [fallback.LINE]
        (prompt_id,) = found.guest.sent()
        op = await continued_request(found.kit.session_env, await vm_row(found), sid, prompt_id)
        assert op.actor_id == BOB
        assert continued_audits(await found.env.audits()) == [
            {"cause": "model", "continuation_id": prompt_id, "triggered_by": BOB}
        ]

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


async def typed(found: FKit, sid: str, value: bool) -> None:
    """Mark the session's current turn as typed into its pane or not (`runner.session.turn_typed`)."""
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET turn_typed = %s WHERE id = %s", (value, sid))


def test_a_wait_of_a_typed_turn_continues_it_as_a_typed_turn_of_its_writer(store_dsn: str, tmp_path: Path) -> None:
    """ADR-636 point 5: the waiting turn was typed into the pane, bob its attached writer. The model pause records bob
    with the typed flag, keeps both while the turn state changes, and the continuation names bob for the audit and is
    a typed turn again: its operations are stamped typed (a commit never names the guess, a child never gets it)."""

    async def body(found: FKit) -> None:
        sid = await running(found)
        await set_turn(found.env.pool, sid, BOB)
        await typed(found, sid, True)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted, pause.actor_id, pause.actor_typed) == ("wait", True, BOB, True)
        await set_turn(found.env.pool, sid, ALICE)
        await typed(found, sid, False)
        found.set_desired(state(entry(1, consent=True)))
        await fallback.run_once(found.deliverer)
        (prompt_id,) = found.guest.sent()
        prompts = await found.env.rows("SELECT actor_id::text, actor_typed FROM runner.platform_prompt")
        assert prompts == [(BOB, True)]
        op = await continued_request(found.kit.session_env, await vm_row(found), sid, prompt_id)
        assert (op.actor_id, op.actor_typed) == (BOB, True)

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))


def test_a_wait_whose_resume_fails_ends_its_pause_and_hands_nothing_over(
    store_dsn: str, tmp_path: Path, monkeypatch: Any
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        await mark(found, OWN)
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is not None
        found.guest.calls.clear()
        monkeypatch.setattr(found.deliverer.resumer, "resume", AsyncMock(return_value="sandbox_failed"))
        found.set_desired(state(entry(1, consent=True)))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert found.guest.sent() == []

    run(store_dsn, tmp_path, body, desired_state=state(entry(1)))
