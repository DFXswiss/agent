"""U-HUB-costs-orders (ADR-1010 section 5, 03-api.md section 4.11b): every list order of the cost monitoring is total.

Every order is the sort key in the chosen direction, then the computed amount (descending), the real amount
(descending) and the ID (ascending); the tokens of no known model are always the last model. Each test builds a scene
whose rows tie on every sort key: the next tie-break runs AGAINST the order of the IDs (the larger ID has the larger
amount, so the ID alone would put the pair the other way round), and rows that tie on every amount pin the final ID
tie-break. For every key and direction the WHOLE list is compared with that order, computed here from the scene's own
figures, and a person's tasks are paged across every tie with the cursor. `_ties` checks that the scene really reaches
each tie-break level of each key, so a later change of the scene cannot make a check vacuous.

- the people of the overview: `people_sort` x {computed, real, tasks} x {asc, desc};
- the tasks of the overview: `tasks_sort` x {computed, real, number} x {asc, desc};
- a person's tasks: `sort` x {computed, real, number} x {asc, desc}, whole and in pages of one and two tasks;
- the models of the overview and of a person: `models_sort` x {computed, real, tokens} x {asc, desc};
- the rates: market prices by start (newest first), then resource; token bases and price list versions ascending, also
  when PostgreSQL removes their duplicates by hashing.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.costs import kept, periods, read, record
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.orgs.support import new_id

Row = dict[str, Any]
FIELD = {
    "computed": "computed_micro_usd",
    "real": "real_micro_usd",
    "tasks": "tasks",
    "number": "number",
    "tokens": "tokens",
}
"""The field of an answer row each sort key orders by."""
LEVELS = {
    "computed": {"real", "id"},
    "real": {"computed", "id"},
    "tasks": {"computed", "real", "id"},
    "tokens": {"computed", "real", "id"},
    "number": set(),
}
"""The tie-break levels a scene must reach under each key (`_ties`): the key itself is no tie-break of its own, and
task numbers never tie."""
TIED = 9
"""Rows that tie on every amount. Fewer than eight would pass without the final ID tie-break: PostgreSQL sorts so few
rows by insertion, which keeps ties in the order they arrive in, and they arrive grouped by their ID."""
AMOUNTS = [(100, 10), (100, 20), *[(300, 20)] * TIED, (200, 5)]
"""`(computed, real)` by the rank of the ID: 0/1 tie on the computed amount, the larger ID has the larger real amount;
1/2 tie on the real amount, the larger ID has the larger computed amount; 2 to 10 tie on both; the last sets the
directions apart."""
TOP = [*range(2, 2 + TIED), 2 + TIED, 1, 0]
"""The ranks of `AMOUNTS` in the default order (computed descending)."""


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


def _delta(cost: int) -> dict[str, int]:
    return {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_tokens": 2,
        "cache_write_tokens": 0,
        "cost_micro_usd": cost,
    }


def _sorts(keys: Iterable[str]) -> list[tuple[str, str]]:
    return [(key, direction) for key in keys for direction in ("asc", "desc")]


def _reference(rows: Iterable[Row], key: str, direction: str, ident: str) -> list[Any]:
    """The IDs of `rows` in the documented order (module docstring)."""
    sign = 1 if direction == "asc" else -1

    def order(row: Row) -> tuple[Any, ...]:
        return (
            row[ident] is None,  # the tokens of no known model last
            sign * row[FIELD[key]],
            -row["computed_micro_usd"],
            -row["real_micro_usd"],
            row[ident] or "",
        )

    return [row[ident] for row in sorted(rows, key=order)]


def _ties(rows: Iterable[Row], key: str, ident: str) -> set[str]:
    """The tie-break levels `rows` reach under `key`, each only where it runs against the order of the IDs: `computed`
    (equal key, the larger ID has the larger computed amount), `real` (equal key and computed amount, the larger ID has
    the larger real amount), `id` (equal key and both amounts)."""
    found: set[str] = set()
    known = [row for row in rows if row[ident] is not None]
    for low, high in (sorted(pair, key=lambda row: row[ident]) for pair in itertools.combinations(known, 2)):
        if low[FIELD[key]] != high[FIELD[key]]:
            continue
        computed = (low["computed_micro_usd"], high["computed_micro_usd"])
        real = (low["real_micro_usd"], high["real_micro_usd"])
        if computed[1] > computed[0]:
            found.add("computed")
        elif computed[1] == computed[0] and real[1] > real[0]:
            found.add("real")
        elif computed[1] == computed[0] and real[1] == real[0]:
            found.add("id")
    return found


def _check(
    failures: list[str],
    name: str,
    rows: list[Row],
    *,
    sort: tuple[str, str],
    ident: str,
    figures: Mapping[Any, tuple[int, ...]],
    fields: tuple[str, ...],
) -> None:
    """Records in `failures` where the whole list `rows` of the order `sort` (key, direction) is not the documented
    order, does not hold exactly the scene's rows with their figures, or the scene misses a tie-break level of the
    key."""
    key, direction = sort
    label = f"{name} {key}_{direction}"
    found_figures = {row[ident]: tuple(row[field] for field in fields) for row in rows}
    if found_figures != dict(figures) or len(rows) != len(figures):
        failures.append(f"{label}: rows {rows} are not the scene's {dict(figures)}")
        return
    if missing := LEVELS[key] - _ties(rows, key, ident):
        failures.append(f"{label}: the scene reaches no tie on {sorted(missing)}")
    if len({row[FIELD[key]] for row in rows if row[ident] is not None}) < 2:
        failures.append(f"{label}: the scene does not set the directions apart")
    if (found := [row[ident] for row in rows]) != (expected := _reference(rows, key, direction, ident)):
        failures.append(f"{label}: {found} != {expected}")


def _ranked(costs: Costs, count: int) -> list[tuple[str, str]]:
    """`count` new tasks of `writer` with one session each, `(task, session)` sorted by the task's ID."""
    return sorted(costs.session() for _ in range(count))


def _book(costs: Costs, sessions: list[tuple[str, int, int]]) -> None:
    """The computed and real amounts of each `(session, computed, real)`, booked in the reverse order, so the order of
    the rows on disk runs against the order of the IDs as well."""
    for session, computed, real in reversed(sessions):
        costs.usage(session, **_delta(computed))
        if real:
            costs.charge(session, real)
    costs.hub.clock.advance(1)  # the span ends at the clock (exclusive): the last charge lies before it


def test_every_order_of_the_people(costs: Costs) -> None:
    """`people_sort`: people (synthetic assignees, so their IDs are known) shaped like `AMOUNTS`; the last has two
    tasks, so the order by the number of tasks has two directions."""
    shares = [[amounts] for amounts in AMOUNTS[:-1]] + [[(150, 5), (50, 0)]]
    people = sorted(new_id() for _ in shares)
    booked = []
    for user, items in zip(people, shares, strict=True):
        for computed, real in items:
            task, session = costs.session()
            costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", user, task)
            booked.append((session, computed, real))
    _book(costs, booked)
    figures = {
        user: (sum(c for c, _r in items), sum(r for _c, r in items), len(items))
        for user, items in zip(people, shares, strict=True)
    }
    failures: list[str] = []
    for key, direction in _sorts(read.PEOPLE_SORTS):
        rows = costs.overview(people="all", people_sort=f"{key}_{direction}")["by_person"]
        fields = ("computed_micro_usd", "real_micro_usd", "tasks")
        _check(failures, "people", rows, sort=(key, direction), ident="user_id", figures=figures, fields=fields)
    default = [row["user_id"] for row in costs.overview(people="all")["by_person"]]
    assert default == [people[rank] for rank in TOP]  # computed_desc
    assert failures == []


def test_every_order_of_the_tasks_and_every_page(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> None:
    """`tasks_sort` of the overview and `sort` of a person's tasks: six tasks of `writer` shaped like `AMOUNTS`; a
    person's tasks whole and in pages of one and of two tasks, so a cursor lies on every tie."""
    created = _ranked(costs, len(AMOUNTS))
    _book(costs, [(session, c, r) for (_task, session), (c, r) in zip(created, AMOUNTS, strict=True)])
    numbers = {task: int(costs.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0]) for task, _s in created}
    figures = {task: (c, r, numbers[task]) for (task, _s), (c, r) in zip(created, AMOUNTS, strict=True)}
    fields = ("computed_micro_usd", "real_micro_usd", "number")
    writer = costs.scene.writer.id
    failures: list[str] = []
    for order in _sorts(read.TASK_SORTS):
        sort = "_".join(order)
        given: dict[str, Any] = {"sort": order, "ident": "task_id", "figures": figures, "fields": fields}
        rows = costs.overview(tasks="all", tasks_sort=sort)["top_tasks"]
        _check(failures, "top_tasks", rows, **given)
        monkeypatch.setattr(read, "PAGE_MAX", 50)
        whole = costs.person(writer, sort=sort)
        assert whole["next"] is None
        _check(failures, "person", whole["tasks"], **given)
        for size in (1, 2):
            monkeypatch.setattr(read, "PAGE_MAX", size)
            paged: list[Row] = []
            before: str | None = None
            for _page in range(len(AMOUNTS) + 1):
                body = costs.person(writer, sort=sort, **({} if before is None else {"before": before}))
                paged += body["tasks"]
                before = body["next"]
                if before is None:
                    break
            _check(failures, f"person pages of {size}", paged, **given)
    default = [row["task_id"] for row in costs.overview(tasks="all")["top_tasks"]]
    assert default == [created[rank][0] for rank in TOP]  # computed_desc
    assert failures == []


MODELS: list[tuple[str, int, int, int]] = [
    ("m-0", 5, 50, 0),
    *((f"m-{rank + 1:02d}", 10, computed, real) for rank, (computed, real) in enumerate(AMOUNTS[:-1])),
    ("", 900, 1000, 0),
]
"""`(model, tokens, computed, real)`: m-01 and the following tie on the tokens and are shaped like `AMOUNTS`; m-0 sets
the directions apart; the tokens of no known model ("") are the largest on every key and still the last."""


def test_every_order_of_the_models(costs: Costs) -> None:
    """`models_sort` of the overview and of a person (all models are `writer`'s, so both lists are the same)."""
    _task, session = costs.session()
    hour = datetime(2026, 11, 21, 11, tzinfo=UTC)
    for model, tokens, computed, real in reversed(MODELS):
        with costs.hub.pool.connection() as connection, connection.transaction():
            record.add(connection, session, hour, "tokens", tokens, model=model, value=computed)
        if real:
            costs.charge_tokens(session, real, model, at=hour)
    figures = {model or None: (tokens, computed, real) for model, tokens, computed, real in MODELS}
    fields = ("tokens", "computed_micro_usd", "real_micro_usd")
    writer = costs.scene.writer.id
    failures: list[str] = []
    for order in _sorts(read.MODEL_SORTS):
        sort = "_".join(order)
        given: dict[str, Any] = {"sort": order, "ident": "model_id", "figures": figures, "fields": fields}
        overview = costs.overview(period="7d", models_sort=sort)["models"]
        _check(failures, "models", overview, **given)
        mine = costs.person(writer, period="7d", models_sort=sort)["models"]
        _check(failures, "a person's models", mine, **given)
    default = [row["model_id"] for row in costs.overview(period="7d")["models"]]
    assert default == [MODELS[rank + 1][0] for rank in TOP[:-3]] + ["m-02", "m-01", "m-0", None]  # computed_desc
    assert failures == []


START = datetime(2026, 11, 21, 9, tzinfo=UTC)
BASES = ["subscription_equivalent", "provider", "list_price"]
VERSIONS = [7, 3, 11, 1, 9, 5, 12, 2, 8, 4, 10, 6]


def _rates_scene(costs: Costs) -> list[int]:
    """Market prices from before `START` (the IDs of memory, egress and vcpu), a task whose sessions report the token
    bases `BASES` and whose charges carry the price list versions `VERSIONS`, each written in a reverse or shuffled
    order."""
    vcpu = costs.price("vcpu", "0.036", START - timedelta(hours=2))
    egress = costs.price("egress", "0.12", START - timedelta(hours=2))
    memory = costs.price("memory", "0.0036", START - timedelta(hours=1))
    task, first = costs.session()
    sessions = [first, *(costs.session(task)[1] for _ in range(2))]
    for session, basis in zip(sessions, BASES, strict=True):
        assert costs.bill.usage(session, tokens=_delta(5), cost_basis=basis) == ("ok", None)
    for version in VERSIONS:
        costs.charge_tokens(first, 7, version=version)
    costs.hub.clock.advance(1)
    return [memory, egress, vcpu]


def test_the_rates_in_their_order(costs: Costs) -> None:
    """`rates`: the market prices newest start first, equal starts by resource (the start runs against the resource);
    the token bases and the price list versions ascending."""
    expected = _rates_scene(costs)
    rates: dict[str, Any] = costs.overview(period="range", **{"from": format_time(START)})["rates"]
    assert [entry["price_id"] for entry in rates["market_prices"]] == expected
    assert rates["token_bases"] == sorted(BASES)
    assert rates["price_list_versions"] == sorted(VERSIONS)


@pytest.mark.parametrize("source", [kept.HOURS, kept.DAYS])
def test_the_rates_are_ordered_by_the_query_whatever_the_plan(costs: Costs, source: str) -> None:
    """Review 1 at ff3c8b5: `SELECT DISTINCT` promises no order. With sorting switched off, PostgreSQL removes the
    duplicates of the token bases and of the price list versions in a hash aggregate, whose order is that of the
    hashes; only the statements' own `ORDER BY` puts them in order. The plan is checked, so the test cannot pass by a
    plan that happens to sort."""
    _rates_scene(costs)
    span = periods.span(period="range", start=format_time(START), end=None, bucket=None, tz=None, now=costs.now())
    base, params = read._base(source, False), read.span_params(UUID(costs.org), span, None)
    with costs.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_sort = off")
        # switching sorting off prices every sort at `disable_cost` (about 10^10), which lifts the statements far above
        # `jit_above_cost`: each then spent 200 to 900 ms compiling for a few rows (release suites run 51039713383,
        # shard 54), a hub statement over the budget that only this test's planner switch makes; the hub's own reads
        # turn JIT off the same way where it costs more than it saves (`agent_hub.monitoring.capacity._no_jit`)
        connection.execute("SET LOCAL jit = off")
        for statement in (read.BASES[source], read._VERSIONS):
            plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + base + statement, params))
            assert "HashAggregate" in plan, plan
        rows = read.gather(connection, base, read.rates(source), params)
        rates = read._rates(connection, rows, params, admin=True)
    assert rates["token_bases"] == sorted(BASES)
    assert rates["price_list_versions"] == sorted(VERSIONS)
