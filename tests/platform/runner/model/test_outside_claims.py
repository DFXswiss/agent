"""U-RUN-model (ADR-775 section 3, LOKI-02): while the hub sends `outside_claims`, a start or resume on an access
outside Anthropic (the `platform` step) is claimed at the hub first - a log query on another device that this device
has not heard of yet keeps the session on Anthropic; without the field, for an Anthropic step and for a probe nothing is
asked; an unanswered claim leaves the step out."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.loki import claims
from agent_runner.model import access
from agent_runner.model.access import AccessRefused
from agent_runner.sync import outbox
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..sessions.kit import desired, session_id
from .fallback_kit import state
from .kit import model_env, model_kit, store_record, subscription_body

ASKING = {"outside_claims": {"api": 1}}


class Hub:
    """The hub's `POST /v1/device/loki/claim` as the device's sync client sees it."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str, Any]] = []

    async def request(self, method: str, target: str, body: Any) -> Any:
        self.calls.append((method, target, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub({"granted": True})
    monkeypatch.setattr(claims, "runtime", lambda _context: SimpleNamespace(client=found))
    return found


def child(n: int, preference: str = "platform") -> Any:
    return desired(n, depth=1, parent_session_id=session_id(1), model_access_pref=preference)


def test_a_start_outside_anthropic_is_claimed_first(store_dsn: str, hub: Hub) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env:
            store_record(env, "claude_subscription", subscription_body())
            found = await model_kit(env)
            senv = found.session_env
            senv.desired = state(api=True, **ASKING)
            assert (await access.resolve(senv, child(2))).label == "platform"  # granted
            [(method, target, body)] = hub.calls
            assert (method, target, body["session_id"]) == ("POST", claims.TARGET, session_id(2))
            async with env.pool.connection() as conn:
                assert body["position"] == await outbox.head(conn)  # the device's outbox position at the claim
            hub.calls.clear()
            assert (await access.resolve(senv, child(3, "auto"))).label == "subscription"  # Anthropic: not claimed
            assert await access.decide(senv, child(4)) is not None  # a probe claims nothing
            assert hub.calls == []
            hub.answer = {"granted": False}  # a query of the task ran on another device
            with pytest.raises(AccessRefused) as refused:
                await access.resolve(senv, child(5))
            assert refused.value.reason == "model_quota_exhausted"
            assert f"model_logs_kept session_id={session_id(5)} to=-" in "\n".join(found.lines)
            hub.answer = HubTransportError("unreachable")  # no answer: nothing leaves Anthropic, the start tries again
            with pytest.raises(access.ClaimUnanswered) as unanswered:
                await access.resolve(senv, child(6))
            assert unanswered.value.reason == access.UNAVAILABLE  # what a caller that does not retry sees
            assert f"model_logs_kept session_id={session_id(6)}" not in "\n".join(found.lines)
            hub.calls.clear()
            senv.desired = state(api=True)  # a hub that does not ask: as before
            assert (await access.resolve(senv, child(7))).label == "platform"
            assert hub.calls == []

    asyncio.run(main())


def test_the_position_of_a_claim_waits_for_an_item_numbered_before_it(store_dsn: str) -> None:
    """The hub closes a claim only with a transition above its position: an item numbered in a transaction that has not
    committed yet when the claim reads the position must not end up above it - the position is read under the
    numbering lock, so it waits for that commit and counts the item."""

    async def main() -> None:
        async with model_env(store_dsn) as env:
            async with env.pool.connection() as reader:
                before = await outbox.head(reader)
            numbered, release = asyncio.Event(), asyncio.Event()

            async def write() -> None:
                # a writer as `outbox.enqueue` numbers: under the lock, which it holds until its commit
                async with env.pool.connection() as writer, writer.transaction():
                    await outbox._lock(writer)
                    await writer.execute(
                        "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct) VALUES (%s, 'audit', %s)",
                        (before + 1, b"sealed"),
                    )
                    numbered.set()
                    await release.wait()

            writing = asyncio.ensure_future(write())
            await numbered.wait()
            async with env.pool.connection() as reader:
                reading = asyncio.ensure_future(outbox.head(reader))
                await asyncio.sleep(0.3)
                assert not reading.done()  # the writer has not committed: the position waits
                release.set()
                await writing
                assert await reading == before + 1

    asyncio.run(main())


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param({"granted": True}, claims.GRANTED, id="granted"),
        pytest.param({"granted": False}, claims.READ, id="read"),
        pytest.param({"granted": "yes"}, claims.UNANSWERED, id="malformed"),
        pytest.param(["granted"], claims.UNANSWERED, id="not-an-object"),
        pytest.param(HubTransportError("unreachable"), claims.UNANSWERED, id="transport"),
        pytest.param(HubRefusal(404, "not_found"), claims.UNANSWERED, id="refused"),
    ],
)
def test_the_answers_of_a_claim(hub: Hub, monkeypatch: pytest.MonkeyPatch, answer: Any, expected: str) -> None:
    @asynccontextmanager
    async def store(_pool: Any) -> AsyncIterator[Any]:
        yield None

    async def head(_conn: Any) -> int:
        return 7

    monkeypatch.setattr(claims, "store_session", store)
    monkeypatch.setattr(outbox, "head", head)
    hub.answer = answer
    assert asyncio.run(claims.claim(SimpleNamespace(pool=None), ASKING, "s")) == expected
    assert hub.calls == [("POST", claims.TARGET, {"session_id": "s", "position": 7})]


def test_a_claim_without_a_hub_or_its_request_is_not_made(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claims, "runtime", lambda _context: None)
    assert asyncio.run(claims.claim(object(), ASKING, "s")) == claims.UNANSWERED  # not enrolled yet
    assert asyncio.run(claims.claim(None, ASKING, "s")) == claims.UNANSWERED  # no daemon context
    for desired_state in (None, {}, {"outside_claims": None}, {"outside_claims": "yes"}):
        assert asyncio.run(claims.claim(object(), desired_state, "s")) == claims.NOT_NEEDED
