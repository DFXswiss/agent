"""U-HUB-costs-lists (03-api.md section 4.11b, contracts/changes/LISTS-COSTS.md): `limit` and `part` of the cost
monitoring, of a person's costs and of the AI value overview.

- `limit` alone: every list at most that long beside the numbers of the whole lists, every other figure unchanged;
- `part`: the pages of a list, joined, are the whole list in every order, also where a page ends between rows that tie
  on every amount; the total is that of the whole list on every page;
- the refusals of the parameters, the rights, a list without a row, a model that left the span;
- the amounts the hub computes in `double precision` are those of the exact expression;
- one snapshot without JIT compilation, and every request within 100 ms at volume (ADR-1191).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.consumption import prices
from agent_hub.costs import kept, openers, pages, read, routes, value
from agent_hub.crypto.encoding import format_time
from tests.platform.hub import statement_budget
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.credentials.login_timing import TRIES
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.test_org_owned_timing import AtHub

H = timedelta(hours=1)
BOUND_MS = 100.0
AMOUNTS = [(100, 10), (100, 20), (300, 20), (300, 20), (300, 20), (200, 5)]
"""`(computed, real)` per task: ties on the first amount, on the second and on both."""
CURSOR = "1_1_1_0193000d-0000-7000-8000-00000000000d"
DIGEST = "1_1_1_" + "0" * 32
LONG = "9" * 399
"""In front of a cursor: its first number has 400 digits."""
VOLUME_HOURS, VOLUME_SESSIONS, SESSION_HOURS, VOLUME_CHARGES = 92 * 24, 25, 3, 10_000
"""25 sessions with a VM around the clock for the longest span, a new task every three hours, and five times the charges
of the volume data set (`scripts/hub_test_volume.py`)."""
VOLUME_TASKS = VOLUME_HOURS // SESSION_HOURS * VOLUME_SESSIONS
VOLUME_SUBSCRIPTIONS, VOLUME_SERVED = 50, 10
"""The subscriptions of the AI value, half of them of each program, and those of them that served the organization."""


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


@pytest.fixture
def ai(costs: Costs) -> Value:
    return Value(costs)


def _sorts(keys: Any) -> list[str]:
    return [f"{key}_{direction}" for key in keys for direction in ("asc", "desc")]


def _walk(ask: Callable[..., dict[str, Any]], part: str, field: str, **params: str) -> list[dict[str, Any]]:
    """The rows of every page of two rows of the list; every page but the last is full and names the same total."""
    rows: list[dict[str, Any]] = []
    totals: set[int] = set()
    before: str | None = None
    while True:
        body = ask(part=part, limit="2", **params, **({} if before is None else {"before": before}))
        assert body["part"] == part
        rows += body[field]
        totals.add(body["total"])
        before = body["next_before"]
        if before is None:
            break
        assert len(body[field]) == 2
    assert totals == {len(rows)}
    return rows


@pytest.fixture
def spent(costs: Costs) -> Costs:
    """Six tasks shaped like `AMOUNTS`, three of them `writer`'s and three of one new person each, with a model each,
    one of them unknown."""
    for index, (computed, real) in enumerate(AMOUNTS):
        task, session = costs.session()
        if index % 2:
            costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", new_id(), task)
        model = f"vendor/m_{index}" if index < 5 else None
        costs.usage(
            session,
            model,
            input_tokens=10,
            output_tokens=5,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost_micro_usd=computed,
        )
        costs.charge_tokens(session, real, model)
    costs.charge_without_task(7, 3)
    costs.hub.clock.advance(1)
    return costs


def test_a_limit_shortens_the_lists_of_the_costs_and_no_figure(spent: Costs) -> None:
    whole = spent.overview(people="all", tasks="all")
    short = spent.overview(limit="2")
    for field in ("by_person", "top_tasks", "models"):
        assert (short[field], len(whole[field]) > 2) == (whole[field][:2], True)
    for field in ("totals", "by_type", "series", "models_count", "rates"):
        assert short[field] == whole[field]
    assert (short["totals"]["people"], short["people_more"]) == (4, 2)
    assert (short["totals"]["tasks"], short["tasks_more"], short["models_count"]) == (6, 4, 6)
    assert short["limits"] == {"people": 2, "tasks": 2, "models": 2}
    assert not [name for name in short if name.endswith("_truncated")]


def test_a_limit_shortens_the_lists_of_a_person_and_goes_on_with_before(spent: Costs) -> None:
    writer = spent.scene.writer.id
    whole = spent.person(writer)
    short = spent.person(writer, limit="2")
    assert (short["tasks"], short["models"]) == (whole["tasks"][:2], whole["models"][:2])
    assert (short["totals"], short["models_count"]) == (whole["totals"], 3)
    assert short["limits"] == {"tasks": 2, "models": 2}
    assert "models_truncated" not in short
    rest = spent.person(writer, limit="2", before=short["next"])
    assert (rest["tasks"], rest["next"]) == (whole["tasks"][2:], None)


def test_the_pages_of_the_costs_are_the_whole_lists_in_every_order(spent: Costs) -> None:
    lists = (
        (pages.PEOPLE, "by_person", read.PEOPLE_SORTS),
        (pages.TASKS, "top_tasks", read.TASK_SORTS),
        (pages.MODELS, "models", read.MODEL_SORTS),
    )
    for part, field, keys in lists:
        for sort in _sorts(keys):
            order = {f"{part}_sort": sort}
            whole = spent.overview(people="all", tasks="all", **order)[field]
            assert _walk(spent.overview, part, field, **order) == whole, (part, sort)
    page = spent.overview(part=pages.TASKS)
    whole = spent.overview()
    assert (page["top_tasks"], page["next_before"]) == (whole["top_tasks"], None)  # one page of `LIST_DEFAULT`
    head = ("org_id", "currency", "at", "period", "from", "to", "bucket", "time_zone", "recorded_since")
    assert {name: page[name] for name in head} == {name: whole[name] for name in head}


def test_the_pages_of_a_person_are_the_whole_lists_in_every_order(spent: Costs) -> None:
    writer = spent.scene.writer.id

    def ask(**params: str) -> dict[str, Any]:
        body = spent.person(writer, **params)
        assert body["user_id"] == writer
        return body

    for part, name, keys in ((pages.TASKS, "sort", read.TASK_SORTS), (pages.MODELS, "models_sort", read.MODEL_SORTS)):
        for sort in _sorts(keys):
            whole = ask(**{name: sort})[part]
            assert len(whole) == 3
            assert _walk(ask, part, part, **{name: sort}) == whole, (part, sort)


@pytest.mark.parametrize(("days", "bucket"), [(92, "day"), (7, "hour")])
def test_the_pages_of_the_longest_span_go_on_with_the_span_the_first_one_named(
    spent: Costs, days: int, bucket: str
) -> None:
    """A span of exactly the limit that starts at half past: the first page names it from the full hour on, half an hour
    longer than the limit, and every further page asks for that span (03-api.md section 4.11b)."""
    ai = Value(spent)
    end = ai.hour() + H + H / 2
    asked = {"period": "range", "bucket": bucket, "to": format_time(end)}
    asked["from"] = format_time(end - timedelta(days=days))
    named = {**asked, "from": format_time(end - H / 2 - timedelta(days=days))}
    person = partial(spent.person, spent.scene.writer.id)
    lists: list[tuple[Callable[..., dict[str, Any]], str, str]] = [
        (spent.overview, pages.PEOPLE, "by_person"),
        (spent.overview, pages.TASKS, "top_tasks"),
        (spent.overview, pages.MODELS, "models"),
        (person, pages.TASKS, "tasks"),
        (person, pages.MODELS, "models"),
        (ai.read, pages.PEOPLE, "people"),
        (ai.read, pages.TASKS, "tasks"),
        (ai.read, pages.MODELS, "models"),
    ]
    for read_list, part, field in lists:
        span = dict(asked)

        def ask(
            read_list: Callable[..., dict[str, Any]] = read_list, span: dict[str, str] = span, **params: str
        ) -> dict[str, Any]:
            body = read_list(**span, **params)
            span.update({"from": body["from"], "to": body["to"]})
            return body

        whole = read_list(**asked)[field]
        assert len(whole) > 2, field
        assert _walk(ask, part, field) == whole, field
        assert span == named


@pytest.fixture
def valued(ai: Value) -> tuple[Value, dict[str, str]]:
    """Five tasks of five people with tokens of five models, ties on every value, and four subscriptions, of which two
    cost the same; the parameters of their span."""
    top = ai.hour()
    for index, (tokens, api) in enumerate([(100, 10), (100, 20), (300, 20), (300, 20), (200, 5)]):
        task, session = ai.costs.session()
        if index:
            ai.costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", new_id(), task)
        ai.tokens(session, top - H, tokens, api, f"m-{index}" if index else "")
    for hours in (40, 40, 10, 5):
        record = ai.subscription(top - hours * H)
        ai.use(record, ai.org)
        ai.assign(record, "pro", top - 30 * H)
    ai.price("pro", 30_000_000, top - 30 * H)
    return ai, {"period": "range", "from": format_time(top - 24 * H), "to": format_time(top)}


def test_a_limit_shortens_the_lists_of_the_value_and_no_figure(valued: tuple[Value, dict[str, str]]) -> None:
    ai, span = valued
    whole, short = ai.read(people="all", tasks="all", **span), ai.read(limit="2", **span)
    for field in value.PARTS:
        assert (short[field], len(whole[field]) > 2) == (whole[field][:2], True)
    for field in ("totals", "api", "subscription", "factor", "tiers", "series", "models_count", "assumptions"):
        assert short[field] == whole[field]
    assert (short["tasks_more"], short["people_more"], short["subscription"]["subscriptions"]) == (3, 3, 4)
    assert short["limits"] == dict.fromkeys(("tasks", "people", "models", "subscriptions"), 2)
    assert not [name for name in short if name.endswith("_truncated")]


def test_the_pages_of_the_value_are_the_whole_lists_in_every_order(valued: tuple[Value, dict[str, str]]) -> None:
    ai, span = valued
    lists = (
        (pages.TASKS, value.TASK_SORTS),
        (pages.PEOPLE, value.PEOPLE_SORTS),
        (pages.MODELS, value.MODEL_SORTS),
    )
    for part, keys in lists:
        for sort in _sorts(keys):
            order = {f"{part}_sort": sort}
            whole = ai.read(people="all", tasks="all", **span, **order)[part]
            assert _walk(ai.read, part, part, **span, **order) == whole, (part, sort)
    whole = ai.read(**span)
    assert whole["subscriptions"][0]["cost_micro_usd"] == whole["subscriptions"][1]["cost_micro_usd"]
    assert _walk(ai.read, pages.SUBSCRIPTIONS, pages.SUBSCRIPTIONS, **span) == whole["subscriptions"]


def test_a_total_is_counted_up_to_its_bound(
    valued: tuple[Value, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    ai, span = valued
    monkeypatch.setattr(pages, "TOTAL_MAX", 2)
    for part in value.PARTS:
        assert ai.read(part=part, **span)["total"] == 3


def test_a_model_that_left_the_span_loses_no_row(spent: Costs) -> None:
    """The cursor names the digest of a model that is no longer listed: the models with exactly its values repeat,
    those after it follow."""
    ask = {"part": pages.MODELS, "models_sort": "computed_desc"}
    whole = _walk(spent.overview, pages.MODELS, "models", models_sort="computed_desc")
    before = spent.overview(limit="1", **ask)["next_before"]
    gone = f"{before.rpartition('_')[0]}_{'0' * 32}"
    assert spent.overview(before=before, **ask)["models"] == whole[1:]
    assert spent.overview(before=gone, **ask)["models"] == whole


def test_the_pages_of_an_organization_without_costs(ai: Value) -> None:
    costs, writer = ai.costs, ai.scene.writer.id
    for part, field in ((pages.PEOPLE, "by_person"), (pages.TASKS, "top_tasks"), (pages.MODELS, "models")):
        body = costs.overview(part=part)
        assert (body[field], body["next_before"], body["total"]) == ([], None, 0)
    for part in read.PERSON_PARTS:
        body = costs.person(writer, part=part)
        assert (body[part], body["next_before"], body["total"]) == ([], None, 0)
    for part in value.PARTS:
        body = ai.read(part=part)
        assert (body[part], body["next_before"], body["total"]) == ([], None, 0)


def _refused(response: httpx.Response, pointer: str) -> None:
    expected = {"error": "request_invalid", "detail": {"pointers": [pointer]}}
    assert (response.status_code, response.json()) == (400, expected)


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"part": "series"}, "/part"),
        ({"part": ""}, "/part"),
        ({"limit": ""}, "/limit"),
        ({"limit": "0"}, "/limit"),
        ({"limit": "201"}, "/limit"),
        ({"limit": "9" * 5000}, "/limit"),
        ({"part": "tasks", "limit": "9" * 5000}, "/limit"),
        ({"part": "tasks", "limit": "many"}, "/limit"),
        ({"part": "tasks", "limit": ""}, "/limit"),
        ({"part": "tasks", "before": ""}, "/before"),
        ({"part": "tasks", "before": "1_2_3"}, "/before"),
        ({"part": "tasks", "before": DIGEST}, "/before"),
        ({"part": "models", "before": CURSOR}, "/before"),
        ({"part": "tasks", "before": LONG + CURSOR}, "/before"),
        ({"part": "models", "before": LONG + DIGEST}, "/before"),
    ],
)
def test_a_parameter_out_of_form_is_refused(ai: Value, params: dict[str, str], pointer: str) -> None:
    _refused(ai.costs.get(contract=False, params=params), pointer)
    _refused(ai.costs.get_person(ai.scene.writer.id, contract=False, params=params), pointer)
    _refused(ai.get(contract=False, params=params), pointer)


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"before": CURSOR}, "/before"),
        ({"people": "all", "limit": "10"}, "/people"),
        ({"tasks": "all", "part": "people"}, "/tasks"),
    ],
)
def test_a_whole_list_and_a_page_exclude_each_other(ai: Value, params: dict[str, str], pointer: str) -> None:
    _refused(ai.costs.get(contract=False, params=params), pointer)
    _refused(ai.get(contract=False, params=params), pointer)


@pytest.mark.parametrize("place", range(3))
@pytest.mark.parametrize("digits", [31, 400, 5000])
def test_a_long_number_in_the_cursor_of_a_person_is_refused(ai: Value, place: int, digits: int) -> None:
    """`before` without `part`, as before this change: the tasks go on after a cursor the hub wrote."""
    numbers = ["1", "1", "1"]
    numbers[place] = "9" * digits
    before = "_".join((*numbers, CURSOR.rpartition("_")[2]))
    _refused(ai.costs.get_person(ai.scene.writer.id, contract=False, params={"before": before}), "/before")


def test_the_lists_of_another_route_are_refused(ai: Value) -> None:
    _refused(ai.costs.get(contract=False, params={"part": "subscriptions"}), "/part")
    _refused(ai.costs.get_person(ai.scene.writer.id, contract=False, params={"part": "people"}), "/part")


def test_who_reads_a_page(ai: Value) -> None:
    """Every member reads the pages; the subscriptions are an admin's, as in the whole answer; a stranger learns
    nothing of the organization."""
    scene = ai.scene
    asked = {"part": pages.TASKS}
    for response in (
        ai.costs.get(scene.reader, params=asked),
        ai.costs.get_person(scene.writer.id, scene.reader, params=asked),
        ai.get(scene.reader, params=asked),
        ai.get(scene.admin, params={"part": pages.SUBSCRIPTIONS}),
    ):
        assert response.status_code == 200, response.text
    refused = ai.get(scene.reader, contract=False, params={"part": pages.SUBSCRIPTIONS})
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    for response in (
        ai.costs.get(scene.stranger, contract=False, params=asked),
        ai.costs.get_person(scene.writer.id, scene.stranger, contract=False, params=asked),
        ai.get(scene.stranger, contract=False, params={"part": pages.SUBSCRIPTIONS}),
    ):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_the_fast_amount_of_an_hour_row_is_the_exact_one(costs: Costs) -> None:
    """`kept.AMOUNT` computes in `double precision` only what rounds to the micro-USD of `prices.AMOUNT_SQL`: at
    products of exactly a half, next to it, beyond the safe bound and with the price of another resource. The prices the
    migrations entered are compared as well."""
    now = costs.now()
    costs.price("vcpu", "1.8", now)  # half a micro-USD per vCPU-ms: every odd quantity is a half
    costs.price("memory", "0.000000000001", now)
    costs.price("disk", "0.022902171234", now)
    costs.price("mac", "1000", now)
    costs.price("egress", "0.09", now)
    quantities = [*range(300), *(10**power + step for power in range(4, 16) for step in range(-3, 4)), 2**53 - 1]
    with costs.hub.pool.connection() as connection:
        entered = connection.execute("SELECT count(*)::int FROM hub.market_price").fetchone()
        assert entered is not None
        found = connection.execute(
            f"SELECT count(*), count(DISTINCT p.resource), count(*) FILTER (WHERE {kept.AMOUNT} IS DISTINCT FROM"
            f" {prices.AMOUNT_SQL}) FROM (SELECT q AS quantity, s AS source, s AS resource"
            f" FROM unnest(%s::bigint[]) AS q, unnest(%s::text[]) AS s) r CROSS JOIN {kept.RATES_PER_UNIT} p",
            (quantities, list(prices.PRICED)),
        ).fetchone()
    assert found == (len(quantities) * len(prices.PRICED) * entered[0], len(prices.PRICED), 0)


def test_the_snapshot_of_a_read_compiles_nothing(costs: Costs) -> None:
    with costs.hub.pool.connection() as connection, connection.transaction():
        routes._snapshot(connection)
        names = ("transaction_isolation", "jit", "max_parallel_workers_per_gather", "work_mem")
        shown = [connection.execute(f"SHOW {name}").fetchone() for name in names]
    assert shown == [("repeatable read",), ("off",), ("0",), (routes.WORK_MEM,)]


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
def one_for_all(many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Value:
    """`many` with `PERSON` responsible for every task."""
    with statement_budget.fixture_setup("one_for_all"):
        owner.execute("UPDATE hub.task SET assignee_id = %s", (PERSON,))
    quiet(migrated_db, "hub.task")
    return many


HALF = 45
"""The per cent of the tasks `PERSON` has in `one_for_half`: just below half, where the fewer tasks are the most."""


@pytest.fixture
def one_for_half(many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Value:
    """`many` with `PERSON` responsible for `HALF` per cent of the tasks and a second person for the others."""
    second = PERSON[:-1] + "2"
    with statement_budget.fixture_setup("one_for_half"):
        owner.execute(
            "UPDATE hub.task SET assignee_id = CASE WHEN number %% 100 < %s THEN %s::uuid ELSE %s::uuid END",
            (HALF, PERSON, second),
        )
    quiet(migrated_db, "hub.task")
    return many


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
    zones and over 30 days, each within the bound; the figures beside a shortened list are those of the whole
    span."""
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
    print(worst)
    assert max(worst.values()) <= BOUND_MS, worst


def _choices(parts: tuple[str, ...], *whole: dict[str, str]) -> list[dict[str, str]]:
    return [{}, {"limit": "10"}, *whole, *({"part": part, "limit": "200"} for part in parts)]


WHOLE = {"people": "all", "tasks": "all"}


@pytest.mark.timing
def test_every_request_at_volume_stays_within_100_ms(many: Value) -> None:
    """The three routes whole, with a limit, with every person and task, and the first and a later page of each of their
    lists. A statement over 100 ms fails the test as well (`tests/platform/hub/statement_budget.py`)."""
    span = {"period": "range", "from": format_time(many.hour() - VOLUME_HOURS * H), "to": format_time(many.hour())}
    listed = [many.read(part=part, limit="1", **span)["total"] for part in value.PARTS]
    assert listed == [pages.TOTAL_MAX + 1, 31, 61, VOLUME_SUBSCRIPTIONS]
    _slowest(many, many.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)
    _slowest(many, many.read, _choices(value.PARTS, WHOLE), VOLUME_TASKS)
    own = len(range(1, VOLUME_TASKS + 1, 31))
    _slowest(many, partial(many.costs.person, PERSON), _choices(read.PERSON_PARTS), own)


@pytest.mark.timing
def test_the_value_and_its_settings_answer_within_100_ms_with_both_programs_at_the_cap(
    many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Beside `many` as many records of the organization as one settings write assigns (`ASSIGNMENTS_MAX`), half of each
    program: the write of every tier and every one of them, each time all changed, the read of the settings and the
    overview with all of them, every single request measured at the hub (ADR-1191 section 2, `AtHub`) and every
    statement by the budget."""
    kinds = tuple(value.PLANS)
    created = many.hour() - 40 * 24 * H
    with statement_budget.fixture_setup("the records of a write at the cap"):
        owner.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            f" updated_at, created_at, is_primary) SELECT {_named(7, 'n')}, %s, 'org', (%s::text[])[1 + n %% 2], 1, 1,"
            " 'h', '\\x00'::bytea, decode(repeat('00', 64), 'hex'), %s, %s, false"
            " FROM generate_series(1, %s::int) AS n",
            (many.org, list(kinds), created, created, routes.ASSIGNMENTS_MAX),
        )
    quiet(migrated_db, "hub.credential")
    named = [
        (str(row[0]), value.PLANS[row[1]])
        for row in owner.execute(
            "SELECT id, kind FROM hub.credential WHERE owner_id = %s AND created_at = %s ORDER BY id",
            (many.org, created),
        ).fetchall()
    ]
    assert len(named) == routes.ASSIGNMENTS_MAX
    bodies = [
        {
            "prices": [{"tier": tier, "monthly_price_micro_usd": 30_000_000 + turn} for tier in value.TIERS],
            "assignments": [
                {"subscription_id": record, "tier": plans[(index + turn) % len(plans)]}
                for index, (record, plans) in enumerate(named)
            ],
        }
        for turn in range(2)
    ]
    everything = {"prices": len(value.TIERS), "assignments": routes.ASSIGNMENTS_MAX}

    def write(turn: int) -> None:
        assert many.settings(bodies[turn % 2])["written"] == everything

    def stored() -> None:
        response = many.stored()
        assert (response.status_code, len(response.json()["prices"])) == (200, len(value.TIERS)), response.text

    def overview(**choice: str) -> None:
        body = many.read(period="30d", **choice)
        assert "part" in choice or body["subscription"]["subscriptions"] > routes.ASSIGNMENTS_MAX

    hub = AtHub(many.costs, monkeypatch)
    took = {
        "PUT settings": max(hub.once(partial(write, turn)) for turn in range(2 * TRIES)),
        "GET settings": hub.slowest(stored),
        "GET value": hub.slowest(overview),
        "GET value, all": hub.slowest(partial(overview, **WHOLE)),
        "GET value, subscriptions": hub.slowest(partial(overview, part=pages.SUBSCRIPTIONS, limit="200")),
    }
    print({name: f"{seconds * 1000:.1f} ms" for name, seconds in took.items()})
    assert max(took.values()) * 1000 <= BOUND_MS, took


@pytest.mark.timing
def test_a_person_responsible_for_every_task_is_read_within_100_ms(one_for_all: Value) -> None:
    ask = partial(one_for_all.costs.person, PERSON)
    _slowest(one_for_all, ask, _choices(read.PERSON_PARTS), VOLUME_TASKS)
    _slowest(one_for_all, one_for_all.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)


@pytest.mark.timing
def test_a_person_responsible_for_half_of_the_tasks_is_read_within_100_ms(one_for_half: Value) -> None:
    """The slowest share of a person: with more tasks than half, the hub takes the others' tasks off the whole."""
    own = sum(number % 100 < HALF for number in range(1, VOLUME_TASKS + 1))
    _slowest(one_for_half, partial(one_for_half.costs.person, PERSON), _choices(read.PERSON_PARTS), own)


@pytest.mark.timing
def test_tasks_without_an_assignee_are_read_within_100_ms(without_assignee: Value) -> None:
    """The person of every task is its opener, which the hub keeps with the task (ADR-1010 section 3): the reads look
    no event up."""
    ai = without_assignee
    _slowest(ai, ai.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)
    _slowest(ai, ai.read, _choices(value.PARTS, WHOLE), VOLUME_TASKS)
    own = len(range(1, VOLUME_TASKS + 1, 31))
    _slowest(ai, partial(ai.costs.person, PERSON), _choices(read.PERSON_PARTS), own)


@pytest.mark.timing
def test_the_job_of_the_openers_holds_the_audit_lock_briefly(
    without_assignee: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every audited write of the hub waits while `costs.openers` holds the audit lock. Each of its writes, from before
    the lock to after the commit, stays within the bound when no task at volume has its opener, and so does each read
    before it."""
    with statement_budget.fixture_setup("no task has its opener"):
        owner.execute("UPDATE hub.task SET opener_id = NULL")
    quiet(migrated_db, "hub.task")
    took: dict[str, list[float]] = {"read": [], "write": []}
    enter = openers.enter
    writes: list[int] = []

    def entered(connection: psycopg.Connection[Any], found: Any) -> int:
        writes.append(enter(connection, found))
        return writes[-1]

    @contextmanager
    def timed(pool: Any) -> Iterator[psycopg.Connection[Any]]:
        before = len(writes)
        with pool.connection() as connection:
            started = time.perf_counter()
            with connection.transaction():
                yield connection
            took["write" if len(writes) > before else "read"].append((time.perf_counter() - started) * 1000)

    monkeypatch.setattr(openers, "transaction", timed)
    monkeypatch.setattr(openers, "enter", entered)
    assert openers.run(without_assignee.costs.hub.app.state.hub, sleep=lambda _seconds: None) == 2 * VOLUME_TASKS
    assert len(took["write"]) == len(writes) >= 2 * VOLUME_TASKS // openers.ROWS
    for name, times in took.items():
        times.sort()
        print(f"{name}: {len(times)}, median {times[len(times) // 2]:.1f} ms, slowest {times[-1]:.1f} ms")
    assert max(took["read"] + took["write"]) <= BOUND_MS
