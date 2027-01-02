"""U-RUN-model: gateway `usage` records -> outbox `usage` deltas (05-runner.md section 10.4, 03-api.md sections 6.1 and
7.2; ADR-010).

Sessions are started for each access kind, then the journal loop of RUN-04 hands the records to the handlers of every
area (`registry.journal_handlers`); the items are pushed to the contract-checking hub.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry
from agent_runner.guestlink.client import JournalRecord
from agent_runner.model import merge, orders, retry, usage
from agent_runner.model.catalog import load_catalog
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.journal import JournalRecordInvalid
from agent_runner.sessions.start import Starter
from agent_runner.vm import records as vm_records

from ..sessions.kit import desired, session_id
from .fallback_kit import listed, on_entry, state
from .kit import FLASH, OPUS, Env, Kit, api_key_body, model_env, model_kit, store_record, subscription_body

Body = Callable[[Env], Awaitable[None]]
ZERO = dict.fromkeys(usage.USAGE_COUNTS, 0)


@pytest.fixture(autouse=True)
def immediate_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """One `usage` item per record, as before the merge (KOR-35); the merge has its own suite (model/test_merge.py)."""
    monkeypatch.setattr(merge, "WINDOW_S", 0.0)


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with model_env(dsn) as env:
            await body(env)

    asyncio.run(main())


def record(model: str, **values: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "request_id": "req_1",
        "model": model,
        **ZERO,
        "context_window_tokens": 1_000_000,
        "request_bytes": 10,
        "response_bytes": 20,
        "status": 200,
    }
    body.update(values)
    return body


async def started(env: Env, preference: str) -> tuple[Kit, VmJournal]:
    store_record(env, "claude_subscription", subscription_body())
    store_record(env, "anthropic_api_key", api_key_body())
    found = await model_kit(env)
    starter = Starter(found.session_env)
    assert (await starter.start(desired(model_access_pref=preference))).started
    row = await vm_records.get(env.pool, "vm-00000001")
    assert row is not None
    return found, VmJournal(found.session_env, row, handlers=registry.journal_handlers())


async def consume(found: Kit, reader: VmJournal) -> None:
    stopping = asyncio.Event()
    task = asyncio.ensure_future(reader.run(stopping))
    last = found.guest.records[-1].seq
    for _ in range(6000):  # up to 30 s (a loaded device), returns as soon as reached
        if found.guest.acked >= last or task.done():
            break
        await asyncio.sleep(0.005)
    stopping.set()
    await task


SID = "01a2627a-0000-7000-8000-000000000001"

TOKENS = {"input_tokens": 1000, "output_tokens": 200, "cache_read_tokens": 5000, "cache_write_tokens": 100}


@pytest.mark.parametrize(
    ("preference", "model", "values", "basis", "cost"),
    [
        ("platform", FLASH, {**TOKENS, "cost_usd": 0.001234, "provider": "DeepInfra"}, "provider", 1234),
        # a refused or failed platform request without OpenRouter cost costs nothing
        ("platform", FLASH, {**TOKENS, "status": 502}, "provider", 0),
        # opus list price: 4 / 20 / 0.2 / 5 USD per Mtok; Claude Code's own figures are never read
        ("api_key", OPUS, {**TOKENS, "thinking_tokens": 50}, "list_price", 9500),
        ("subscription", OPUS, TOKENS, "subscription_equivalent", 9500),
        ("api_key", "claude-unknown", TOKENS, "list_price", 0),
        # the second program's models by the same rule: 8 / 40 / 0.4 / 10 and 1.75 / 14 / 0.175 / 1.75 USD per Mtok
        ("subscription", "gpt-6.3-astra", TOKENS, "subscription_equivalent", 19_000),
        ("subscription", "gpt-5.2-codex", TOKENS, "subscription_equivalent", 5600),
        ("api_key", "gpt-6.3-astra", TOKENS, "list_price", 19_000),
        ("subscription", "gpt-unknown", TOKENS, "subscription_equivalent", 0),
    ],
)
def test_cost_per_basis(
    store_dsn: str, *, preference: str, model: str, values: dict[str, Any], basis: str, cost: int
) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, preference)
        found.guest.emit(session_id(), "usage", record(model, **values))
        await consume(found, reader)
        (item,) = await found.of_kind("usage")
        assert item["cost_basis"] == basis
        assert item["delta"]["cost_micro_usd"] == cost
        assert item["delta"]["requests"] == 1
        assert item["delta"]["input_tokens"] == 1000
        assert item["context_used_tokens"] == 1000 + 5000 + 100
        assert item["context_window_tokens"] == 1_000_000
        assert item["last_provider"] == values.get("provider")
        await env.sync.pusher.drain()  # the hub checks the item against contracts/outbox/usage.json
        assert [i["item_kind"] for i in env.hub.items()].count("usage") == 1

    run(store_dsn, body)


def test_context_keeps_the_last_figures_over_requests_without_context(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "api_key")
        sid = session_id()
        # a refusal before any request: no context known yet
        found.guest.emit(sid, "usage", record(OPUS, status=400, context_window_tokens=0))
        found.guest.emit(sid, "usage", record(OPUS, input_tokens=40_000, cache_read_tokens=10_000))
        found.guest.emit(sid, "usage", record(OPUS, status=429, context_window_tokens=0))  # budget refusal
        found.guest.emit(sid, "usage", record(OPUS, status=500, output_tokens=3))  # failed upstream, no input
        found.guest.emit(sid, "usage", record(OPUS, input_tokens=60_000))
        await consume(found, reader)
        items = await found.of_kind("usage")
        figures = [(i["context_used_tokens"], i["context_window_tokens"]) for i in items]
        assert figures == [(0, 0), (50_000, 1_000_000), (50_000, 1_000_000), (50_000, 1_000_000), (60_000, 1_000_000)]
        assert sum(i["delta"]["requests"] for i in items) == 5

    run(store_dsn, body)


def test_provider_outside_the_allow_list_is_audited_and_counted(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        sid = session_id()
        found.guest.emit(sid, "usage", record(FLASH, provider="Elsewhere", provider_outside_allowlist=True))
        found.guest.emit(sid, "usage", record(FLASH, provider_outside_allowlist=True))  # no provider: no audit
        found.guest.emit(sid, "usage", record(FLASH, provider="Fine"))
        await consume(found, reader)
        audits = [a for a in await found.of_kind("audit") if a["action"] == "model.provider_outside_allowlist"]
        assert audits == [
            {
                "action": "model.provider_outside_allowlist",
                "result": "ok",
                "task_id": desired().task_id,
                "session_id": sid,
                "target_kind": "session",
                "target_id": sid,
                "detail": {"provider": "Elsewhere", "model": FLASH},
            }
        ]
        assert usage.counters(env.context)[usage.OUTSIDE_COUNTER] == 1
        assert f"provider_outside_allowlist session_id={sid} provider=Elsewhere" in "\n".join(found.lines)
        await env.sync.pusher.drain()

    run(store_dsn, body)


@pytest.mark.parametrize(
    "body",
    [
        {"model": "bad model"},
        record(FLASH, provider=""),
        record(FLASH, input_tokens=-1),
        record(FLASH, output_tokens=True),
        record(FLASH, context_window_tokens=None),
        record(FLASH, cost_usd="1"),
        record(FLASH, cost_usd=True),
        record(FLASH, cost_usd=1e10),
    ],
)
def test_malformed_records_are_refused(body: dict[str, Any]) -> None:
    catalog = load_catalog(None)
    for access in ("platform", "api_key"):
        session = SimpleNamespace(id="s", model_access=access)
        with pytest.raises(JournalRecordInvalid):
            usage.usage_item(session, body, catalog, None)  # type: ignore[arg-type]


MEASURED = {"gap": "5m_60m", "cache_ttl": "5m", "subscription_changed": True}
SPLIT = {"cache_write_5m_tokens": 90, "cache_write_1h_tokens": 10}
ROW = {
    "gap": "5m_60m",
    "subscription_changed": True,
    "cache_ttl": "5m",
    "requests": 1,
    "cache_read_tokens": 5000,
    "cache_write_tokens": 100,
    **SPLIT,
}


def test_the_cache_row_of_a_record_holds_what_the_guest_measured() -> None:
    """Guest change CACHE-LIFETIME: a record with the measurement becomes one row; what the guest does not say stays
    unsaid (no change of the subscription named: null) or zero (an answer that does not split its cache writes), and a
    record without the measurement - another program's, a refused request, an older guest - becomes none."""
    assert usage.cache_row(record(OPUS, **TOKENS)) is None
    assert usage.cache_row(record(OPUS, **TOKENS, **MEASURED, **SPLIT)) == ROW
    first = usage.cache_row(record(OPUS, **TOKENS, gap="first", cache_ttl="none"))
    assert first == {
        "gap": "first",
        "subscription_changed": None,
        "cache_ttl": "none",
        "requests": 1,
        "cache_read_tokens": 5000,
        "cache_write_tokens": 100,
        "cache_write_5m_tokens": 0,
        "cache_write_1h_tokens": 0,
    }


@pytest.mark.parametrize(
    "values",
    [
        {"gap": "lt5m"},
        {"cache_ttl": "1h"},
        {"gap": "10m", "cache_ttl": "5m"},
        {"gap": ["lt5m"], "cache_ttl": "5m"},
        {"gap": "lt5m", "cache_ttl": "2h"},
        {**MEASURED, "subscription_changed": "yes"},
        {**MEASURED, "subscription_changed": 1},
        {**MEASURED, "subscription_changed": None},
        {**MEASURED, "cache_write_5m_tokens": -1},
        {**MEASURED, "cache_write_1h_tokens": True},
    ],
)
def test_a_malformed_cache_measurement_makes_no_row(values: dict[str, Any]) -> None:
    assert usage.cache_row(record(OPUS, **TOKENS, **values)) is None


@pytest.mark.parametrize("wrong", [{"gap": "10m"}, {"subscription_changed": None}], ids=["gap", "null-change"])
def test_the_tokens_of_a_record_with_a_malformed_cache_measurement_are_counted(
    store_dsn: str, wrong: dict[str, Any]
) -> None:
    """The measurement stands beside the billing: a field of it outside the contract costs the row and never the
    record, so the request and its tokens reach the hub, and a fact line names the session. An explicit null is such a
    field (fixture `subscription-changed-null.json` of the guest contract): not known is the field left out."""

    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        sid = session_id()
        found.session_env.desired = {"subscriptions": {"usage_cache": True}}
        found.guest.emit(sid, "usage", record(FLASH, **TOKENS, **{**MEASURED, **wrong}))
        found.guest.emit(sid, "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        malformed, plain = await found.of_kind("usage")
        assert "cache" not in malformed
        assert malformed["delta"] == plain["delta"]
        assert "\n".join(found.lines).count(f"cache_measurement_malformed session_id={sid}") == 1

    run(store_dsn, body)


@pytest.mark.parametrize("takes", [True, False], ids=["hub-takes-cache", "older-hub"])
def test_the_cache_measurement_goes_only_to_a_hub_that_takes_it(store_dsn: str, takes: bool) -> None:
    """From the journal into the outbox: the row of a measured request beside its unchanged delta, towards a hub that
    announces `subscriptions.usage_cache`; a request without the measurement adds no row, and an older hub gets
    none."""

    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        sid = session_id()
        found.session_env.desired = {"subscriptions": {"usage_cache": True} if takes else {}}
        found.guest.emit(sid, "usage", record(FLASH, **TOKENS, **MEASURED, **SPLIT))
        found.guest.emit(sid, "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        measured, plain = await found.of_kind("usage")
        assert measured.get("cache") == ([ROW] if takes else None)
        assert "cache" not in plain
        assert measured["delta"] == plain["delta"]
        await env.sync.pusher.drain()  # the hub checks the items against contracts/outbox/usage.json

    run(store_dsn, body)


def test_a_session_without_recorded_access_counts_as_provider_cost() -> None:
    session = SimpleNamespace(id="s", model_access=None)
    item = usage.usage_item(session, record(FLASH, cost_usd=0.5), load_catalog(None), None)  # type: ignore[arg-type]
    assert (item["cost_basis"], item["delta"]["cost_micro_usd"]) == ("provider", 500_000)


def test_memory_and_counters_live_on_the_daemon_context_or_the_env() -> None:
    env = SimpleNamespace(context=None)
    journal = SimpleNamespace(env=env)
    assert usage.memory(journal) is usage.memory(journal)
    assert isinstance(env.model_context_memory, usage.ContextMemory)
    context = SimpleNamespace()
    journal.env = SimpleNamespace(context=context)
    assert usage.memory(journal) is context.model_context_memory
    assert usage.counters(context) is usage.counters(context)
    assert isinstance(usage.counters(context), Counter)


def test_records_of_unknown_sessions_are_skipped(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        found.guest.emit("01930005-0000-7000-8000-0000000000bb", "usage", record(FLASH))
        await consume(found, reader)
        assert await found.of_kind("usage") == []
        assert isinstance(found.guest.records[-1], JournalRecord)

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("record", "wait", "expected"),
    [
        ({"status": 429, "retry_after": 3600}, True, {"status": "429", "retry_after": 3600}),
        ({"status": 429, "retry_after": 3600}, False, {"status": "429"}),  # a hub before `model_fallback.api` 4
        ({"status": 429}, True, {"status": "429"}),
        ({"status": 401, "retry_after": 30}, True, {"status": "401"}),  # only a 429 carries the wait
        ({"status": 429, "retry_after": True}, True, {"status": "429"}),
        ({"status": 429, "retry_after": -1}, True, {"status": "429"}),
        ({"status": 429, "retry_after": "60"}, True, {"status": "429"}),
    ],
)
def test_the_providers_retry_after_goes_with_the_observation_of_a_429(
    record: dict[str, Any], wait: bool, expected: dict[str, Any]
) -> None:
    """Review 2 of #903: the hub decides from the provider's wait whether the access is used up (E-71), so the
    observation of a `429` carries it towards a hub that takes it (`orders.WAIT_API`)."""
    body = orders.observation(SID, 3, record, "2026-12-11T10:00:00.000Z", wait=wait)
    assert body == {"session_id": SID, "seq": 3, "at": "2026-12-11T10:00:00.000Z", **expected}


def test_the_providers_retry_after_reaches_the_continuation(store_dsn: str) -> None:
    """FIX-02 amendment 2026-12-11: the `retry_after` of a refused request is kept for the continuation of the turn it
    ends (`model.retry.note`); a record without one keeps nothing."""

    async def body(env: Env) -> None:
        found, reader = await started(env, "subscription")
        sid = session_id()
        orders.memory(found.session_env.context).held[sid] = 5  # the order the gateway holds
        found.guest.emit(sid, "usage", record(OPUS, status=429, retry_after=37))
        await consume(found, reader)
        kept = getattr(found.session_env, retry.PROVIDER_WAITS)
        assert list(kept) == [sid]
        assert 30 < kept[sid][0] - found.session_env.wall() <= 37
        assert kept[sid][1] == 5  # the provider's time belongs to the access of that order

    run(store_dsn, body)


def test_an_answered_request_after_a_refusal_forgets_the_providers_wait(store_dsn: str) -> None:
    """Review 2 of #903 at db5b3da: a refused request that did not end the turn (a later request of it was answered)
    must not hold the continuation of a later, unrelated failure; a refusal after the answer is kept again, and a
    further refusal without an answer keeps the time it noted."""

    async def body(env: Env) -> None:
        found, reader = await started(env, "subscription")
        sid = session_id()
        found.guest.emit(sid, "usage", record(OPUS, status=429, retry_after=3600))
        found.guest.emit(sid, "usage", record(OPUS, input_tokens=10, output_tokens=5))  # answered: the turn went on
        await consume(found, reader)
        assert getattr(found.session_env, retry.PROVIDER_WAITS) == {}
        found.guest.emit(sid, "usage", record(OPUS, status=429, retry_after=37))
        found.guest.emit(sid, "usage", record(OPUS, status=529))  # refused again, no answer: the time stays
        await consume(found, reader)
        kept = getattr(found.session_env, retry.PROVIDER_WAITS)
        assert 30 < kept[sid][0] - found.session_env.wall() <= 37

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("status", "wait", "forgotten"),
    [
        (200, None, True),
        (399, None, True),
        (400, None, False),
        (529, None, False),
        (200, 5, False),
        (None, None, False),
        (True, None, False),
        ("200", None, False),
    ],
)
def test_only_an_answered_request_forgets_the_providers_wait(status: object, wait: object, forgotten: bool) -> None:
    env = SimpleNamespace(wall=lambda: 1000.0)
    retry.note(env, "s1", 60, 1)
    retry.answered(env, "s1", status, wait)
    assert (getattr(env, retry.PROVIDER_WAITS) == {}) is forgotten


def test_the_order_of_a_refusal_is_the_held_one_else_the_listed_one() -> None:
    """Review 1 of #903 at 330b9ae: when the gateway holds no order known to this daemon (after a restart until the
    next provisioning), the provider's wait is bound to the session's newest order the device state lists, so a later
    order can still release it; without either it stays unbound (and is never released early)."""
    sid = session_id(1)
    obeying = state(listed(1, on_entry("a", seq=7)))
    env = SimpleNamespace(context=SimpleNamespace(), desired=obeying)
    assert usage._order_of(env, sid) == 7
    orders.memory(env.context).held[sid] = 5
    assert usage._order_of(env, sid) == 5
    assert usage._order_of(SimpleNamespace(context=None, desired=obeying), sid) == 7
    assert usage._order_of(SimpleNamespace(context=None, desired=state(listed(1, None))), sid) is None
    older = state(listed(1, on_entry("a", seq=7)), subscriptions={"api": 5, "shared": [], "duplicates": []})
    assert usage._order_of(SimpleNamespace(context=None, desired=older), sid) is None  # a hub that sends no orders
