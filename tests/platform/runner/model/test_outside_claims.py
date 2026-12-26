"""U-RUN-model (ADR-775 section 3, LOKI-02, ADR-818): while the hub sends `outside_claims`, a start or resume on an
ordered access outside the permitted provider families (DFX access) is claimed at the hub first by the runner's check
of the order - a log query on another device that this device has not heard of yet refuses the order; without the
field, for an order of a permitted family and for a look at the order nothing is asked; an unanswered claim provisions
nothing and the start is tried
again."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.loki import claims
from agent_runner.model import access, ordered, orders
from agent_runner.model.access import AccessRefused
from agent_runner.sync import outbox
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..sessions.kit import desired, session_id
from .fallback_kit import FKit, fallback_kit, on_platform, order, state
from .kit import model_env
from .test_operator import pool_dir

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


def child(n: int, given: dict[str, Any]) -> Any:
    """A subagent whose order is `given`, listed by a hub that asks for claims."""
    return desired(n, depth=1, parent_session_id=session_id(1), access=orders.parse(given))


def test_a_start_on_an_ordered_dfx_access_is_claimed_first(
    store_dsn: str, tmp_path: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub ordered DFX access (ADR-818); the runner's check claims the start at the hub before it provisions it
    (`model.ordered.outside`): granted, it starts there; refused, the order is refused with `logs_read`; unanswered,
    the start is tried again (`access.ClaimUnanswered`). An order of a permitted family and a look at the order claim
    nothing."""
    monkeypatch.setattr(ordered, "NEXT_S", 0.0)
    monkeypatch.setattr(ordered, "POLL_S", 0.0)

    async def body(found: FKit) -> None:
        senv = found.kit.session_env
        found.set_desired(state(outside_claims=ASKING["outside_claims"]))
        assert (await ordered.resolve(senv, child(2, on_platform()))).label == "platform"  # granted
        [(method, target, sent)] = hub.calls
        assert (method, target, sent["session_id"]) == ("POST", claims.TARGET, session_id(2))
        async with found.env.pool.connection() as conn:
            assert sent["position"] == await outbox.head(conn)  # the device's outbox position at the claim
        hub.calls.clear()
        assert (
            await ordered.resolve(senv, child(3, order()))
        ).label == "subscription"  # a permitted family: not claimed
        assert ordered.outcome(senv, child(4, on_platform())) is not None  # a look at the order claims nothing
        assert hub.calls == []
        hub.answer = {"granted": False}  # a query of the task ran on another device
        with pytest.raises(AccessRefused) as refused:
            await ordered.resolve(senv, child(5, on_platform()))
        assert refused.value.reason == access.UNAVAILABLE
        assert (await found.kit.of_kind("access_refused"))[-1]["reason"] == orders.LOGS_READ
        hub.answer = HubTransportError("unreachable")  # no answer: nothing leaves the permitted families
        with pytest.raises(access.ClaimUnanswered) as unanswered:
            await ordered.resolve(senv, child(6, on_platform()))
        assert unanswered.value.reason == access.UNAVAILABLE  # what a caller that does not retry sees
        assert session_id(6) not in [sid for sid, _credential in found.credentials()]  # nothing provisioned
        hub.calls.clear()
        found.set_desired(state())  # a hub that does not ask: nothing is claimed
        assert (await ordered.resolve(senv, child(7, on_platform()))).label == "platform"
        assert hub.calls == []

    async def main() -> None:
        async with model_env(store_dsn) as env, fallback_kit(env, pool_dir(tmp_path)) as found:
            await body(found)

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
