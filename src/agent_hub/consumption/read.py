"""What a task has consumed (ADR-477; 03-api.md section 4.11, 02-data-model.md section 2.8).

`task_consumption(task)` is the answer of `GET /v1/tasks/{task}/consumption`: the summary of the whole task - the sum
over all its sessions (main sessions, subagents at every depth, recovered and failed-over sessions: every session row
of the task) and their work VMs - the split per model, and the breakdown, one row per session and per work VM.

- **AI**: the counters of `usage_counter` (requests; input, output, cache-read, cache-write and thinking tokens;
  `tokens` is input + output + cache read + cache write, as the charges count them); per model from
  `usage_model_counter`, and what no model was reported for as one row with `model_id` null. The summary also names
  `cache_tokens` (cache read + cache write) and `context_share`: the share of its context window the current main
  session's last request filled (the newest session of depth 0, as the task row's `main_session_id`), null without
  its counter or a known window - the figures of the chat's usage strip (06-web.md section 5.2).
  `agent_hub.consumption.totals.usage_totals` computes them, with the input and output tokens, the comparison value
  and its bases, for this summary, for `usage` of `GET /v1/tasks/{task}` and for `task_usage` of the `session` frame
  of an outbox push with `usage` items (one per session and push, after its commit, `usage_totals_of`), so the strip
  never reads this whole answer and every client shows the same numbers.
- **Cost**, two figures kept apart: `charged_micro_usd`, the real charges of `hub.charge` (0 for work on a
  subscription or an own key), and `value_micro_usd`, the counters' `cost_micro_usd` with its `cost_basis`
  (`provider`, `list_price`, `subscription_equivalent`): a comparison value, never money spent.
- **Runtime**: per session creation to end (to the hub clock while it runs), summed for the task; per work VM the
  seconds its samples cover (`measured_ms`).
- **CPU and memory**: per session and work VM the totals folded into `metric_total` (`agent_hub.monitoring.rollup`)
  plus the rollups after the fold cursor (the live part of the last hours), so the figures grow while the task works
  and stay after the monitoring retention. `cpu`: the core seconds (integral of the measured use, 1.0 = one core), the
  mean and the peak in cores and the measured seconds; `memory`: the mean and the peak in bytes, the memory time in
  GiB-hours and the measured seconds. Null when it was never measured - never 0. The measured use is not priced: the
  equivalent prices the reservation. `measured_at`: the newest sample of the task's entities (the end of the newest
  folded bucket once the raw samples are gone), null without any.
- **USD equivalent** (`equivalent`, ADR-477 section 7), per session and for the task: the AI tokens' comparison value
  (`value_micro_usd`) plus the capacity the session's VMs reserved over the time they were held and the network egress
  of the session and its work VMs (`reservation_counter`, each part at the market price of its time,
  `agent_hub.consumption.prices`; the egress of the rollups after the fold cursor is added live, at the price of each
  bucket's start): per resource its quantity in the price's unit, the priced amount and the quantity no price was in
  force for (left out of the total, shown "without a price"). `held_ms` is the VM time the sessions bore. A comparison
  value at market prices - never money spent, never the charges. Its `vcpu` and `memory` quantities (vCPU-hours and
  GiB-hours) are the task's one reserved-capacity figure; `sizes` names the cores, MiB and disk GiB of each old work
  VM size name (the history table of `agent_hub.consumption.outbox`), so a client still shows the size of a test run
  stored before the VM packages without a table of its own; a run of the packages names its cores itself.
- **Subscriptions** (`subscriptions`, ADR-103 section 5), per session of the breakdown: the subscriptions that
  served it with their figures, the one in use now and the tokens no subscription holds
  (`agent_hub.subscriptions.sessions`).

The breakdown is newest first (sessions by creation, work VMs by their last bucket), at most `ROWS_MAX` rows of each
list (`truncated: true` when one was cut); the summary always covers everything. With `rows` (`limit` of the request,
contracts/changes/LISTS-HUB-PARTS.md) each list has at most that many rows beside `sessions_total` and `workvms_total`,
the rows of the whole lists counted up to `TOTAL_MAX` + 1, and is never `truncated`. `session_page` and `workvm_page`
answer the two lists page by page, with the same rows: a page of the sessions reads the figures of its sessions alone,
a page of the work VMs orders by the last bucket of each, so it reads the figures of the task.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.consumption import prices
from agent_hub.consumption.outbox import SIZE_CAPACITY
from agent_hub.consumption.totals import STRIP, usage_totals
from agent_hub.crypto.encoding import format_time
from agent_hub.events import paging
from agent_hub.events.totals import TOTAL_MAX
from agent_hub.monitoring.rollup import (
    BUCKET_SECONDS,
    FIGURE_NAMES,
    FIGURES_SQL,
    SAMPLE_SECONDS,
    egress_deltas,
    egress_price,
    ran,
)
from agent_hub.sessions.rows import model_label
from agent_hub.subscriptions import sessions as served

Connection = psycopg.Connection[Any]
ROWS_MAX = 1000
GIB = 2**30
AI = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
SIZES = {
    size: {"cpus": cpus, "memory_mib": memory, "disk_gib": disk} for size, (cpus, memory, disk) in SIZE_CAPACITY.items()
}
"""The capacity each old work VM size name reserved (`sizes` of the answer, history; the one table of
`agent_hub.consumption.outbox`)."""
_SUMMED = ("samples", "measured_seconds", "cpu_seconds", "mem_seconds")
_INTEGRALS = ("cpu_core_seconds", "mem_byte_seconds")

_SESSIONS = (
    "SELECT s.id, s.parent_session_id, s.depth, s.state, s.model_id, s.created_at, s.ended_at, s.model_access,"
    f" {', '.join(f'coalesce(u.{name}, 0)' for name in AI)}, coalesce(u.cost_micro_usd, 0), u.cost_basis,"
    " (SELECT coalesce(sum(c.amount_micro_usd), 0) FROM hub.charge c WHERE c.session_id = s.id)"
    " FROM hub.session s LEFT JOIN hub.usage_counter u ON u.session_id = s.id WHERE s.task_id = %(task)s"
)
_NEWEST_FIRST = " ORDER BY s.created_at DESC, s.id DESC"
_SUMMARY = (
    f"SELECT count(*), {', '.join(f'coalesce(sum(u.{name}), 0)' for name in AI)},"
    " (SELECT coalesce(sum(c.amount_micro_usd), 0) FROM hub.charge c WHERE c.task_id = %(task)s),"
    " coalesce(sum(floor(greatest(extract(epoch FROM coalesce(s.ended_at, %(now)s) - s.created_at), 0) * 1000)), 0)"
    " FROM hub.session s LEFT JOIN hub.usage_counter u ON u.session_id = s.id WHERE s.task_id = %(task)s"
)
"""The number of sessions of the task, their counters, their charges and their runtime in milliseconds: what the
summary adds up from the rows of `_SESSIONS`, for an answer that lists only the first of them."""
_MODELS = (
    f"SELECT m.model_id, {', '.join(f'sum(m.{name})' for name in AI)}, sum(m.cost_micro_usd)"
    " FROM hub.usage_model_counter m JOIN hub.session s ON s.id = m.session_id WHERE s.task_id = %s GROUP BY m.model_id"
)
_WORKVMS = (
    "SELECT u.entity_id, w.session_id FROM (SELECT DISTINCT m.entity_id FROM hub.metric_sample m"
    " WHERE m.entity_kind = 'workvm' AND m.session_id IN (SELECT id FROM hub.session WHERE task_id = %(task)s)) u"
    " CROSS JOIN LATERAL (SELECT m.session_id FROM hub.metric_sample m"
    " WHERE m.entity_kind = 'workvm' AND m.entity_id = u.entity_id"
    " AND EXISTS (SELECT 1 FROM hub.session s WHERE s.id = m.session_id AND s.task_id = %(task)s)"
    " ORDER BY m.ts DESC LIMIT 1) w ORDER BY u.entity_id"
)
"""The work VMs of the task's raw samples, each with the session of the task that used it last: its newest sample is one
probe of the primary key, so the samples of the task are not sorted."""
_GIVEN = (
    "SELECT 'workvm'::text AS entity_kind, w.entity_id, w.session_id"
    " FROM unnest(%(workvms)s::text[], %(owners)s::uuid[]) w (entity_id, session_id)"
)
_ENTITIES = (
    "WITH ents AS (SELECT 'session'::text AS entity_kind, s.id::text AS entity_id, s.id AS session_id"
    " FROM hub.session s WHERE s.task_id = %(task)s"
    f" UNION ALL {_GIVEN})"
)
"""The sessions and the work VMs of the task; the work VMs are read once per answer (`_of_task`), because every
statement over them would read the task's raw samples again."""
_SINCE = "coalesce((SELECT max(folded_through) FROM hub.metric_rollup_cursor), '-infinity')"
"""The fold cursor: the rollups from here on are the live part (not folded yet)."""


def _figures_of(entities: str, where: str = "") -> str:
    """The figures of the relation `ents` that `entities` (a `WITH`) names: the folded totals of the task that match
    `where` and the live rollups after the fold cursor in one statement: one snapshot, so a rollup pass that commits
    meanwhile is either wholly in the totals or wholly in the live part (never in neither)."""
    return (
        f"{entities}, cursor AS (SELECT {_SINCE} AS since)"
        f" SELECT entity_kind, entity_id, session_id, {', '.join(FIGURE_NAMES)} FROM hub.metric_total"
        f" WHERE task_id = %(task)s{where}"
        f" UNION ALL SELECT ents.entity_kind, ents.entity_id, ents.session_id, {FIGURES_SQL} FROM ents"
        " JOIN hub.metric_rollup r ON r.entity_kind = ents.entity_kind AND r.entity_id = ents.entity_id"
        " AND r.ts >= (SELECT since FROM cursor) GROUP BY ents.entity_kind, ents.entity_id, ents.session_id"
    )


_FIGURES_OF_TASK = _figures_of(_ENTITIES)
_FIGURES_OF_WORKVMS = _figures_of(f"WITH ents AS ({_GIVEN})", " AND entity_kind = 'workvm'")
_SUM_OF = {**dict.fromkeys(FIGURE_NAMES, "max"), **dict.fromkeys((*_SUMMED, *_INTEGRALS), "sum"), "first_at": "min"}
_FIGURES_OF_SESSIONS = (
    f"SELECT {', '.join(f'{_SUM_OF[name]}({name})' for name in FIGURE_NAMES)} FROM hub.metric_total"
    " WHERE task_id = %(task)s AND entity_kind = 'session' HAVING count(*) > 0"
    f" UNION ALL SELECT {FIGURES_SQL} FROM hub.metric_rollup r WHERE r.entity_kind = 'session' AND r.ts >= {_SINCE}"
    " AND r.entity_id IN (SELECT id::text FROM hub.session WHERE task_id = %(task)s) HAVING count(*) > 0"
)
"""The figures of all sessions of the task as one, by the rules of `combine`: the folded part and the live part. The
database adds the measured seconds in another order than `combine`, so a sum of CPU or memory may differ in its last
digit."""
_NEWEST = (
    f"{_ENTITIES} SELECT max(m.ts) FROM ents JOIN hub.metric_sample m ON m.entity_kind = ents.entity_kind"
    f" AND m.entity_id = ents.entity_id AND {ran('m')}"
)
"""The newest sample of the task's entities that counts (`ran`: a stopped work VM's sample is no measurement)."""


def live_egress(owners: str, owner: str, where: str) -> str:
    """The live egress (ADR-477 section 7): per owner (`owner`, a column of the relation `owners` with its
    `entity_kind` and `entity_id`), entity and egress price the bytes of the rollups after the fold cursor that match
    `where` (over the rollup row `r`) - `owner, resource, price_id, quantity`, the rows the fold will add to
    `reservation_counter`."""
    deltas = egress_deltas(f"r.ts >= {_SINCE} AND {where}")
    return (
        f"SELECT o.{owner}, 'egress'::text AS resource, x.price_id, sum(x.bytes) AS quantity"
        f" FROM (SELECT d.*, {egress_price('d.ts')} AS price_id FROM ({deltas}) d WHERE d.bytes > 0) x"
        f" JOIN {owners} o ON o.entity_kind = x.entity_kind AND o.entity_id = x.entity_id"
        f" GROUP BY o.{owner}, x.entity_kind, x.entity_id, x.price_id"
    )


_OF_TASK = "(r.entity_kind, r.entity_id) IN (SELECT entity_kind, entity_id FROM ents)"
_RESERVED = (
    f"{_ENTITIES}, parts AS (SELECT r.session_id, r.resource, r.price_id, r.quantity FROM hub.reservation_counter r"
    " JOIN hub.session s ON s.id = r.session_id WHERE s.task_id = %(task)s"
    f" UNION ALL {live_egress('ents', 'session_id', _OF_TASK)})"
    f" SELECT r.session_id, r.resource, r.quantity, {prices.AMOUNT_SQL} FROM parts r"
    " LEFT JOIN hub.market_price p ON p.id = r.price_id"
)
"""Every reservation row of the task's sessions and the egress not folded yet, each with its amount (null: no price
was in force, or `held`), in one statement: a fold that commits meanwhile is wholly in one of the two."""

_OWNED = (
    "WITH ents AS (SELECT 'session'::text AS entity_kind, s.id::text AS entity_id, s.id AS session_id"
    " FROM hub.session s WHERE s.id = ANY(%(only)s)"
    " UNION ALL SELECT 'workvm', w.entity_id, w.session_id"
    " FROM (SELECT DISTINCT ON (m.entity_id) m.entity_id, m.session_id"
    " FROM hub.metric_sample m WHERE m.entity_kind = 'workvm' AND m.entity_id IN (SELECT o.entity_id"
    " FROM hub.metric_sample o WHERE o.entity_kind = 'workvm' AND o.session_id = ANY(%(only)s))"
    " AND m.session_id IN (SELECT id FROM hub.session WHERE task_id = %(task)s)"
    " ORDER BY m.entity_id, m.ts DESC) w WHERE w.session_id = ANY(%(only)s))"
)
"""`_ENTITIES` of the sessions `only`: a work VM still belongs to the session of the task that used it last."""
_FIGURES_OF = (
    f"SELECT session_id, {', '.join(FIGURE_NAMES)} FROM hub.metric_total"
    " WHERE entity_kind = 'session' AND entity_id = ANY(%(names)s)"
    f" UNION ALL SELECT r.entity_id::uuid, {FIGURES_SQL} FROM hub.metric_rollup r"
    f" WHERE r.entity_kind = 'session' AND r.entity_id = ANY(%(names)s) AND r.ts >= {_SINCE} GROUP BY r.entity_id"
)
"""The figures of the sessions themselves, as `_FIGURES_OF_TASK` reads them."""
_RESERVED_OF = (
    f"{_OWNED}, parts AS (SELECT r.session_id, r.resource, r.price_id, r.quantity FROM hub.reservation_counter r"
    " WHERE r.session_id = ANY(%(only)s)"
    f" UNION ALL {live_egress('ents', 'session_id', _OF_TASK)})"
    f" SELECT r.session_id, r.resource, r.quantity, {prices.AMOUNT_SQL} FROM parts r"
    " LEFT JOIN hub.market_price p ON p.id = r.price_id"
)
"""`_RESERVED` of the sessions `only`."""
_RESERVED_SUM = (
    f"SELECT x.resource, sum(x.quantity), sum(x.amount), x.amount IS NULL FROM ({_RESERVED}) x (session, resource,"
    " quantity, amount) GROUP BY x.resource, x.amount IS NULL"
)
"""`_RESERVED` added up over the sessions: per resource the priced part and the part without a price."""

ORDERS = ("tokens", "value", "core_time", "memory_peak", "runtime", "equivalent")
"""The figures a task list can be ordered by (ADR-477 sections 4 and 7; `agent_hub.tasks.read.list_tasks`), each an
integer: tokens, the comparison value in micro-USD, the CPU core time in core milliseconds, the memory peak in bytes,
the runtime of the sessions in milliseconds and the USD equivalent in micro-USD; the CPU and the memory are null when
never measured (`MEASURED`: never 0, ordered last)."""
MEASURED = ("core_time", "memory_peak")
_TASK_ENTITIES = (
    "(SELECT 'session'::text AS entity_kind, s.id::text AS entity_id, s.task_id FROM hub.session s"
    " UNION SELECT DISTINCT 'workvm', m.entity_id, s.task_id FROM hub.metric_sample m"
    " JOIN hub.session s ON s.id = m.session_id WHERE m.entity_kind = 'workvm')"
)
"""Every session and work VM with its task (a work VM through the sessions its raw samples name)."""
LIVE = (
    "live AS (SELECT x.task_id,"
    f" sum(r.cpu_ratio_avg::float8 * least(r.samples * {SAMPLE_SECONDS}, {BUCKET_SECONDS})) AS cpu,"
    f" max(r.mem_used_bytes_max)::bigint AS mem FROM hub.metric_rollup r JOIN {_TASK_ENTITIES} x"
    " ON x.entity_kind = r.entity_kind AND x.entity_id = r.entity_id"
    f" WHERE r.ts >= {_SINCE} GROUP BY x.task_id),"
    f" live_egress AS (SELECT r.task_id, sum({prices.AMOUNT_SQL}) AS amount"
    f" FROM ({live_egress(_TASK_ENTITIES, 'task_id', "r.entity_kind IN ('session', 'workvm')")}) r"
    " JOIN hub.market_price p ON p.id = r.price_id GROUP BY r.task_id)"
)
"""Per task the CPU core seconds and the memory peak of the rollups after the fold cursor (`live`) and the micro-USD of
their egress (`live_egress`, each row rounded as `task_consumption` rounds it), computed once per statement (`WITH`): a
task list ordered by a figure reads them with one pass over the live rollups, not one per task."""
ORDER_FROM = "hub.task t LEFT JOIN live lv ON lv.task_id = t.id LEFT JOIN live_egress le ON le.task_id = t.id"
"""The rows `order_figures` reads: the task `t` with its live rollups `lv` and their egress `le` (`LIVE`)."""


def order_figures(now: datetime) -> dict[str, str]:
    """The SQL of each figure of `ORDERS` over the task row `t` and its live rollups `lv` (`ORDER_FROM`; the same sums
    as `task_consumption`); `now` (the hub clock, a formatted time, never input) ends the runtime of a running
    session."""
    usage = "FROM hub.session s JOIN hub.usage_counter u ON u.session_id = s.id WHERE s.task_id = t.id"
    stored = "FROM hub.metric_total k WHERE k.task_id = t.id"
    return {
        "tokens": f"(SELECT coalesce(sum({' + '.join(f'u.{name}' for name in TOKENS)}), 0) {usage})::bigint",
        "value": f"(SELECT coalesce(sum(u.cost_micro_usd), 0) {usage})::bigint",
        # null when never measured (the sum and the maximum of nothing), never 0
        "core_time": (
            f"round(1000 * (SELECT sum(part) FROM (SELECT k.cpu_core_seconds AS part {stored}"
            " UNION ALL SELECT lv.cpu) parts))::bigint"
        ),
        "memory_peak": (
            f"(SELECT max(part) FROM (SELECT k.mem_peak_bytes AS part {stored} UNION ALL SELECT lv.mem) parts)"
        ),
        "runtime": (
            "(SELECT coalesce(sum(floor(greatest(extract(epoch FROM coalesce(s.ended_at,"
            f" '{format_time(now)}'::timestamptz) - s.created_at), 0) * 1000)), 0)"
            " FROM hub.session s WHERE s.task_id = t.id)::bigint"
        ),
        "equivalent": (
            f"((SELECT coalesce(sum(u.cost_micro_usd), 0) {usage})"
            f" + (SELECT coalesce(sum({prices.AMOUNT_SQL}), 0) FROM hub.reservation_counter r"
            " JOIN hub.session s ON s.id = r.session_id JOIN hub.market_price p ON p.id = r.price_id"
            " WHERE s.task_id = t.id) + coalesce(le.amount, 0))::bigint"
        ),
    }


def combine(a: Mapping[str, Any] | None, b: Mapping[str, Any]) -> dict[str, Any]:
    """Two figure sets of `FIGURE_NAMES` as one: counts and integrals add (null only when both are null), peaks and
    the last bucket are the larger, the first bucket the smaller."""
    if a is None:
        return dict(b)
    merged: dict[str, Any] = {}
    for name in FIGURE_NAMES:
        left, right = a[name], b[name]
        if name in _SUMMED:
            merged[name] = left + right
        elif left is None or right is None:
            merged[name] = right if left is None else left
        elif name in _INTEGRALS:
            merged[name] = left + right
        elif name == "first_at":
            merged[name] = min(left, right)
        else:
            merged[name] = max(left, right)
    return merged


def cpu_json(figures: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The CPU of a figure set, null when it was never measured."""
    if figures is None or figures["cpu_core_seconds"] is None:
        return None
    core = float(figures["cpu_core_seconds"])
    seconds = int(figures["cpu_seconds"])
    return {
        "core_seconds": core,
        "mean_cores": core / seconds,
        "peak_cores": float(figures["cpu_peak"]),
        "measured_seconds": seconds,
    }


def memory_json(figures: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The memory of a figure set, null when it was never measured."""
    if figures is None or figures["mem_byte_seconds"] is None:
        return None
    integral = float(figures["mem_byte_seconds"])
    seconds = int(figures["mem_seconds"])
    return {
        "mean_bytes": round(integral / seconds),
        "peak_bytes": int(figures["mem_peak_bytes"]),
        "gib_hours": integral / GIB / 3600,
        "measured_seconds": seconds,
    }


def _figures(row: Iterable[Any]) -> dict[str, Any]:
    return dict(zip(FIGURE_NAMES, row, strict=True))


def _of_task(connection: Connection, task: UUID) -> dict[str, Any]:
    """The values of the statements over `_ENTITIES`."""
    rows = connection.execute(_WORKVMS, {"task": task}).fetchall()
    return {"task": task, "workvms": [row[0] for row in rows], "owners": [row[1] for row in rows]}


def _entity_figures(
    connection: Connection, statement: str, of: Mapping[str, Any]
) -> dict[tuple[str, str], tuple[UUID, dict[str, Any]]]:
    """Per entity `(kind, id)` of the task its session and its figures: the folded totals plus the live rollups."""
    found: dict[tuple[str, str], tuple[UUID, dict[str, Any]]] = {}
    for row in connection.execute(statement, of).fetchall():
        key = (row[0], row[1])
        known = found.get(key)
        found[key] = (row[2], combine(None if known is None else known[1], _figures(row[3:])))
    return found


def _measured_at(connection: Connection, of: Mapping[str, Any], entities: Iterable[Mapping[str, Any]]) -> str | None:
    raw = cast(tuple[datetime | None], connection.execute(_NEWEST, of).fetchone())[0]
    if raw is not None:
        return format_time(raw)
    ends = [figures["last_at"] + timedelta(seconds=BUCKET_SECONDS) for figures in entities]
    return format_time(max(ends)) if ends else None


def _ai(values: Iterable[Any]) -> dict[str, int]:
    found = {name: int(value) for name, value in zip(AI, values, strict=True)}
    return {**found, "tokens": sum(found[name] for name in TOKENS)}


def _workvm_json(workvm: str, session: UUID, figures: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "workvm_id": workvm,
        "session_id": str(session),
        "measured_ms": int(figures["measured_seconds"]) * 1000,
        "first_at": format_time(figures["first_at"]),
        "last_at": format_time(figures["last_at"] + timedelta(seconds=BUCKET_SECONDS)),
        "cpu": cpu_json(figures),
        "memory": memory_json(figures),
    }


def _models(connection: Connection, task: UUID, total: Mapping[str, int], value: int) -> list[dict[str, Any]]:
    """The split per model, most tokens first; the rest no model was reported for as `model_id` null."""
    rows = []
    rest = {name: total[name] for name in AI}
    rest_value = value
    for model, *values in connection.execute(_MODELS, (task,)).fetchall():
        ai = _ai(values[: len(AI)])
        for name in AI:
            rest[name] -= ai[name]
        rest_value -= int(values[-1])
        rows.append({"model_id": model, "model_label": model_label(model), **ai, "value_micro_usd": int(values[-1])})
    if any(rest.values()) or rest_value:
        nameless = {"model_id": None, "model_label": None}
        rows.append({**nameless, **_ai(rest[name] for name in AI), "value_micro_usd": rest_value})
    return sorted(rows, key=lambda row: (-row["tokens"], row["model_id"] is None, row["model_id"] or ""))


class Reserved:
    """The reservation rows of one session or of the task, summed per resource (module docstring)."""

    def __init__(self) -> None:
        self.held = 0
        self.quantity: dict[str, int] = {}
        self.unpriced: dict[str, int] = {}
        self.amount: dict[str, int] = {}

    def add(self, resource: str, quantity: int, amount: int | None) -> None:
        if resource == "held":
            self.held += quantity
            return
        self.quantity[resource] = self.quantity.get(resource, 0) + quantity
        if amount is None:
            self.unpriced[resource] = self.unpriced.get(resource, 0) + quantity
        else:
            self.amount[resource] = self.amount.get(resource, 0) + amount

    def json(self, tokens_micro_usd: int) -> dict[str, Any]:
        """The `equivalent` object with the tokens' comparison value (module docstring)."""
        resources = [
            {
                "resource": resource,
                "unit": prices.UNITS[resource],
                "quantity": self.quantity[resource] / prices.DIVISORS[resource],
                "amount_micro_usd": self.amount.get(resource, 0),
                "unpriced_quantity": self.unpriced.get(resource, 0) / prices.DIVISORS[resource],
            }
            for resource in prices.PRICED
            if self.quantity.get(resource, 0) > 0
        ]
        return {
            "total_micro_usd": tokens_micro_usd + sum(self.amount.values()),
            "tokens_micro_usd": tokens_micro_usd,
            "resources": resources,
            "held_ms": self.held,
            "unpriced": sorted(self.unpriced),
        }


def _reserved(
    connection: Connection, of: Mapping[str, Any], only: list[UUID] | None = None
) -> tuple[Reserved, dict[UUID, Reserved]]:
    """The reservations of the task and of each of its sessions, or of the sessions `only` and the sum of these."""
    total, per_session = Reserved(), dict[UUID, Reserved]()
    statement, values = (_RESERVED, of) if only is None else (_RESERVED_OF, {"task": of["task"], "only": only})
    for session, resource, quantity, amount in connection.execute(statement, values).fetchall():
        for target in (total, per_session.setdefault(session, Reserved())):
            target.add(resource, int(quantity), None if amount is None else int(amount))
    return total, per_session


@dataclass(frozen=True)
class _Row:
    """A session of the breakdown: what its subscriptions need beside its row."""

    session: UUID
    of: served.Of
    body: dict[str, Any]


def _session_json(row: tuple[Any, ...], now: datetime, figures: Mapping[str, Any] | None, held: Reserved) -> _Row:
    """The row of a session of the breakdown (`_SESSIONS`), its figures and its reservations; the subscriptions follow
    (`_with_subscriptions`)."""
    session_id, parent, depth, state, model, created, ended, access = row[:8]
    ai = _ai(row[8 : 8 + len(AI)])
    cost = int(row[-3])
    return _Row(
        session_id,
        (access, ai["tokens"], ended is not None),
        {
            "session_id": str(session_id),
            "parent_session_id": None if parent is None else str(parent),
            "depth": depth,
            "role": "main" if depth == 0 else "subagent",
            "state": state,
            "model_id": model,
            "model_label": model_label(model),
            "created_at": format_time(created),
            "ended_at": None if ended is None else format_time(ended),
            "runtime_ms": _runtime_ms(row, now),
            **ai,
            "value_micro_usd": cost,
            "cost_basis": row[-2],
            "charged_micro_usd": int(row[-1]),
            "cpu": cpu_json(figures),
            "memory": memory_json(figures),
            "equivalent": held.json(cost),
        },
    )


def _runtime_ms(row: tuple[Any, ...], now: datetime) -> int:
    """The runtime of a row of `_SESSIONS`."""
    return max(int(((row[6] or now) - row[5]) / timedelta(milliseconds=1)), 0)


def _with_subscriptions(connection: Connection, rows: list[_Row]) -> list[dict[str, Any]]:
    found = served.served(connection, {row.session: row.of for row in rows})
    return [{**row.body, "subscriptions": found[row.session]} for row in rows]


def _workvms(
    entities: Mapping[tuple[str, str], tuple[UUID, dict[str, Any]]],
) -> list[tuple[str, UUID, dict[str, Any]]]:
    """The work VMs of the task, the last bucket first."""
    return sorted(
        (
            (entity_id, session, figures)
            for (kind, entity_id), (session, figures) in entities.items()
            if kind != "session"
        ),
        key=lambda item: (item[2]["last_at"], item[0]),
        reverse=True,
    )


def _own_figures(connection: Connection, only: list[UUID]) -> dict[UUID, dict[str, Any]]:
    """The figures of the sessions `only`, each without its work VMs."""
    own: dict[UUID, dict[str, Any]] = {}
    if only:
        for session, *figures in connection.execute(_FIGURES_OF, {"names": [str(name) for name in only]}).fetchall():
            own[session] = combine(own.get(session), _figures(figures))
    return own


def session_page(connection: Connection, task: UUID, now: datetime, window: paging.Window) -> dict[str, Any]:
    """One page of the sessions of the breakdown (module docstring); the caller checked `task:read`."""
    values: dict[str, Any] = {"task": task, "limit": window.limit + 1, "bound": TOTAL_MAX + 1}
    behind = ""
    if window.before is not None:
        behind = " AND (s.created_at, s.id) < (%(at)s, %(id)s)"
        values["at"], values["id"] = window.before
    counted = connection.execute(
        "SELECT count(*) FROM (SELECT 1 FROM hub.session WHERE task_id = %(task)s LIMIT %(bound)s) c", values
    ).fetchone()
    rows, more = paging.cut(
        connection.execute(f"{_SESSIONS}{behind}{_NEWEST_FIRST} LIMIT %(limit)s", values).fetchall(), window.limit
    )
    only = [row[0] for row in rows]
    own = _own_figures(connection, only)
    _total, held = _reserved(connection, values, only) if only else (None, {})
    listed = [_session_json(row, now, own.get(row[0]), held.get(row[0], Reserved())) for row in rows]
    return {
        "sessions": _with_subscriptions(connection, listed),
        "next_before": paging.encode_cursor(rows[-1][5], str(rows[-1][0])) if more else None,
        "total": int(cast(tuple[int], counted)[0]),
    }


def workvm_page(connection: Connection, task: UUID, window: paging.Window) -> dict[str, Any]:
    """One page of the work VMs of the breakdown (module docstring); the caller checked `task:read`."""
    every = _workvms(_entity_figures(connection, _FIGURES_OF_WORKVMS, _of_task(connection, task)))
    behind = every if window.before is None else [row for row in every if (row[2]["last_at"], row[0]) < window.before]
    listed, more = paging.cut(behind, window.limit)
    return {
        "workvms": [_workvm_json(*row) for row in listed],
        "next_before": paging.encode_cursor(listed[-1][2]["last_at"], listed[-1][0]) if more else None,
        "total": min(len(every), TOTAL_MAX + 1),
    }


@dataclass(frozen=True)
class _Breakdown:
    """The listed sessions with what the summary says of all of them."""

    sessions: list[_Row]
    count: int
    ai: dict[str, int]
    charged: int
    runtime: int
    reserved: Reserved


def _every_session(
    connection: Connection, of: Mapping[str, Any], now: datetime, own: Mapping[UUID, dict[str, Any]]
) -> _Breakdown:
    """At most `ROWS_MAX` sessions, and the sums over the rows of all of them."""
    total, held = _reserved(connection, of)
    listed: list[_Row] = []
    ai = dict.fromkeys(AI, 0)
    count = charged = runtime = 0
    for row in connection.execute(f"{_SESSIONS}{_NEWEST_FIRST}", of).fetchall():
        for name, value in zip(AI, row[8 : 8 + len(AI)], strict=True):
            ai[name] += int(value)
        charged, runtime, count = charged + int(row[-1]), runtime + _runtime_ms(row, now), count + 1
        if count <= ROWS_MAX:
            listed.append(_session_json(row, now, own.get(row[0]), held.get(row[0], Reserved())))
    return _Breakdown(listed, count, ai, charged, runtime, total)


def _first_sessions(connection: Connection, of: Mapping[str, Any], now: datetime, rows: int) -> _Breakdown:
    """The newest `rows` sessions; the database adds up the same sums, so the cost does not follow the rows left out."""
    summed = cast(tuple[Any, ...], connection.execute(_SUMMARY, {**of, "now": now}).fetchone())
    count, *counters, charged, runtime = (int(value) for value in summed)
    total = Reserved()
    for resource, quantity, amount, unpriced in connection.execute(_RESERVED_SUM, of).fetchall():
        total.add(resource, int(quantity), None if unpriced else int(amount))
    found = connection.execute(f"{_SESSIONS}{_NEWEST_FIRST} LIMIT %(rows)s", {**of, "rows": rows}).fetchall()
    only = [row[0] for row in found]
    own = _own_figures(connection, only)
    _sum, held = _reserved(connection, of, only) if only else (None, {})
    listed = [_session_json(row, now, own.get(row[0]), held.get(row[0], Reserved())) for row in found]
    return _Breakdown(listed, count, dict(zip(AI, counters, strict=True)), charged, runtime, total)


def task_consumption(connection: Connection, task: UUID, now: datetime, rows: int | None = None) -> dict[str, Any]:
    """The answer of `GET /v1/tasks/{task}/consumption` (module docstring), with `rows` at most that many rows of each
    list; the caller checked `task:read`."""
    of = _of_task(connection, task)
    if rows is None:
        entities = _entity_figures(connection, _FIGURES_OF_TASK, of)
        measured = [figures for _session, figures in entities.values()]
        own = {session: figures for (kind, _id), (session, figures) in entities.items() if kind == "session"}
        found = _every_session(connection, of, now, own)
    else:
        entities = _entity_figures(connection, _FIGURES_OF_WORKVMS, of)
        measured = [figures for _session, figures in entities.values()]
        measured += [_figures(row) for row in connection.execute(_FIGURES_OF_SESSIONS, of).fetchall()]
        found = _first_sessions(connection, of, now, rows)
    workvms = _workvms(entities)
    shown = _with_subscriptions(connection, found.sessions)
    every: dict[str, Any] | None = None
    for figures in measured:
        every = combine(every, figures)
    ai_total = _ai(found.ai[name] for name in AI)
    # the usage strip's figures from the one function that also serves the task and the `session` frame
    strip = usage_totals(connection, task)
    value = strip["value_micro_usd"]
    body: dict[str, Any] = {
        "task_id": str(task),
        "at": format_time(now),
        "measured_at": _measured_at(connection, of, measured),
        "sample_seconds": SAMPLE_SECONDS,
        "total": {
            "sessions": found.count,
            "workvms": len(workvms),
            **ai_total,
            **{name: strip[name] for name in STRIP},
            "charged_micro_usd": found.charged,
            "runtime_ms": found.runtime,
            "workvm_measured_ms": sum(int(figures["measured_seconds"]) for _id, _s, figures in workvms) * 1000,
            "cpu": cpu_json(every),
            "memory": memory_json(every),
            "equivalent": found.reserved.json(value),
        },
        "models": _models(connection, task, ai_total, value),
        "sessions": shown,
        "workvms": [_workvm_json(*item) for item in workvms[: ROWS_MAX if rows is None else rows]],
        "sizes": SIZES,
    }
    if rows is not None:
        body["sessions_total"] = min(found.count, TOTAL_MAX + 1)
        body["workvms_total"] = min(len(workvms), TOTAL_MAX + 1)
    elif found.count > ROWS_MAX or len(workvms) > ROWS_MAX:
        body["truncated"] = True
    return body
