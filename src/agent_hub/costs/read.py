"""The answers of the cost monitoring (ADR-1010 section 5, 03-api.md section 4.11b).

`overview(...)` is `GET /v1/orgs/{org}/costs`, `person(...)` is `GET /v1/orgs/{org}/costs/people/{user}`. The caller
checked `org:member` and runs both in one `REPEATABLE READ` transaction, so every statement sees the same commits. The
overview's `rates.market_prices` (the market price list with its sources) is an admin's only (`org:admin`, the rule of
`GET /v1/orgs/{org}/market-prices`, ADR-477 section 7); another member's answer leaves it out.

Two kinds of cost, never added together (ADR-1010 section 1):

- **computed**: the rows of `hub.cost_hour` whose hour starts in the span - `tokens` with their stored value
  (`value_micro_usd`), the priced resources (`vcpu`, `memory`, `disk`, `mac`, `egress`) at the market price of their
  row (`prices.AMOUNT_SQL`, rounded once per row; no price in force: the quantity is "without a price" and left out of
  the amounts), `held` as a quantity only;
- **real**: the charges of `hub.charge` booked in the span (`at`), `tokens` and `runtime`; the charges without a task
  belong to no person (`without_task`) but count in the organization's totals, its split by type, models and course.

Every sum is SQL over the same base relations (`_BASE`): `cost` (the hour rows with their amount and bucket), `paid`
(the charges with their quantity, model and bucket) and `resp` (the responsible person of every task of the span,
`agent_hub.costs.attribution.RESPONSIBLE`); a person's answer restricts all three to that person's tasks. The hub
computes every figure, share and order (CONTRIBUTING "The frontend shows what the database holds", E-58).

A bucket is found with `width_bucket` over the starts of the buckets (`agent_hub.costs.periods.Span.edges`): an hour
row by its hour, a charge by the start of the UTC hour of its `at`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.read import readable_workgroups
from agent_hub.consumption import prices
from agent_hub.costs.attribution import RESPONSIBLE
from agent_hub.costs.periods import Span
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
MIGRATION = 20261212093011
"""The version of the migration that created `hub.cost_hour`: its time is `recorded_since`."""
COMPUTED = ("tokens", "vcpu", "memory", "disk", "mac", "egress")
REAL = ("tokens", "runtime")
PEOPLE_OVERVIEW = 10
"""People in the overview (`by_person`); `people=all` lists up to `PEOPLE_MAX`."""
PEOPLE_MAX = 10_000
TASKS_OVERVIEW = 10
"""Tasks in the overview (`top_tasks`); `tasks=all` lists up to `TASKS_MAX`."""
TASKS_MAX = 1000
PAGE_MAX = 50
"""Tasks per page of a person's answer."""
MODELS_MAX = 1000
"""Models in one answer (`contracts/api/org-costs.response.json`)."""
TOKEN_COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")

_HOUR_OF_CHARGE = "to_timestamp(floor(extract(epoch FROM c.at) / 3600) * 3600)"
_CHARGE_QUANTITY = (
    "CASE WHEN c.kind = 'tokens' THEN "
    + " + ".join(f"coalesce((c.quantity ->> '{name}')::bigint, 0)" for name in TOKEN_COUNTS)
    + " ELSE coalesce((c.quantity ->> 'runtime_ms')::bigint, 0) END"
)
_BASE = (
    "WITH cost AS (SELECT r.session_id, r.task_id, r.source, r.model_id, r.quantity, r.spread,"
    " width_bucket(extract(epoch FROM r.hour)::float8, %(edges)s::float8[]) - 1 AS b,"
    " CASE WHEN r.source = 'tokens' THEN r.value_micro_usd WHEN r.source = 'held' THEN 0"
    f" ELSE {prices.AMOUNT_SQL} END AS amount"
    " FROM (SELECT c.*, c.source AS resource FROM hub.cost_hour c WHERE c.org_id = %(org)s"
    " AND c.hour >= %(start)s AND c.hour < %(end)s) r LEFT JOIN hub.market_price p ON p.id = r.price_id),"
    " paid AS (SELECT c.task_id, c.kind, c.amount_micro_usd AS amount, c.price_version,"
    f" {_CHARGE_QUANTITY} AS quantity, c.quantity ->> 'model' AS model,"
    f" width_bucket(extract(epoch FROM {_HOUR_OF_CHARGE})::float8, %(edges)s::float8[]) - 1 AS b"
    " FROM hub.charge c WHERE c.org_id = %(org)s AND c.at >= %(start)s AND c.at < %(end)s),"
    " resp AS (SELECT t.id AS task_id, {responsible} AS user_id FROM hub.task t"
    " WHERE t.id IN (SELECT task_id FROM cost UNION SELECT task_id FROM paid)),"
    " rc AS (SELECT cost.*, resp.user_id FROM cost JOIN resp USING (task_id) {person}),"
    " rp AS (SELECT paid.*, resp.user_id FROM paid LEFT JOIN resp USING (task_id) {person}),"
    " tf AS (SELECT x.task_id, x.user_id,"
    " coalesce(sum(x.amount) FILTER (WHERE x.k = 'c'), 0) AS computed,"
    " coalesce(sum(x.amount) FILTER (WHERE x.k = 'r'), 0) AS real,"
    + "".join(f" coalesce(sum(x.amount) FILTER (WHERE x.k = 'c' AND x.type = '{t}'), 0) AS c_{t}," for t in COMPUTED)
    + "".join(f" coalesce(sum(x.amount) FILTER (WHERE x.k = 'r' AND x.type = '{t}'), 0) AS r_{t}," for t in REAL)
    + " coalesce(sum(x.quantity) FILTER (WHERE x.k = 'c' AND x.type = 'held'), 0) AS held,"
    " coalesce(sum(x.quantity) FILTER (WHERE x.k = 'c' AND x.type = 'tokens'), 0) AS tokens"
    " FROM (SELECT 'c' AS k, task_id, user_id, source AS type, amount, quantity FROM rc"
    " UNION ALL SELECT 'r', task_id, user_id, kind, amount, quantity FROM rp WHERE task_id IS NOT NULL) x"
    " GROUP BY x.task_id, x.user_id HAVING coalesce(sum(x.amount), 0) > 0)"
)
"""The base relations of every statement (module docstring); `{person}` restricts them to one person's tasks. `tf`
holds the tasks that have a cost in the span - a real or a computed amount above 0; a task with only held time or only
quantities without a price has none and is neither counted nor listed (its quantities stay in the totals)."""
_SPLIT = ", ".join([*(f"c_{t}" for t in COMPUTED), *(f"r_{t}" for t in REAL)])
_TOTALS_COMPUTED = (
    " SELECT source, coalesce(sum(amount), 0), coalesce(sum(quantity), 0),"
    " coalesce(sum(quantity) FILTER (WHERE amount IS NULL), 0), coalesce(sum(amount) FILTER (WHERE spread), 0)"
    " FROM rc GROUP BY source"
)
_TOTALS_REAL = (
    " SELECT kind, task_id IS NULL, coalesce(sum(amount), 0), coalesce(sum(quantity), 0), count(*)"
    " FROM rp GROUP BY kind, task_id IS NULL"
)
_COUNTS = " SELECT (SELECT count(*) FROM tf), (SELECT count(DISTINCT user_id) FROM tf)"
_SERIES = (
    " SELECT 'c', source, b, sum(amount) FROM rc WHERE amount IS NOT NULL GROUP BY source, b"
    " UNION ALL SELECT 'r', kind, b, sum(amount) FROM rp GROUP BY kind, b"
)
_MODELS = (
    " SELECT nullif(coalesce(c.key, r.key), ''), coalesce(c.tokens, 0), coalesce(c.amount, 0), coalesce(r.amount, 0),"
    " count(*) OVER ()"
    " FROM (SELECT model_id AS key, sum(quantity) AS tokens, sum(amount) AS amount FROM rc WHERE source = 'tokens'"
    " GROUP BY model_id) c"
    " FULL JOIN (SELECT coalesce(model, '') AS key, sum(amount) AS amount FROM rp WHERE kind = 'tokens'"
    " GROUP BY coalesce(model, '')) r ON r.key = c.key"
    " ORDER BY coalesce(c.key, r.key) = '', {key} {direction}, coalesce(c.amount, 0) DESC, coalesce(r.amount, 0) DESC,"
    " coalesce(c.key, r.key) LIMIT %(models)s"
)
"""The split per model in the order `models_sort` (`MODEL_SORTS`): the tokens of no known model always last, ties by
the computed and real amounts (descending), then the model ID; each row with the number of models before the cut."""
MODEL_SORTS = {"computed": "coalesce(c.amount, 0)", "real": "coalesce(r.amount, 0)", "tokens": "coalesce(c.tokens, 0)"}
"""The orders of the models (`models_sort` of the overview): their computed or real amount or their tokens."""
_PEOPLE = (
    " SELECT user_id, sum(real), sum(computed), count(*),"
    + ", ".join(f"sum({name})" for name in _SPLIT.split(", "))
    + " FROM tf GROUP BY user_id"
    " ORDER BY {key} {direction}, sum(computed) DESC, sum(real) DESC, user_id LIMIT %(limit)s"
)
PEOPLE_SORTS = {"computed": "sum(computed)", "real": "sum(real)", "tasks": "count(*)"}
"""The orders of the people (`people_sort`): their computed or real amount or their number of tasks."""
TASK_SORTS = {"computed": "tf.computed", "real": "tf.real", "number": "t.number"}
"""The orders of the tasks (`tasks_sort` of the overview, `sort` of a person's tasks): their computed or real amount
or the task's number."""
DIRECTIONS = {"asc": "ASC", "desc": "DESC"}
DEFAULT_SORT = ("computed", "desc")
"""Every order goes on by the computed amount (descending), the real amount (descending) and the ID, so it is total."""
_TASK_COLUMNS = f"tf.task_id, t.number, t.wg_id, t.state, t.status, tf.user_id, tf.real, tf.computed, {_SPLIT}"
_TASKS = (
    f" SELECT {_TASK_COLUMNS} FROM tf JOIN hub.task t ON t.id = tf.task_id"
    " ORDER BY {key} {direction}, tf.computed DESC, tf.real DESC, tf.task_id LIMIT %(limit)s"
)
_PAGE = (
    f" SELECT {_TASK_COLUMNS}, tf.held, tf.tokens, {{key}} FROM tf JOIN hub.task t ON t.id = tf.task_id"
    " WHERE %(after)s::boolean IS NOT TRUE OR {key} {beyond} %(key)s OR ({key} = %(key)s"
    " AND (tf.computed < %(computed)s OR (tf.computed = %(computed)s"
    " AND (tf.real < %(real)s OR (tf.real = %(real)s AND tf.task_id > %(task)s)))))"
    " ORDER BY {key} {direction}, tf.computed DESC, tf.real DESC, tf.task_id LIMIT %(limit)s"
)
"""One page of a person's tasks in the chosen order, after the cursor's task (keyset: the sort value, then the
computed and real amounts and the ID)."""
_BASES = (
    " SELECT DISTINCT u.cost_basis FROM hub.usage_counter u"
    " WHERE u.session_id IN (SELECT session_id FROM rc WHERE source = 'tokens') AND u.cost_basis IS NOT NULL"
    " ORDER BY 1"
)
_VERSIONS = " SELECT DISTINCT price_version FROM rp ORDER BY 1"
_PRICE_COLUMNS = (
    "m.id, m.resource, m.unit, m.price_pico_usd, m.provider, m.product, m.region, m.price_page, m.read_on,"
    " m.valid_from, m.created_at"
)
_IN_FORCE = (
    f"SELECT {_PRICE_COLUMNS} FROM hub.market_price m WHERE m.valid_from < %(end)s AND NOT EXISTS"
    " (SELECT 1 FROM hub.market_price n WHERE n.resource = m.resource AND n.valid_from > m.valid_from"
    " AND n.valid_from <= %(start)s) ORDER BY m.valid_from DESC, m.resource"
)
"""The market prices in force somewhere in the span: per resource the entry in force at its start and every later one
starting before its end."""


def _base(person: bool) -> str:
    return _BASE.format(responsible=RESPONSIBLE, person="WHERE resp.user_id = %(user)s" if person else "")


def span_params(org: UUID, span: Span, user: UUID | None) -> dict[str, Any]:
    """The query parameters of a span's statements: the organization, the half-open span, the starts of its buckets
    (`width_bucket`) and the person (None: everybody)."""
    return {
        "org": org,
        "start": span.start,
        "end": span.end,
        "edges": [edge.timestamp() for edge in span.edges],
        "user": user,
    }


def share(part: int, whole: int) -> float:
    """`part` of `whole` as a number 0..1, 0 when the whole is 0."""
    return part / whole if whole else 0.0


def recorded_since(connection: Connection) -> datetime | None:
    """The first exact hour of `hub.cost_hour` (the time of `MIGRATION`), None before it ran."""
    since = connection.execute("SELECT applied_at FROM hub.schema_version WHERE version = %s", (MIGRATION,)).fetchone()
    return None if since is None else since[0]


def _head(connection: Connection, span: Span, now: datetime) -> dict[str, Any]:
    since = recorded_since(connection)
    folded = connection.execute("SELECT max(folded_through) FROM hub.metric_rollup_cursor").fetchone()
    return {
        "currency": "USD",
        "at": format_time(now),
        "period": span.period,
        "from": format_time(span.start),
        "to": format_time(span.end),
        "bucket": span.bucket,
        "time_zone": span.zone_name,
        "recorded_since": None if since is None else format_time(since),
        "egress_through": None if folded is None or folded[0] is None else format_time(folded[0]),
    }


class Figures:
    """The sums of one answer's base relations (module docstring)."""

    def __init__(self, connection: Connection, base: str, params: Mapping[str, Any]) -> None:
        self.computed: dict[str, tuple[int, int, int, int]] = {
            source: (int(amount), int(quantity), int(unpriced), int(spread))
            for source, amount, quantity, unpriced, spread in connection.execute(
                base + _TOTALS_COMPUTED, params
            ).fetchall()
        }
        self.real: dict[str, list[int]] = {kind: [0, 0] for kind in REAL}
        self.without = [0, 0]
        for kind, without, amount, quantity, count in connection.execute(base + _TOTALS_REAL, params).fetchall():
            self.real[kind][0] += int(amount)
            self.real[kind][1] += int(quantity)
            if without:
                self.without[0] += int(amount)
                self.without[1] += int(count)
        found = connection.execute(base + _COUNTS, params).fetchone()
        assert found is not None
        self.tasks, self.people = int(found[0]), int(found[1])

    def amount(self, source: str) -> int:
        return self.computed.get(source, (0, 0, 0, 0))[0]

    def quantity(self, source: str) -> int:
        return self.computed.get(source, (0, 0, 0, 0))[1]

    @property
    def computed_total(self) -> int:
        return sum(self.amount(source) for source in COMPUTED)

    @property
    def real_total(self) -> int:
        return sum(self.real[kind][0] for kind in REAL)

    def totals(self) -> dict[str, Any]:
        unpriced = sorted(source for source in prices.PRICED if self.computed.get(source, (0, 0, 0, 0))[2] > 0)
        return {
            "real_micro_usd": self.real_total,
            "computed_micro_usd": self.computed_total,
            "real": {f"{kind}_micro_usd": self.real[kind][0] for kind in REAL},
            "computed": {
                **{f"{source}_micro_usd": self.amount(source) for source in COMPUTED},
                "spread_micro_usd": sum(values[3] for values in self.computed.values()),
            },
            "held_ms": self.quantity("held"),
            "tokens": self.quantity("tokens"),
            "unpriced": unpriced,
            "tasks": self.tasks,
        }

    def by_type(self) -> dict[str, Any]:
        computed = []
        for source in COMPUTED:
            amount, quantity, unpriced, _spread = self.computed.get(source, (0, 0, 0, 0))
            if quantity <= 0 and amount <= 0:
                continue
            divisor = prices.DIVISORS.get(source, 1)
            computed.append(
                {
                    "type": source,
                    "amount_micro_usd": amount,
                    "share": share(amount, self.computed_total),
                    "quantity": quantity / divisor if source in prices.DIVISORS else quantity,
                    "unit": prices.UNITS.get(source, "tokens"),
                    "unpriced_quantity": unpriced / divisor if source in prices.DIVISORS else 0,
                }
            )
        real = [
            {
                "type": kind,
                "amount_micro_usd": self.real[kind][0],
                "share": share(self.real[kind][0], self.real_total),
                "quantity": self.real[kind][1] if kind == "tokens" else self.real[kind][1] / prices.HOUR_MS,
                "unit": "tokens" if kind == "tokens" else "hour",
            }
            for kind in REAL
            if self.real[kind][0] > 0 or self.real[kind][1] > 0
        ]
        return {
            "computed": sorted(computed, key=lambda row: (-row["amount_micro_usd"], COMPUTED.index(row["type"]))),
            "real": sorted(real, key=lambda row: (-row["amount_micro_usd"], REAL.index(row["type"]))),
        }


def _series(connection: Connection, base: str, params: Mapping[str, Any], span: Span) -> dict[str, Any]:
    width = len(span.edges)
    columns = {("c", source): [0] * width for source in COMPUTED} | {("r", kind): [0] * width for kind in REAL}
    for kind, source, bucket, amount in connection.execute(base + _SERIES, params).fetchall():
        column = columns.get((kind, source))
        if column is not None:
            column[bucket] += int(amount)
    return {
        "buckets": [format_time(edge) for edge in span.edges],
        "computed": {source: columns[("c", source)] for source in COMPUTED},
        "real": {kind: columns[("r", kind)] for kind in REAL},
    }


def _models(
    connection: Connection,
    base: str,
    params: Mapping[str, Any],
    tokens_total: int,
    sort: tuple[str, str] = DEFAULT_SORT,
) -> dict[str, Any]:
    """`models` of an answer, at most `MODELS_MAX`; `models_count`, how many the span has before the cut, and
    `models_truncated: true` when that is more."""
    statement = _MODELS.format(key=MODEL_SORTS[sort[0]], direction=DIRECTIONS[sort[1]])
    rows = connection.execute(base + statement, {**params, "models": MODELS_MAX}).fetchall()
    count = int(rows[0][-1]) if rows else 0
    found: dict[str, Any] = {
        "models": [
            {
                "model_id": model,
                "tokens": int(tokens),
                "computed_micro_usd": int(computed),
                "share": share(int(computed), tokens_total),
                "real_micro_usd": int(real),
            }
            for model, tokens, computed, real, _count in rows
        ],
        "models_count": count,
    }
    if count > MODELS_MAX:
        found["models_truncated"] = True
    return found


def _split(values: Sequence[Any]) -> tuple[dict[str, int], dict[str, int]]:
    computed = {source: int(values[index]) for index, source in enumerate(COMPUTED)}
    real = {kind: int(values[len(COMPUTED) + index]) for index, kind in enumerate(REAL)}
    return computed, real


def _rates(connection: Connection, base: str, params: Mapping[str, Any], *, admin: bool) -> dict[str, Any]:
    """`rates` of the overview; `market_prices` only for an `admin` of the organization (ADR-477 section 7: the market
    price list with its sources is the admins', as `GET /v1/orgs/{org}/market-prices`), left out for every other
    member."""
    found: dict[str, Any] = {
        "token_bases": [row[0] for row in connection.execute(base + _BASES, params).fetchall()],
        "price_list_versions": [int(row[0]) for row in connection.execute(base + _VERSIONS, params).fetchall()],
    }
    if admin:
        found["market_prices"] = [prices.entry_json(row) for row in connection.execute(_IN_FORCE, params).fetchall()]
    return found


def overview(
    connection: Connection,
    org: UUID,
    caller: UUID,
    span: Span,
    now: datetime,
    *,
    all_people: bool = False,
    all_tasks: bool = False,
    people_sort: tuple[str, str] = DEFAULT_SORT,
    tasks_sort: tuple[str, str] = DEFAULT_SORT,
    models_sort: tuple[str, str] = DEFAULT_SORT,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/costs` (module docstring); `people_sort`, `tasks_sort` and `models_sort` are
    `(key, direction)` of `PEOPLE_SORTS` / `TASK_SORTS` / `MODEL_SORTS` and `DIRECTIONS` (`parse_sort`)."""
    base, params = _base(False), span_params(org, span, None)
    figures = Figures(connection, base, params)
    totals = figures.totals() | {
        "people": figures.people,
        "without_task": {"real_micro_usd": figures.without[0], "charges": figures.without[1]},
    }
    people_limit = PEOPLE_MAX if all_people else PEOPLE_OVERVIEW
    people_sql = _PEOPLE.format(key=PEOPLE_SORTS[people_sort[0]], direction=DIRECTIONS[people_sort[1]])
    people_rows = connection.execute(base + people_sql, {**params, "limit": people_limit}).fetchall()
    by_person = []
    for user, real, computed, tasks, *rest in people_rows:
        split_computed, split_real = _split(rest)
        by_person.append(
            {
                "user_id": str(user),
                "real_micro_usd": int(real),
                "computed_micro_usd": int(computed),
                "real_share": share(int(real), figures.real_total),
                "computed_share": share(int(computed), figures.computed_total),
                "tasks": int(tasks),
                "computed": split_computed,
                "real": split_real,
            }
        )
    tasks_limit = TASKS_MAX if all_tasks else TASKS_OVERVIEW
    tasks_sql = _TASKS.format(key=TASK_SORTS[tasks_sort[0]], direction=DIRECTIONS[tasks_sort[1]])
    task_rows = connection.execute(base + tasks_sql, {**params, "limit": tasks_limit}).fetchall()
    readable = set(readable_workgroups(connection, org, caller))
    top_tasks = [
        {
            "task_id": str(task),
            "number": int(number),
            "wg_id": str(wg),
            "readable": wg in readable,
            "responsible_id": str(user),
            "real_micro_usd": int(real),
            "computed_micro_usd": int(computed),
        }
        for task, number, wg, _state, _status, user, real, computed, *_split_values in task_rows
    ]
    body: dict[str, Any] = {
        "org_id": str(org),
        **_head(connection, span, now),
        "totals": totals,
        "by_type": figures.by_type(),
        **_models(connection, base, params, figures.amount("tokens"), models_sort),
        "by_person": by_person,
        "people_more": figures.people - len(by_person),
        "series": _series(connection, base, params, span),
        "top_tasks": top_tasks,
        "tasks_more": figures.tasks - len(top_tasks),
        "rates": _rates(connection, base, params, admin=rights.can(connection, caller, rights.ORG_ADMIN, org_id=org)),
        # the caps this answer cut its lists at, so a client copies no constant
        "limits": {"people": people_limit, "tasks": tasks_limit, "models": MODELS_MAX},
    }
    if all_people and figures.people > PEOPLE_MAX:
        body["people_truncated"] = True
    if all_tasks and figures.tasks > TASKS_MAX:
        body["tasks_truncated"] = True
    return body


def parse_sort(
    text: str | None, keys: Mapping[str, str], pointer: str, default: tuple[str, str] = DEFAULT_SORT
) -> tuple[str, str]:
    """`(key, direction)` of a sort parameter `<key>_<asc|desc>` (`default` without one, the cost monitoring's
    `DEFAULT_SORT` unless named; the AI value overview names its own); `400 request_invalid` with `pointer` for a key
    not in `keys` or another form."""
    if text is None:
        return default
    key, _sep, direction = text.rpartition("_")
    if key not in keys or direction not in DIRECTIONS:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return key, direction


def cursor(key: int, computed: int, real: int, task: UUID) -> str:
    """The `before` of the page after a task row (`next`): its sort value, amounts and ID."""
    return f"{key}_{computed}_{real}_{task}"


def parse_cursor(text: str) -> tuple[int, int, int, UUID]:
    """`(sort value, computed, real, task)` of a `before`; `400 request_invalid` (`/before`) for any other text."""
    parts = text.split("_")
    try:
        if len(parts) != 4 or not all(part.isdigit() for part in parts[:3]):
            raise ValueError(text)
        return int(parts[0]), int(parts[1]), int(parts[2]), UUID(parts[3])
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def person(
    connection: Connection,
    org: UUID,
    *,
    caller: UUID,
    user: UUID,
    span: Span,
    now: datetime,
    after: tuple[int, int, int, UUID] | None = None,
    sort: tuple[str, str] = DEFAULT_SORT,
    models_sort: tuple[str, str] = DEFAULT_SORT,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/costs/people/{user}` (module docstring): the person's figures, their models in
    the order `models_sort` and one page of their tasks in the order `sort` (`TASK_SORTS`, default as `top_tasks`),
    after the cursor `after` (`parse_cursor`, which the route applies to `before` before the membership is checked)."""
    base, params = _base(True), span_params(org, span, user)
    figures = Figures(connection, base, params)
    key, direction = sort
    page_sql = _PAGE.format(
        key=TASK_SORTS[key], beyond="<" if direction == "desc" else ">", direction=DIRECTIONS[direction]
    )
    page = connection.execute(
        base + page_sql,
        {
            **params,
            "after": after is not None,
            "key": None if after is None else after[0],
            "computed": None if after is None else after[1],
            "real": None if after is None else after[2],
            "task": None if after is None else after[3],
            "limit": PAGE_MAX + 1,
        },
    ).fetchall()
    readable = set(readable_workgroups(connection, org, caller))
    tasks = []
    keys: list[int] = []
    for task, number, wg, state, status, _user, real, computed, *rest in page[:PAGE_MAX]:
        split_computed, split_real = _split(rest[: len(COMPUTED) + len(REAL)])
        held, tokens, value = rest[len(COMPUTED) + len(REAL) :]
        keys.append(int(value))
        row: dict[str, Any] = {
            "task_id": str(task),
            "number": int(number),
            "wg_id": str(wg),
            "readable": wg in readable,
        }
        if row["readable"]:
            row |= {"state": state, "status": status}
        tasks.append(
            row
            | {
                "real_micro_usd": int(real),
                "computed_micro_usd": int(computed),
                "computed": split_computed,
                "real": split_real,
                "held_ms": int(held),
                "tokens": int(tokens),
            }
        )
    following = None
    if len(page) > PAGE_MAX:
        last = tasks[-1]
        following = cursor(keys[-1], last["computed_micro_usd"], last["real_micro_usd"], UUID(last["task_id"]))
    return {
        "org_id": str(org),
        "user_id": str(user),
        **_head(connection, span, now),
        "totals": figures.totals(),
        "by_type": figures.by_type(),
        **_models(connection, base, params, figures.amount("tokens"), models_sort),
        "series": _series(connection, base, params, span),
        "tasks": tasks,
        "next": following,
        "limits": {"tasks": PAGE_MAX, "models": MODELS_MAX},
    }
