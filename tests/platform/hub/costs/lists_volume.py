"""The volume of the timing tests of `limit` and `part` (U-HUB-costs-lists): the seeded organization `many`, the same
without an assignee, the choices of a request and the measurement of each of them. The files `test_lists_*timing.py` and
`test_openers_timing.py` share it and hold one test each, so each file stays within one part of the job `timing`
(`scripts/affected_tests.py`, `TIMING_SECONDS`)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.costs import kept, openers
from agent_hub.crypto.encoding import format_time
from tests.platform.hub import statement_budget
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.outcome_support import all_measured

H = timedelta(hours=1)
BOUND_MS = 100.0
VOLUME_HOURS, VOLUME_SESSIONS, SESSION_HOURS, VOLUME_CHARGES = 92 * 24, 25, 3, 10_000
"""25 sessions with a VM around the clock for the longest span, a new task every three hours, and five times the charges
of the volume data set (`scripts/hub_test_volume.py`)."""
VOLUME_TASKS = VOLUME_HOURS // SESSION_HOURS * VOLUME_SESSIONS
VOLUME_SUBSCRIPTIONS, VOLUME_SERVED = 50, 10
"""The subscriptions of the AI value, half of them of each program, and those of them that served the organization."""


@pytest.fixture
def ai(bill: Bill) -> Value:
    return Value(Costs(bill))


def _named(kind: int, number: str) -> str:
    """SQL: the ID number `number` (SQL) of the rows of one kind."""
    return f"('01930000-0000-7000-900{kind}-' || lpad(to_hex({number}), 12, '0'))::uuid"


def _subscribed(owner: psycopg.Connection[Any], values: dict[str, Any]) -> None:
    """`VOLUME_SUBSCRIPTIONS` subscriptions, created two days apart, of two tiers per program with a price change each.
    Every second one is an `openai_subscription` record of the organization, the others are further
    `claude_subscription` records of a member. The last `VOLUME_SERVED` served a session in every hour of the longest
    span and have no use mirror; the member's others are released for the organization by theirs."""
    values = {**values, "subscriptions": VOLUME_SUBSCRIPTIONS, "released": VOLUME_SUBSCRIPTIONS - VOLUME_SERVED}
    held = "CASE WHEN n %% 2 = 0 THEN %(org)s::uuid ELSE %(owner)s::uuid END"
    owner.execute(
        "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig, updated_at,"
        f" created_at, is_primary) SELECT {_named(6, 'n')}, {held}, CASE WHEN n %% 2 = 0 THEN 'org' ELSE 'user' END,"
        " CASE WHEN n %% 2 = 0 THEN 'openai_subscription' ELSE 'claude_subscription' END, 1, 1, 'h', '\\x00'::bytea,"
        " decode(repeat('00', 64), 'hex'), t.at, t.at, false FROM generate_series(1, %(subscriptions)s::int) AS n,"
        " LATERAL (SELECT %(top)s - 2 * n * interval '1 day' AS at) AS t",
        values,
    )
    all_measured(owner.execute)
    owner.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        f" SELECT {_named(6, 'n')}, %(owner)s, false, jsonb_build_array(%(org)s::text), %(top)s"
        " FROM generate_series(1, %(released)s::int, 2) AS n",
        values,
    )
    owner.execute(
        "INSERT INTO hub.subscription_tier_assignment (org_id, credential_id, set_at, tier, set_by)"
        f" SELECT %(org)s, {_named(6, 'n')}, %(top)s, (ARRAY['openai_plus', 'pro', 'openai_pro_200', 'max_5x'])"
        "[1 + n %% 4], %(owner)s FROM generate_series(1, %(subscriptions)s::int) AS n",
        values,
    )
    owner.execute(
        "INSERT INTO hub.subscription_tier_price (org_id, tier, valid_from, monthly_price_micro_usd, set_by)"
        " SELECT %(org)s, tier, %(top)s - days * interval '1 day', 20000000 + 100000 * days, %(owner)s"
        " FROM unnest(ARRAY['pro', 'max_5x', 'openai_plus', 'openai_pro_200']) AS tier,"
        " unnest(ARRAY[60, 10]) AS days",
        values,
    )
    owner.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
        f" SELECT {_named(6, 'n')}, {held}, %(owner)s, %(org)s, {_named(3, 'n')}, %(top)s - h * interval '1 hour',"
        " 1, 10, 0, 0, 0 FROM generate_series(%(released)s::int + 1, %(subscriptions)s::int) AS n,"
        " generate_series(1, %(hours)s::int) AS h",
        values,
    )


@pytest.fixture
def many(ai: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Value:
    """`VOLUME_TASKS` (18,400) tasks of 31 people and `VOLUME_CHARGES` charges, beside as many tasks without a cost. A
    session hour has its five rows: the tokens and what `record.add_reserved` writes for a VM the session held in that
    hour (`held`, `vcpu`, `memory`, `disk`) - 55,200 session hours and 276,000 rows in 92 days, 90,000 of them in the
    last 30. The rows are stored as a migration or a restore leaves them, and the job sums them (`costs.days`). The
    subscriptions of the AI value stand beside them (`_subscribed`).

    The hub's limit of 600 requests a minute per person is lifted: a test here sends more of them by one person while
    the test's clock stands still, and it is not what these tests are about."""
    monkeypatch.setattr(ai.costs.hub.app.state.hub.limiter, "hit", lambda _kind, _identity: None)
    values = {
        "org": ai.org,
        "wg": ai.scene.wg,
        "owner": ai.scene.writer.id,
        "device": ai.scene.device.id,
        "top": ai.hour(),
        "tasks": VOLUME_TASKS,
        "charges": VOLUME_CHARGES,
        "hours": VOLUME_HOURS,
        "length": SESSION_HOURS,
        "width": VOLUME_SESSIONS,
    }

    with statement_budget.fixture_setup("many"):
        owner.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
            f" assignee_id) SELECT {_named(1, 'n')}, %(org)s, %(wg)s, %(owner)s, 'idle', %(top)s, %(top)s, %(top)s,"
            f" 100000 + n, CASE WHEN n %% 31 > 0 THEN {_named(2, 'n %% 31')} END"
            " FROM generate_series(1, 2 * %(tasks)s::int) AS n",
            values,
        )
        owner.execute("SET agent_hub.restoring = 'on'")
        owner.execute(
            "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, quantity,"
            f" value_micro_usd) SELECT %(top)s - h * interval '1 hour', {_named(3, 'n')}, {_named(1, 'n')}, %(org)s,"
            " %(wg)s, 'tokens', CASE WHEN n %% 50 = 0 THEN '' ELSE 'm-' || (n + h) %% 60 END, 1000 * (n %% 70 + 1),"
            " 500 * (n %% 5 + 1) FROM generate_series(1, %(hours)s::int) AS h, generate_series(1, %(width)s::int) AS s,"
            " LATERAL (SELECT ((h - 1) / %(length)s) * %(width)s + s AS n) AS x",
            values,
        )
        owner.execute(
            "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, price_id, quantity)"
            " SELECT c.hour, c.session_id, c.task_id, c.org_id, c.wg_id, v.source, coalesce(m.id, 0),"
            " v.capacity * (60000 * (1 + (c.quantity / 1000) %% 60) - c.quantity %% 7)"
            " FROM hub.cost_hour c CROSS JOIN (VALUES ('held', 1), ('vcpu', 1), ('memory', 2048), ('disk', 15))"
            " AS v (source, capacity) LEFT JOIN hub.market_price m ON m.resource = v.source"
            " WHERE c.org_id = %(org)s AND c.source = 'tokens'",
            values,
        )
        owner.execute("RESET agent_hub.restoring")
        owner.execute(
            "INSERT INTO hub.usage_counter (session_id, cost_basis, updated_at) SELECT DISTINCT c.session_id,"
            " 'provider', now() FROM hub.cost_hour c",
        )
        owner.execute(
            "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
            f" amount_micro_usd, price_version, quantity) SELECT {_named(4, 'n')}, %(org)s, %(wg)s,"
            f" {_named(1, '1 + n %% %(tasks)s::int')}, {_named(3, '1 + n %% %(tasks)s::int')}, %(device)s, 1000000 + n,"
            " 'runtime', %(top)s - (1 + n %% %(hours)s::int) * interval '1 hour', 100 * (n %% 4 + 1), 1,"
            " '{\"runtime_ms\": 1000}'::jsonb FROM generate_series(1, %(charges)s::int) AS n",
            values,
        )
        _subscribed(owner, values)
        kept.run(ai.costs.hub.app.state.hub, sleep=lambda _seconds: None)
        state = owner.execute("SELECT state, drifts FROM hub.cost_day_org WHERE org_id = %s", (ai.org,)).fetchone()
        assert state == ("ready", 0)
    sums = (f"cost_day{name}" for name in ("", "_task", "_task_hours", "_session", "_model", "_task_model"))
    used = ("credential", *(f"subscription_{name}" for name in ("use", "usage", "tier_assignment", "tier_price")))
    quiet(migrated_db, *(f"hub.{name}" for name in ("task", "cost_hour", "charge", "usage_counter", *sums, *used)))
    return ai


PERSON = "01930000-0000-7000-9002-000000000001"
"""One of the 31 people of `many`, with every 31st task."""


@pytest.fixture
def without_assignee(many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Value:
    """`many` with no assignee at all: one `task.meta` event per task by the person who was its assignee, and every
    opener entered by the job (`costs.openers`), as the hub writes it with a new task."""
    with statement_budget.fixture_setup("without_assignee"):
        owner.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,"
            " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT t.wg_id, s.last + t.number,"
            " ('01930000-0000-7000-9005-' || lpad(to_hex(t.number), 12, '0'))::uuid, 'wg', t.org_id, t.wg_id, t.id,"
            " coalesce(t.assignee_id, t.owner_id), 'user', 'task.meta', '', 1, t.created_at, 0, '{}',"
            " '\\x00'::bytea, %s, 1, t.created_at FROM hub.task t CROSS JOIN"
            " (SELECT coalesce(max(e.scope_seq), 0) AS last FROM hub.event e) s WHERE t.number > 100000",
            (bytes(64),),
        )
        owner.execute("UPDATE hub.task SET assignee_id = NULL")
        openers.run(many.costs.hub.app.state.hub, sleep=lambda _seconds: None)
        entered = owner.execute("SELECT count(opener_id) FROM hub.task WHERE number > 100000").fetchone()
        assert entered == (2 * VOLUME_TASKS,)
    quiet(migrated_db, "hub.task", "hub.event")
    return many


def _with_later(
    ask: Callable[..., dict[str, Any]], span: dict[str, str], choice: dict[str, str]
) -> Iterator[dict[str, str]]:
    """The choice and, for a page and for a person's tasks, the same after the first ten rows; only a list of at most
    ten rows has no such page."""
    yield choice
    if choice and "part" not in choice:
        return
    first = ask(**span, **(choice | {"limit": "10"}))
    before = first["next_before"] if "part" in choice else first.get("next")
    assert before is not None or "part" not in choice or first["total"] <= 10, choice
    if before is not None:
        yield choice | {"before": before}


def _slowest(ai: Value, ask: Callable[..., dict[str, Any]], choices: list[dict[str, str]], tasks: int) -> None:
    """Ten requests of every choice, and of a later page of its list (`_with_later`), over the longest span in two
    zones and over 30 days, each printed and judged by no test (ADR-3753); the figures beside a shortened list are
    those of the whole span."""
    top = ai.hour()
    long = {"period": "range", "from": format_time(top - VOLUME_HOURS * H), "to": format_time(top)}
    worst: dict[str, float] = {}
    for span in (long, long | {"tz": "Europe/Zurich"}, {"period": "30d"}):
        for choice in (asked for wanted in choices for asked in _with_later(ask, span, wanted)):
            took: list[float] = []
            with contracts_after():
                for _ in range(10):
                    started = time.perf_counter()
                    body = ask(**span, **choice)
                    took.append((time.perf_counter() - started) * 1000)
            worst[f"{span} {choice}"] = max(took)
            if span["period"] == "range" and "part" not in choice:
                assert body["totals"]["tasks"] == tasks
    print(worst)  # reported, never judged: the 100 ms rule is the measurement's alone (ADR-3753)


def _choices(parts: tuple[str, ...], *whole: dict[str, str]) -> list[dict[str, str]]:
    return [{}, {"limit": "10"}, *whole, *({"part": part, "limit": "200"} for part in parts)]


WHOLE = {"people": "all", "tasks": "all"}
