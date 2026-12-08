"""U-RUN-model (ADR-081 sections 2 and 4 point 9): the two ways a main session stayed on - or failed with - the owner's
own subscription although the operator's pool had room.

- **Removed own access**: the owner's own record is deleted while a session runs on it. The gateway's credential is
  withdrawn as before, but a running main session moves to the access the owner's preference allows now (the owner no
  longer belongs to `own`, so the pool needs no crossing rule) instead of failing `model_access_unavailable`: paused,
  resumed on the pool, the removal sentence, the audit cause `unusable`. Without another access, for a subagent and
  for a session that is still starting it fails as before; a wait it had is reported as ended.
- **Unanswered quota read**: the usage endpoint does not answer the read after a `429` (its own `429`); Claude Code
  ends its turn after that one refused request, so no streak forms. The read is repeated by the step
  `model_fallback` until it is answered or `PROBE_S` passed, never before the wait the endpoint demands
  (`max(Retry-After, 300 s)` after its own `429`, else `CHECK_S`); an answer with a full window marks the access and
  the same run moves the session.

Real session starts and resumes against the fake guest over the credential hub and a real store; the usage endpoint is
the local double."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.model import exhaustion, fallback, gateways, limits, operator, pauses
from agent_runner.model.access import provisions
from agent_runner.quota.reader import RATE_LIMIT_MIN_S

from ..quota.double import Answer
from .fallback_kit import AT, HOUR, FKit, entry, state, usage_document
from .kit import ALICE, TOKEN
from .test_fallback import controls, run, running, transitions
from .test_operator import token

OWN = limits.own_key(ALICE)
SUB = "subscription"
CAUSE = "credential_deleted"
REMOVED = (
    "The platform switched this session's model access from the own Claude subscription to the organization's"
    " Claude subscription because the own Claude subscription was removed. Continue the interrupted work."
)
LIMITED = Answer(429, b'{"type":"error","error":{"type":"rate_limit_error","message":"Rate limited."}}')


async def remove_own(found: FKit) -> None:
    """The owner's own subscription record is deleted at the hub and purged from this device's cache."""
    del found.env.hub.records[(ALICE, "claude_subscription")]
    assert await cache.purge(found.context, ALICE, "claude_subscription")


async def renew(found: FKit, sid: str) -> None:
    """The renewal of the reconcile step `model` for the session (it finds the purge)."""
    await gateways.refresh(found.kit.session_env, await found.stored(sid))


async def switched(found: FKit) -> list[dict[str, Any]]:
    return [item["detail"] for item in await found.env.audits() if item["action"] == "session.model_switched"]


# -- removed own access ---------------------------------------------------------------------------------------------


def test_a_working_session_moves_to_the_pool_when_its_own_record_is_removed(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        await remove_own(found)
        await renew(found, sid)
        assert found.credentials()[-1][1]["models_allowed"] == []  # withdrawn as before: the former token is gone
        stored = await found.stored(sid)
        assert stored.state == "working"  # not failed
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.until, pause.interrupted, pause.from_access) == ("switch", None, True, "subscription")
        assert sid in pauses.state_of(found.context).pending  # its prompts wait for the move
        moved = f"access_withdrawn session_id={sid} access=subscription cause=credential_deleted moved=true"
        assert moved in found.log()

        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        assert found.credentials()[-1][1]["auth_value"] == f"Bearer {token(1)}"
        assert found.pool.bindings == {sid: "a"}
        assert found.guest.texts() == [REMOVED]
        assert await found.pause_row(sid) is None
        assert sid not in provisions(found.context).withdrawn  # renewed again from now on
        reasons = [(t["state"], t["reason"]) for t in await transitions(found, sid)]
        assert ("suspended", "model_switched") in reasons
        assert ("failed", "model_access_unavailable") not in reasons
        assert [(d["from_access"], d["to_access"], d["cause"], d["until"]) for d in await switched(found)] == [
            ("subscription", "operator", "unusable", None)
        ]
        await found.env.sync.pusher.drain()  # the contract-checking hub takes every item

    # the owner's setting is off: without an own record the pool is no crossing
    run(store_dsn, tmp_path, body, desired_state=state(entry(1, model_access_pref=SUB)))


def test_an_idle_session_stays_suspended_until_its_next_prompt(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle", model_access_pref=SUB)
        await remove_own(found)
        await renew(found, sid)
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["suspend"]
        assert found.guest.texts() == []
        assert (await found.stored(sid)).state == "suspended"
        assert await found.pause_row(sid) is None

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, model_access_pref=SUB)))


def test_without_another_access_the_session_fails_as_before(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        await remove_own(found)
        await renew(found, sid)
        assert (await found.stored(sid)).state == "failed"
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"]) == ("failed", "model_access_unavailable")
        assert await found.pause_row(sid) is None

    run(store_dsn, None, body, desired_state=state(entry(1, model_access_pref=SUB)))


def test_only_a_running_main_session_on_the_owners_own_access_is_moved(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found, model_access_pref=SUB)
        await remove_own(found)
        stored = await found.stored(sid)
        assert not await gateways._moved(senv, replace(stored, depth=1), CAUSE)  # a subagent ends with its one turn
        assert not await gateways._moved(senv, replace(stored, model_access="platform"), CAUSE)
        await operator.bind(found.context, found.pool, sid, "a")
        assert not await gateways._moved(senv, stored, CAUSE)  # bound to the pool: its access was revoked, not removed
        await operator.unbind(found.context, sid)
        await found.state(sid, "prompt_delivering")
        assert not await gateways._moved(senv, stored, CAUSE)  # still starting: fails as before
        assert await found.pause_row(sid) is None
        await found.state(sid, "idle")
        assert await gateways._moved(senv, stored, CAUSE)

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, model_access_pref=SUB)))


def test_a_wait_that_becomes_a_move_is_reported_as_ended(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        sid = await running(found, model_access_pref=SUB)
        # a wait whose guest could not be suspended yet: the session still runs
        async with found.env.pool.connection() as conn, conn.transaction():
            until = AT + HOUR
            await pauses.record(
                conn,
                sid,
                kind=pauses.WAIT,
                interrupted=True,
                at=senv.wall(),
                until=until,
                choice=True,
                from_access="subscription",
                from_model=None,
            )
            await pauses.report(conn, senv, sid, until, True)
        await remove_own(found)
        await renew(found, sid)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.until) == ("switch", None)
        waits = [(item["wait_until"], item["dfx_choice"]) for item in await found.kit.of_kind("session_wait")]
        assert waits[-1] == (None, False)

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, model_access_pref=SUB)))


def test_the_removal_sentence() -> None:
    assert fallback.sentence("subscription", "operator", None) == REMOVED
    assert fallback.sentence("api_key", "platform", None).endswith(
        "because the own Anthropic API key was removed. Continue the interrupted work."
    )


# -- unanswered quota read ------------------------------------------------------------------------------------------


def test_an_unanswered_read_is_repeated_after_the_endpoints_wait_and_the_session_moves(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref=SUB)
        watch = exhaustion.watch_for(found.context)
        found.quotas.documents[TOKEN] = LIMITED  # the usage endpoint answers its own 429 (no Retry-After)
        found.emit(429)
        await found.consume()
        first = found.wall.now
        assert await found.limit(OWN) is None
        assert (watch.unanswered, watch.not_before) == ({OWN: first}, {OWN: first + RATE_LIMIT_MIN_S})
        reads = len(found.quotas.requests)

        # within the endpoint's wait nothing reads again: not the step, not a further 429 of the session
        for _ in range(int(RATE_LIMIT_MIN_S // limits.CHECK_S) - 1):
            found.wall.now += limits.CHECK_S
            await fallback.run_once(found.deliverer)
        found.emit(429)
        await found.consume()
        assert len(found.quotas.requests) == reads
        assert controls(found, sid) == []

        found.quotas.documents[TOKEN] = usage_document(five=100.0, five_resets=AT + HOUR)
        found.wall.now = first + RATE_LIMIT_MIN_S
        await fallback.run_once(found.deliverer)  # read again, marked, moved by the same run
        assert len(found.quotas.requests) == reads + 1
        assert (await found.limit(OWN) or ())[:3] == ("exhausted", AT + HOUR, True)
        assert (watch.unanswered, watch.not_before) == ({}, {})
        assert controls(found, sid) == ["interrupt", "suspend"]
        assert found.pool.bindings == {sid: "a"}
        assert found.guest.texts()[-1].startswith(
            "The platform switched this session's model access from the own Claude subscription to the organization's"
        )

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True, model_access_pref=SUB)))


class Reads:
    """The usage endpoint as the check of `OWN` sees it: the number of reads, and one wait checked from both sides."""

    def __init__(self, found: FKit) -> None:
        self.found = found
        self.senv = found.kit.session_env
        self.watch = exhaustion.watch_for(found.context)

    def count(self) -> int:
        return len(self.found.quotas.requests)

    def state(self) -> tuple[dict[str, float], dict[str, float]]:
        return self.watch.unanswered, self.watch.not_before

    async def waits_until(self, until: float) -> None:
        """No read before `until` (also not by a further check), then one read the endpoint answers below 100 %."""
        found = self.found
        count = self.count()
        found.wall.now = until - 1
        await exhaustion.confirm(self.senv, OWN)
        assert self.count() == count
        found.quotas.documents[TOKEN] = usage_document(five=40.0)
        found.wall.now = until
        await exhaustion.confirm(self.senv, OWN)
        assert self.count() == count + 1
        assert self.state() == ({}, {})


def check(store_dsn: str, tmp_path: Path, test: Callable[[FKit, Reads], Awaitable[None]]) -> None:
    async def body(found: FKit) -> None:
        await running(found, model_access_pref=SUB)
        await test(found, Reads(found))

    run(store_dsn, tmp_path, body, desired_state=state(entry(1, own_to_dfx=True, model_access_pref=SUB)))


def test_the_endpoints_wait_outlives_a_success_and_the_end_of_the_repeats(store_dsn: str, tmp_path: Path) -> None:
    async def test(found: FKit, reads: Reads) -> None:
        # a Retry-After above the minimum is kept; an answer below 100 % ends the repeats (the streak rule stays)
        found.quotas.documents[TOKEN] = Answer(429, LIMITED.body, {"Retry-After": "600"})
        start = found.wall.now
        await exhaustion.confirm(reads.senv, OWN)
        assert reads.state() == ({OWN: start}, {OWN: start + 600})
        found.wall.now = start + RATE_LIMIT_MIN_S
        count = reads.count()
        await exhaustion.recheck(reads.senv)
        assert reads.count() == count  # 600 s not yet over
        await reads.waits_until(start + 600)
        assert await found.limit(OWN) is None

        # a successful request ends the repeats but not the endpoint's wait
        found.quotas.documents[TOKEN] = LIMITED
        found.wall.now += limits.CHECK_S
        start = found.wall.now
        await exhaustion.confirm(reads.senv, OWN)
        found.emit(200)
        await found.consume()
        assert reads.state() == ({}, {OWN: start + RATE_LIMIT_MIN_S})
        await reads.waits_until(start + RATE_LIMIT_MIN_S)

        # a Retry-After longer than the repeats outlives them
        found.quotas.documents[TOKEN] = Answer(429, LIMITED.body, {"Retry-After": "1200"})
        found.wall.now += limits.CHECK_S
        start = found.wall.now
        await exhaustion.confirm(reads.senv, OWN)
        found.wall.now = start + limits.PROBE_S
        await exhaustion.recheck(reads.senv)
        assert reads.state() == ({}, {OWN: start + 1200})
        await reads.waits_until(start + 1200)

    check(store_dsn, tmp_path, test)


def test_other_failures_are_read_again_every_check_until_the_repeats_end(store_dsn: str, tmp_path: Path) -> None:
    async def test(found: FKit, reads: Reads) -> None:
        found.quotas.documents[TOKEN] = Answer(500, b"{}")
        await exhaustion.confirm(reads.senv, OWN)
        first = reads.count()
        repeats = int(limits.PROBE_S // limits.CHECK_S) - 1
        for _ in range(repeats):
            found.wall.now += limits.CHECK_S
            await exhaustion.recheck(reads.senv)
        assert reads.count() == first + repeats
        found.wall.now += limits.CHECK_S
        await exhaustion.recheck(reads.senv)
        assert reads.watch.unanswered == {}
        assert reads.count() == first + repeats

        # an access without a token to read with is not repeated (the streak rule applies)
        await exhaustion.confirm(reads.senv, limits.own_key("01a1ee56-0000-7000-8000-000000000999"))
        assert reads.watch.unanswered == {}

    check(store_dsn, tmp_path, test)


def test_a_failing_check_or_an_ended_entry_leaves_the_other_repeats_alone(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`recheck` with the check it calls replaced: the first one fails, the second one ends the third entry (as a
    successful request of that access would while the read runs); the run goes on and skips the ended entry."""
    first, second, third = (limits.operator_key(name) for name in ("a", "b", "c"))
    checked: list[str] = []

    async def test(found: FKit, reads: Reads) -> None:
        async def confirm(_env: object, key: str) -> None:
            checked.append(key)
            if key == first:
                raise RuntimeError("store")
            reads.watch.unanswered.pop(third, None)

        monkeypatch.setattr(exhaustion, "confirm", confirm)
        since = found.wall.now - limits.CHECK_S
        reads.watch.unanswered.update({first: since, second: since, third: since})
        await exhaustion.recheck(reads.senv)
        assert checked == [first, second]
        assert "runner.model exhaustion_check_failed error=RuntimeError" in found.log()

    check(store_dsn, tmp_path, test)


def test_a_streak_mark_ends_the_repeats_and_keeps_the_endpoints_wait(store_dsn: str, tmp_path: Path) -> None:
    async def test(found: FKit, reads: Reads) -> None:
        found.quotas.documents[TOKEN] = LIMITED
        start = found.wall.now
        for _ in range(limits.STREAK):
            found.emit(429)
            await found.consume()
        assert (await found.limit(OWN) or ())[:3] == ("exhausted", start + limits.PROBE_S, False)
        assert reads.state() == ({}, {OWN: start + RATE_LIMIT_MIN_S})

    check(store_dsn, tmp_path, test)
