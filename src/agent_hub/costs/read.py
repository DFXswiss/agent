"""The answers of the cost monitoring (ADR-1010 section 5, 03-api.md section 4.11b).

`overview(...)` is `GET /v1/orgs/{org}/costs`, `person(...)` is `GET /v1/orgs/{org}/costs/people/{user}`. The caller
checked `org:member` and runs both in one `REPEATABLE READ` transaction, so every statement sees the same commits. The
overview's `rates.market_prices` (the market price list with its sources) is an admin's only (`org:admin`, the rule of
`GET /v1/orgs/{org}/market-prices`, ADR-477 section 7); another member's answer leaves it out.

Two kinds of cost, never added together (ADR-1010 section 1):

- **computed**: the rows of `hub.cost_hour` whose hour starts in the span, read from their kept sums per UTC day
  (`agent_hub.costs.kept`, which also says when the hour rows themselves are read) - `tokens` with their stored value
  (`value_micro_usd`), the priced resources (`vcpu`, `memory`, `disk`, `mac`, `egress`) at the market price of their
  row (`prices.AMOUNT_SQL`, rounded once per row; no price in force: the quantity is "without a price" and left out of
  the amounts), `held` as a quantity only;
- **real**: the charges of `hub.charge` booked in the span (`at`), `tokens` and `runtime`; the charges without a task
  belong to no person (`without_task`) but count in the organization's totals, its split by type, models and course.

Every sum is SQL over the same base relations (`_base`): `cost` (the hour rows the request reads itself, with their
amount and bucket), `paid` (the charges with their quantity, model and bucket), the sums of the computed costs per
bucket and model (`cb`, `cm`) and of the charges (`pg`), and `tf` (the sums of every task, computed and real, with its
responsible person, `_summed_tasks`); a person's answer restricts them to that person's tasks (`mine`). The hub
computes every figure, share and order (CONTRIBUTING "The frontend shows what the database holds", E-58).

An answer reads all its figures in one statement (`gather`). Its time is what the statement does per row, not the
reading of the rows (ADR-1191: 100 ms for every request and statement), therefore: the whole days of the span come from
the kept sums; the hour rows are read once and summed in one pass by every key the answer needs (`grouped`); the
computed and the real amounts of a task are summed in one pass over the rows of both, joined to the tasks before the
sum, where the planner knows how many rows there are (`_summed_tasks`); the person is found once per task, after the
sums; whole numbers are summed as such (`kept.SUM`); the exact `numeric` amount of a priced row is computed only where
`double precision` could round otherwise (`kept.AMOUNT`); and every execution is planned with its own values
(`prepare=False`): a generic plan guesses the length of the span's arrays, and the same request then took 590 instead of
50 ms.

`limit` shortens the lists of both answers; `page(...)` is one page of one list alone (`agent_hub.costs.pages`).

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
from agent_hub.costs import kept, pages
from agent_hub.costs.attribution import responsible
from agent_hub.costs.periods import Span
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
Row = dict[str, Any]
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

_HOUR_OF_CHARGE = "date_bin('1 hour', c.at, '1970-01-01T00:00:00Z'::timestamptz)"
_BUCKET = "width_bucket({hour}, %(edges)s::timestamptz[]) - 1 AS b"
_CHARGE_QUANTITY = (
    "CASE WHEN c.kind = 'tokens' THEN "
    + " + ".join(f"coalesce((c.quantity ->> '{name}')::bigint, 0)" for name in TOKEN_COUNTS)
    + " ELSE coalesce((c.quantity ->> 'runtime_ms')::bigint, 0) END"
)
_TYPES = {"task_id": "uuid", "b": "integer", "price_version": "integer", "without": "boolean"}
"""The types of the columns `grouped` sums by that are no text."""


def grouped(relation: str, sets: Mapping[str, Sequence[str]], wanted: Sequence[str], sums: str) -> str:
    """SQL: the `sums` of the rows of `relation` by several keys in one pass (`GROUPING SETS`). `sets` names every set
    with its columns, of which the first belongs to that set alone; only the `wanted` ones are summed. Column `by` is
    the name of a row's set, a column outside of its set is null."""
    columns = dict.fromkeys(column for name in sets for column in sets[name])
    present = {column for name in wanted for column in sets[name]}
    by = " ".join(f"WHEN GROUPING({sets[name][0]}) = 0 THEN '{name}'" for name in wanted)
    shown = ", ".join(
        column if column in present else f"NULL::{_TYPES.get(column, 'text')} AS {column}" for column in columns
    )
    keys = ", ".join(f"({', '.join(sets[name])})" for name in wanted)
    return f"SELECT CASE {by} END AS by, {shown}, {sums} FROM {relation} GROUP BY GROUPING SETS ({keys})"


_COST_SETS = {"task": ("task_id",), "bucket": ("b", "source"), "model": ("model_id", "source")}
_PAID_SETS = {"bucket": ("b", "kind", "without"), "model": ("model", "kind"), "version": ("price_version",)}
"""The keys the hour rows and the charges are summed by (`grouped`)."""
_RELATIONS = {"bucket": "cb", "model": "cm"}
"""The relations of the sums of the computed costs, by the key of `_COST_SETS` (`_sums`)."""
_SPLIT = ", ".join([*(f"c_{t}" for t in COMPUTED), *(f"r_{t}" for t in REAL)])
_COST_SUMS = (
    f"{kept.SUM}(amount) AS amount, {kept.SUM}(quantity) AS quantity, {kept.SUM}(unpriced) AS unpriced,"
    f" {kept.SUM}(amount) FILTER (WHERE spread) AS spread, "
    + "".join(f"{kept.SUM}(amount) FILTER (WHERE source = '{t}') AS c_{t}, " for t in COMPUTED)
    + f"{kept.SUM}(quantity) FILTER (WHERE source = 'held') AS held,"
    f" {kept.SUM}(quantity) FILTER (WHERE source = 'tokens') AS tokens"
)
_PAID_SUMS = f"{kept.SUM}(amount) AS real, {kept.SUM}(quantity) AS quantity, count(*) AS charges, " + ", ".join(
    f"{kept.SUM}(amount) FILTER (WHERE kind = '{t}') AS r_{t}" for t in REAL
)
_BOOKED = "c.org_id = %(org)s AND c.at >= %(start)s AND c.at < %(end)s"
_PAID = (
    "paid AS (SELECT c.task_id IS NULL AS without, c.kind, c.amount_micro_usd AS amount, c.price_version,"
    f" {_CHARGE_QUANTITY} AS quantity, coalesce(c.quantity ->> 'model', '') AS model,"
    f" {_BUCKET.format(hour=_HOUR_OF_CHARGE)} FROM hub.charge c{{of}} WHERE {_BOOKED})"
)
"""The relation `paid` of `_base`, `{of}` the join that restricts it to a person's tasks (`_OF_MINE`)."""
_OF_MINE = " JOIN mine m ON m.task_id = c.task_id"
_REAL_COLUMNS = ("real", *(f"r_{kind}" for kind in REAL))
_CHARGED_ROWS = (
    f"SELECT c.task_id, {', '.join('NULL::bigint' for _ in kept.TASK_COLUMNS)}, c.amount_micro_usd, "
    + ", ".join(f"CASE WHEN c.kind = '{kind}' THEN c.amount_micro_usd END" for kind in REAL)
    + f" FROM hub.charge c WHERE {_BOOKED} AND c.task_id IS NOT NULL"
)
"""The charges of the span as rows of `_summed_tasks`."""
_COMPUTED_TASKS = f"SELECT task_id, {', '.join(kept.TASK_COLUMNS)} FROM cg WHERE by = 'task'"
"""The sums of the hour rows per task (`_sums` of `kept.HOURS`), in the form of `kept.task_rows`."""


def _summed_tasks(computed: str, *, every: bool) -> str:
    """SQL, a subquery in parentheses: per task the sums of the rows `computed` (`kept.task_rows`) and of the charges,
    with the task's columns and its responsible person (`user_id`). The tasks are those with a cost in the span - a real
    or a computed amount above 0; a task with only held time or only quantities without a price has none and is neither
    counted nor listed (its quantities stay in the totals). With `every` also those and the tasks without a row in
    `hub.task`, whose person is null.

    The rows are joined to the tasks before they are summed: the planner knows how many rows there are, but takes the
    sums per task for 200 and then looked up 18,400 tasks one by one. Grouped by the task's own key, it also knows how
    many tasks there are."""
    sums = ", ".join(
        f"{kept.SUM}(s.{name}) AS {'computed' if name == 'amount' else name}"
        for name in (*kept.TASK_COLUMNS, *_REAL_COLUMNS)
    )
    rows = (
        f"(SELECT k.*, {', '.join(f'NULL::bigint AS {name}' for name in _REAL_COLUMNS)} FROM ({computed}) k"
        f" UNION ALL {_CHARGED_ROWS}) s"
    )
    task = "t.number, t.wg_id, t.state, t.status"
    if every:
        tasks = f"{rows} LEFT JOIN hub.task t ON t.id = s.task_id GROUP BY s.task_id, t.id"
        return responsible(tasks, f"s.task_id, {task}, {sums}")
    tasks = (
        f"{rows} JOIN hub.task t ON t.id = s.task_id GROUP BY t.id"
        f" HAVING {kept.SUM}(s.amount) + {kept.SUM}(s.real) > 0"
    )
    return responsible(tasks, f"t.id AS task_id, {task}, {sums}")


def _of_person(source: str) -> list[str]:
    """The first relations of a person's answer: `raw`, the rows of `cost` of every task; `who`, the tasks of the span
    with their sums and whether they are the person's (`user`); `mine`, the person's; for `kept.per_bucket` whether these
    are more than half (`side.most`) and the fewer ones (`part`); and `cost`. The planner takes an equality with a
    looked-up person for one row in 200 and then sorts and probes for a few rows, but half of the rows for a column: one
    person may be responsible for every task of an organization."""
    return [
        f"raw AS ({kept.ROWS[source].format(also='')})",
        "who AS MATERIALIZED (SELECT w.*, CASE WHEN w.user_id = %(user)s THEN true ELSE false END AS own"
        f" FROM {_summed_tasks(kept.task_rows(source, 'raw'), every=True)} w)",
        "mine AS (SELECT w.task_id FROM who w WHERE w.own)",
        "side AS MATERIALIZED (SELECT 2 * count(*) FILTER (WHERE w.own) > count(*) AS most FROM who w)",
        "part AS (SELECT w.task_id FROM who w CROSS JOIN side WHERE w.own <> side.most)",
        "cost AS (SELECT c.* FROM raw c JOIN mine m ON m.task_id = c.task_id)",
    ]


_OWN_TASKS = "(SELECT w.* FROM who w WHERE w.own AND w.computed + w.real > 0)"
"""The relation `tf` of a person's answer, of the sums `who` holds already."""
_TOTALS_COMPUTED = (
    " SELECT source, coalesce(sum(amount), 0), sum(quantity), coalesce(sum(unpriced), 0), coalesce(sum(spread), 0)"
    " FROM cb GROUP BY source"
)
_TOTALS_REAL = (
    " SELECT kind, without, sum(real), sum(quantity), sum(charges) FROM pg WHERE by = 'bucket' GROUP BY kind, without"
)
_COUNTS = " SELECT (SELECT count(*) FROM tf), (SELECT count(DISTINCT user_id) FROM tf)"
_SERIES = (
    " SELECT 'c', source, b, amount FROM cb WHERE amount IS NOT NULL"
    " UNION ALL SELECT 'r', kind, b, sum(real) FROM pg WHERE by = 'bucket' GROUP BY kind, b"
)
_MODEL_SPLIT = (
    " FROM (SELECT model_id AS key, tokens, value AS amount FROM cm) c"
    " FULL JOIN (SELECT model AS key, real AS amount FROM pg WHERE by = 'model' AND kind = 'tokens') r ON r.key = c.key"
)
"""The computed (`c`) and the real (`r`) split per model."""
_MODELS = (
    " SELECT nullif(coalesce(c.key, r.key), ''), coalesce(c.tokens, 0), coalesce(c.amount, 0), coalesce(r.amount, 0),"
    f" count(*) OVER (){_MODEL_SPLIT}"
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
    " ORDER BY {key} {direction}, sum(computed) DESC, sum(real) DESC, user_id LIMIT %(people)s"
)
PEOPLE_SORTS = {"computed": "sum(computed)", "real": "sum(real)", "tasks": "count(*)"}
"""The orders of the people (`people_sort`): their computed or real amount or their number of tasks."""
TASK_SORTS = {"computed": "tf.computed", "real": "tf.real", "number": "tf.number"}
"""The orders of the tasks (`tasks_sort` of the overview, `sort` of a person's tasks): their computed or real amount
or the task's number."""
DIRECTIONS = {"asc": "ASC", "desc": "DESC"}
DEFAULT_SORT = ("computed", "desc")
"""Every order goes on by the computed amount (descending), the real amount (descending) and the ID, so it is total."""
_TASK_COLUMNS = f"tf.task_id, tf.number, tf.wg_id, tf.state, tf.status, tf.user_id, tf.real, tf.computed, {_SPLIT}"
_TASKS = (
    f" SELECT {_TASK_COLUMNS} FROM tf"
    " ORDER BY {key} {direction}, tf.computed DESC, tf.real DESC, tf.task_id LIMIT %(tasks)s"
)
_PAGE = (
    f" SELECT {_TASK_COLUMNS}, tf.held, tf.tokens, {{key}} FROM tf"
    " WHERE %(after)s::boolean IS NOT TRUE OR {key} {beyond} %(key)s OR ({key} = %(key)s"
    " AND (tf.computed < %(computed)s OR (tf.computed = %(computed)s"
    " AND (tf.real < %(real)s OR (tf.real = %(real)s AND tf.task_id > %(task)s)))))"
    " ORDER BY {key} {direction}, tf.computed DESC, tf.real DESC, tf.task_id LIMIT %(limit)s"
)
"""One page of a person's tasks in the chosen order, after the cursor's task (keyset: the sort value, then the
computed and real amounts and the ID)."""
_LISTED = {
    pages.PEOPLE: (
        "SELECT user_id AS id, false AS ends, {key} AS k, sum(computed) AS a, sum(real) AS b, user_id::text AS token,"
        " sum(real) AS real, sum(computed) AS computed, count(*) AS tasks, "
        + ", ".join(f"sum({name}) AS {name}" for name in _SPLIT.split(", "))
        + " FROM tf GROUP BY user_id"
    ),
    pages.TASKS: (
        "SELECT tf.task_id AS id, false AS ends, {key} AS k, tf.computed AS a, tf.real AS b, tf.task_id::text AS token,"
        f" tf.number, tf.wg_id, tf.state, tf.status, tf.user_id, tf.real, tf.computed, {_SPLIT}, tf.held, tf.tokens"
        " FROM tf"
    ),
    pages.MODELS: (
        "SELECT coalesce(c.key, r.key) AS id, coalesce(c.key, r.key) = '' AS ends, {key} AS k,"
        " coalesce(c.amount, 0) AS a, coalesce(r.amount, 0) AS b, md5(coalesce(c.key, r.key)) AS token,"
        " coalesce(c.tokens, 0) AS tokens, coalesce(c.amount, 0) AS computed, coalesce(r.amount, 0) AS real"
        f"{_MODEL_SPLIT}"
    ),
}
"""The lists of a page (`pages.read`), each in the order of the whole answer (`_PEOPLE`, `_TASKS`, `_MODELS`)."""
_PARTS_READ = tuple(_SPLIT.split(", "))
_READ: dict[str, tuple[str, ...]] = {
    pages.PEOPLE: ("real", "computed", "tasks", *_PARTS_READ),
    pages.TASKS: (
        *("number", "wg_id", "state", "status", "user_id", "real", "computed"),
        *_PARTS_READ,
        *("held", "tokens"),
    ),
    pages.MODELS: ("tokens", "computed", "real"),
}
"""The columns a page reads of each list after its `pages.FIXED` ones, in the order its rows take them."""
_SORTS = {pages.PEOPLE: PEOPLE_SORTS, pages.TASKS: TASK_SORTS, pages.MODELS: MODEL_SORTS}
PARTS = (pages.PEOPLE, pages.TASKS, pages.MODELS)
"""The lists of the overview a page reads (`part`)."""
PERSON_PARTS = (pages.TASKS, pages.MODELS)
"""The lists of a person's answer a page reads (`part`)."""
BASES = {
    source: (
        f" SELECT u.cost_basis FROM ({sessions}) s JOIN hub.usage_counter u ON u.session_id = s.session_id"
        " WHERE u.cost_basis IS NOT NULL GROUP BY u.cost_basis ORDER BY 1"
    )
    for source, sessions in kept.TOKEN_SESSIONS.items()
}
"""The token bases of an organization's span (also of the AI value overview); it reads no base relation."""
_VERSIONS = " SELECT price_version FROM pg WHERE by = 'version' ORDER BY 1"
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


_WHOLE: dict[str, tuple[str, ...]] = {
    pages.PEOPLE: ("(SELECT coalesce(sum(real), 0) FROM pg)", "(SELECT coalesce(sum(computed), 0) FROM tf)"),
    pages.TASKS: (),
    pages.MODELS: ("(SELECT coalesce(sum(computed), 0) FROM listed)",),
}
"""The sums beside a page (`pages.read`), the wholes of the shares of its rows: of the people the real and the computed
amount, of the models the computed amount of the tokens."""
_FIGURES = {
    "computed": (_TOTALS_COMPUTED, 5),
    "real": (_TOTALS_REAL, 5),
    "counts": (_COUNTS, 2),
    "series": (_SERIES, 4),
}
"""The statements of every whole answer with their number of columns (`gather`)."""
_MODELS_WIDTH = 5
_PEOPLE_WIDTH = 4 + len(COMPUTED) + len(REAL)
_TASKS_WIDTH = 8 + len(COMPUTED) + len(REAL)
_PAGE_WIDTH = _TASKS_WIDTH + 3
Found = dict[str, list[list[Any]]]


def gather(
    connection: Connection, base: str, statements: Mapping[str, tuple[str, int]], params: Mapping[str, Any]
) -> Found:
    """The rows of several statements over the base relations `base`, by name, each with its number of columns: read in
    one statement, so the base relations are computed once. A row comes as a list of JSON values (an ID as text)."""
    parts = []
    for statement, width in statements.values():
        names = [f"c{index}" for index in range(width)]
        values = ", ".join(f"q.{name}" for name in names)
        parts.append(
            f"(SELECT coalesce(json_agg(json_build_array({values})), '[]'::json)"
            f" FROM ({statement}) AS q({', '.join(names)}))"
        )
    found = connection.execute(f"{base} SELECT {', '.join(parts)}", params, prepare=False).fetchone()
    assert found is not None
    return dict(zip(statements, found, strict=True))


def rates(source: str) -> dict[str, tuple[str, int]]:
    """The statements of the overview's `rates` (`_rates`) with their number of columns."""
    return {"bases": (BASES[source], 1), "versions": (_VERSIONS, 1)}


def _sums(source: str, wanted: Sequence[str], *, person: bool) -> list[str]:
    """The relations of the sums of the computed costs by the `wanted` keys of `_COST_SETS` (`_RELATIONS`) by where they
    are read from: of the hour rows one pass by every key (`cg`, whose rows per task `_COMPUTED_TASKS` reads), of the
    kept sums the table kept by that key with the rows of `cost`; with `person` those of the person's tasks."""
    if not wanted:
        return []
    if source == kept.HOURS:
        found = {
            "bucket": "SELECT * FROM cg WHERE by = 'bucket'",
            "model": (
                "SELECT model_id, quantity AS tokens, amount AS value FROM cg WHERE by = 'model' AND source = 'tokens'"
            ),
        }
        before = [f"cg AS ({grouped('cost', _COST_SETS, wanted, _COST_SUMS)})"]
    else:
        found = {"bucket": kept.per_bucket(person=person), "model": kept.tokens_per_model("cost", person=person)}
        before = []
    return before + [f"{name} AS ({found[key]})" for key, name in _RELATIONS.items() if key in wanted]


def _base(source: str, person: bool, part: str | None = None) -> str:
    """The base relations of an answer (module docstring), the computed costs read from `source` (`kept.source`),
    restricted to one person's tasks with `person`; summed by every key or, for one page of `part`, by that list's key
    alone (the charges then in one sum per price list version, the whole of the shares of the people)."""
    with_tasks = part != pages.MODELS
    keys = tuple(_RELATIONS) if part is None else () if with_tasks else ("model",)
    paid = tuple(_PAID_SETS) if part is None else keys or ("version",)
    # of the hour rows alone the organization's sums per task come from the one pass of `_sums`
    in_pass = with_tasks and not person and source == kept.HOURS
    relations = [
        *(_of_person(source) if person else [f"cost AS ({kept.ROWS[source].format(also='')})"]),
        _PAID.format(of=_OF_MINE if person else ""),
        *_sums(source, ("task", *keys) if in_pass else keys, person=person),
        f"pg AS ({grouped('paid', _PAID_SETS, paid, _PAID_SUMS)})",
    ]
    if person and with_tasks:
        relations.append(f"tf AS {_OWN_TASKS}")
    elif with_tasks:
        computed = _COMPUTED_TASKS if in_pass else kept.task_rows(source, "cost")
        relations.append(f"tf AS {_summed_tasks(computed, every=False)}")
    return f"WITH {', '.join(relations)}"


def span_params(org: UUID, span: Span, user: UUID | None, *, buckets: bool = True) -> dict[str, Any]:
    """The query parameters of a span's statements: the organization, the half-open span, the starts of its buckets
    (`width_bucket`), its parts of days for the kept sums (`kept.params`; `buckets` False when no figure is per bucket)
    and the person (None: everybody)."""
    return {
        "org": org,
        "start": span.start,
        "end": span.end,
        "edges": list(span.edges),
        "user": user,
        **kept.params(span, buckets=buckets),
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
    """The sums of one answer's base relations (module docstring), of the rows of `_FIGURES`."""

    def __init__(self, found: Found) -> None:
        self.computed: dict[str, tuple[int, int, int, int]] = {
            source: (int(amount), int(quantity), int(unpriced), int(spread))
            for source, amount, quantity, unpriced, spread in found["computed"]
        }
        self.real: dict[str, list[int]] = {kind: [0, 0] for kind in REAL}
        self.without = [0, 0]
        for kind, without, amount, quantity, count in found["real"]:
            self.real[kind][0] += int(amount)
            self.real[kind][1] += int(quantity)
            if without:
                self.without[0] += int(amount)
                self.without[1] += int(count)
        self.tasks, self.people = (int(count) for count in found["counts"][0])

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


def _series(found: Found, span: Span) -> dict[str, Any]:
    width = len(span.edges)
    columns = {("c", source): [0] * width for source in COMPUTED} | {("r", kind): [0] * width for kind in REAL}
    for kind, source, bucket, amount in found["series"]:
        column = columns.get((kind, source))
        if column is not None:
            column[bucket] += int(amount)
    return {
        "buckets": [format_time(edge) for edge in span.edges],
        "computed": {source: columns[("c", source)] for source in COMPUTED},
        "real": {kind: columns[("r", kind)] for kind in REAL},
    }


def _models_by(sort: tuple[str, str]) -> tuple[str, int]:
    return _MODELS.format(key=MODEL_SORTS[sort[0]], direction=DIRECTIONS[sort[1]]), _MODELS_WIDTH


def _models(rows: Sequence[Sequence[Any]], tokens_total: int, limit: int | None = None) -> dict[str, Any]:
    """`models` of an answer, at most `limit` or, without one, `MODELS_MAX`; `models_count`, how many the span has
    before the cut, and without a `limit` `models_truncated: true` when that is more."""
    count = int(rows[0][-1]) if rows else 0
    found: dict[str, Any] = {
        "models": [_model_row(row, tokens_total) for row in rows],
        "models_count": count,
    }
    if limit is None and count > MODELS_MAX:
        found["models_truncated"] = True
    return found


def _model_row(row: Sequence[Any], tokens_total: int) -> dict[str, Any]:
    """An entry of `models` of `(model, tokens, computed, real, ...)`."""
    model, tokens, computed, real = row[:4]
    return {
        "model_id": model or None,
        "tokens": int(tokens),
        "computed_micro_usd": int(computed),
        "share": share(int(computed), tokens_total),
        "real_micro_usd": int(real),
    }


def _split(values: Sequence[Any]) -> tuple[dict[str, int], dict[str, int]]:
    computed = {source: int(values[index]) for index, source in enumerate(COMPUTED)}
    real = {kind: int(values[len(COMPUTED) + index]) for index, kind in enumerate(REAL)}
    return computed, real


def _person_row(row: Sequence[Any], real_total: int, computed_total: int) -> Row:
    """An entry of `by_person` of `(user, real, computed, tasks, *split)`."""
    user, real, computed, tasks, *split = row
    split_computed, split_real = _split(split)
    return {
        "user_id": str(user),
        "real_micro_usd": int(real),
        "computed_micro_usd": int(computed),
        "real_share": share(int(real), real_total),
        "computed_share": share(int(computed), computed_total),
        "tasks": int(tasks),
        "computed": split_computed,
        "real": split_real,
    }


def _task_row(row: Sequence[Any], readable: set[str]) -> Row:
    """An entry of `top_tasks` of `(task, number, wg, state, status, user, real, computed, ...)`."""
    task, number, wg, _state, _status, user, real, computed = row[:8]
    return {
        "task_id": str(task),
        "number": int(number),
        "wg_id": str(wg),
        "readable": str(wg) in readable,
        "responsible_id": str(user),
        "real_micro_usd": int(real),
        "computed_micro_usd": int(computed),
    }


def _own_task_row(row: Sequence[Any], readable: set[str]) -> Row:
    """An entry of a person's `tasks` of `(task, number, wg, state, status, user, real, computed, *split, held,
    tokens, ...)`; the state and status only of a task the caller reads."""
    task, number, wg, state, status, _user, real, computed, *rest = row
    split_computed, split_real = _split(rest)
    held, tokens = rest[len(COMPUTED) + len(REAL) :][:2]
    return {
        "task_id": str(task),
        "number": int(number),
        "wg_id": str(wg),
        "readable": str(wg) in readable,
        **({"state": state, "status": status} if str(wg) in readable else {}),
        "real_micro_usd": int(real),
        "computed_micro_usd": int(computed),
        "computed": split_computed,
        "real": split_real,
        "held_ms": int(held),
        "tokens": int(tokens),
    }


def _readable(connection: Connection, org: UUID, caller: UUID) -> set[str]:
    return {str(wg) for wg in readable_workgroups(connection, org, caller)}


def _rates(connection: Connection, rows: Found, params: Mapping[str, Any], *, admin: bool) -> dict[str, Any]:
    """`rates` of the overview, of the rows of `rates`; `market_prices` only for an `admin` of the organization
    (ADR-477 section 7: the market price list with its sources is the admins', as `GET /v1/orgs/{org}/market-prices`),
    left out for every other member."""
    found: dict[str, Any] = {
        "token_bases": [row[0] for row in rows["bases"]],
        "price_list_versions": [int(row[0]) for row in rows["versions"]],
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
    limit: int | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/costs` (module docstring); `people_sort`, `tasks_sort` and `models_sort` are
    `(key, direction)` of `PEOPLE_SORTS` / `TASK_SORTS` / `MODEL_SORTS` and `DIRECTIONS` (`parse_sort`); `limit` is the
    most rows of each list, in place of the caps."""
    source = kept.source(connection, org, span)
    base, params = _base(source, False), span_params(org, span, None)
    people_limit = limit or (PEOPLE_MAX if all_people else PEOPLE_OVERVIEW)
    tasks_limit = limit or (TASKS_MAX if all_tasks else TASKS_OVERVIEW)
    people_sql = _PEOPLE.format(key=PEOPLE_SORTS[people_sort[0]], direction=DIRECTIONS[people_sort[1]])
    tasks_sql = _TASKS.format(key=TASK_SORTS[tasks_sort[0]], direction=DIRECTIONS[tasks_sort[1]])
    statements = {
        **_FIGURES,
        **rates(source),
        "models": _models_by(models_sort),
        "people": (people_sql, _PEOPLE_WIDTH),
        "tasks": (tasks_sql, _TASKS_WIDTH),
    }
    limits = {"people": people_limit, "tasks": tasks_limit, "models": limit or MODELS_MAX}
    found = gather(connection, base, statements, params | limits)
    figures = Figures(found)
    totals = figures.totals() | {
        "people": figures.people,
        "without_task": {"real_micro_usd": figures.without[0], "charges": figures.without[1]},
    }
    by_person = [_person_row(row, figures.real_total, figures.computed_total) for row in found["people"]]
    readable = _readable(connection, org, caller)
    top_tasks = [_task_row(row, readable) for row in found["tasks"]]
    body: dict[str, Any] = {
        "org_id": str(org),
        **_head(connection, span, now),
        "totals": totals,
        "by_type": figures.by_type(),
        **_models(found["models"], figures.amount("tokens"), limit),
        "by_person": by_person,
        "people_more": figures.people - len(by_person),
        "series": _series(found, span),
        "top_tasks": top_tasks,
        "tasks_more": figures.tasks - len(top_tasks),
        "rates": _rates(connection, found, params, admin=rights.can(connection, caller, rights.ORG_ADMIN, org_id=org)),
        # the caps this answer cut its lists at, so a client copies no constant
        "limits": limits,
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
    """`(sort value, computed, real, task)` of a `before`; `400 request_invalid` (`/before`) for any other text, also
    for a number longer than those of a page's cursor (`pages.DIGITS`)."""
    parts = text.split("_")
    try:
        if len(parts) != 4 or not all(part.isdigit() and len(part) <= pages.DIGITS for part in parts[:3]):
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
    limit: int | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/costs/people/{user}` (module docstring): the person's figures, their models in
    the order `models_sort` and one page of their tasks in the order `sort` (`TASK_SORTS`, default as `top_tasks`),
    after the cursor `after` (`parse_cursor`, which the route applies to `before` before the membership is checked).
    `limit` is the most rows of both lists, in place of `PAGE_MAX` and `MODELS_MAX`."""
    tasks_limit = limit or PAGE_MAX
    base, params = _base(kept.source(connection, org, span), True), span_params(org, span, user)
    key, direction = sort
    page_sql = _PAGE.format(
        key=TASK_SORTS[key], beyond="<" if direction == "desc" else ">", direction=DIRECTIONS[direction]
    )
    found = gather(
        connection,
        base,
        {**_FIGURES, "models": _models_by(models_sort), "tasks": (page_sql, _PAGE_WIDTH)},
        {
            **params,
            "after": after is not None,
            "key": None if after is None else after[0],
            "computed": None if after is None else after[1],
            "real": None if after is None else after[2],
            "task": None if after is None else after[3],
            "limit": tasks_limit + 1,
            "models": limit or MODELS_MAX,
        },
    )
    figures, page = Figures(found), found["tasks"]
    readable = _readable(connection, org, caller)
    tasks = [_own_task_row(row, readable) for row in page[:tasks_limit]]
    following = None
    if len(page) > tasks_limit:
        last = tasks[-1]
        value = int(page[tasks_limit - 1][-1])
        following = cursor(value, last["computed_micro_usd"], last["real_micro_usd"], UUID(last["task_id"]))
    return {
        "org_id": str(org),
        "user_id": str(user),
        **_head(connection, span, now),
        "totals": figures.totals(),
        "by_type": figures.by_type(),
        **_models(found["models"], figures.amount("tokens"), limit),
        "series": _series(found, span),
        "tasks": tasks,
        "next": following,
        "limits": {"tasks": tasks_limit, "models": limit or MODELS_MAX},
    }


def page(
    connection: Connection,
    org: UUID,
    caller: UUID,
    span: Span,
    now: datetime,
    *,
    wanted: pages.Wanted,
    sort: tuple[str, str],
    person: UUID | None = None,
) -> dict[str, Any]:
    """One page of one list of the overview (`PARTS`) or, with `person`, of that person's answer (`PERSON_PARTS`): the
    rows of the whole answer in its order `sort`, the total and the next cursor (`pages.read`). A share stays that of
    the whole span."""
    part = str(wanted.part)
    base = _base(kept.source(connection, org, span), person is not None, part)
    params = span_params(org, span, person, buckets=False)
    statement = _LISTED[part].format(key=_SORTS[part][sort[0]])
    found = pages.read(
        connection,
        base,
        statement,
        params,
        wanted,
        columns=_READ[part],
        descending=sort[1] == "desc",
        whole=_WHOLE[part],
    )
    rows: list[Row]
    if part == pages.MODELS:
        field, rows = "models", [_model_row(row, found.whole[0]) for row in found.rows]
    elif part == pages.PEOPLE:
        field, rows = "by_person", [_person_row(row, *found.whole) for row in found.rows]
    else:
        readable = _readable(connection, org, caller)
        field, task_row = ("top_tasks", _task_row) if person is None else ("tasks", _own_task_row)
        rows = [task_row(row, readable) for row in found.rows]
    return {
        "org_id": str(org),
        **({} if person is None else {"user_id": str(person)}),
        **_head(connection, span, now),
        "part": part,
        field: rows,
        "next_before": found.next_before,
        "total": found.total,
    }
