"""What a task has consumed (ADR-477; 03-api.md section 4.11, 02-data-model.md section 2.8).

`task_consumption(task)` is the answer of `GET /v1/tasks/{task}/consumption`: the summary of the whole task - the sum
over all its sessions (main sessions, subagents at every depth, recovered and failed-over sessions: every session row
of the task) and their work VMs - the split per model, and the breakdown, one row per session and per work VM.

- **AI**: the counters of `usage_counter` (requests; input, output, cache-read, cache-write and thinking tokens;
  `tokens` is input + output + cache read + cache write, as the charges count them); per model from
  `usage_model_counter`, and what no model was reported for as one row with `model_id` null. The summary also names
  `cache_tokens` (cache read + cache write) and `context_share`: the share of its context window the current main
  session's last request filled (the newest session of depth 0, as the task row's `main_session_id`), null without
  its counter or a known window - the figures of the chat's usage strip (06-web.md section 5.2). `usage_totals`
  computes them, with the input and output tokens, the comparison value and its bases, for this summary, for `usage`
  of `GET /v1/tasks/{task}` and for `task_usage` of the `session` frame after each `usage` item, so the strip never
  reads this whole answer and every client shows the same numbers.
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
  GiB-hours) are the task's one reserved-capacity figure; `sizes` names the cores, MiB and disk GiB of each work VM
  size (the table of `agent_hub.consumption.outbox`), so a client shows a test run's size without a table of its own.

The breakdown is newest first (sessions by creation, work VMs by their last bucket), at most `ROWS_MAX` rows of each
list (`truncated: true` when one was cut); the summary always covers everything.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.consumption import prices
from agent_hub.consumption.outbox import SIZE_CAPACITY
from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring.rollup import (
    BUCKET_SECONDS,
    FIGURE_NAMES,
    FIGURES_SQL,
    SAMPLE_SECONDS,
    egress_deltas,
    egress_price,
    ran,
)

Connection = psycopg.Connection[Any]
ROWS_MAX = 1000
GIB = 2**30
AI = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
SIZES = {
    size: {"cpus": cpus, "memory_mib": memory, "disk_gib": disk} for size, (cpus, memory, disk) in SIZE_CAPACITY.items()
}
"""The capacity each work VM size reserves (`sizes` of the answer; the one table of `agent_hub.consumption.outbox`)."""
_SUMMED = ("samples", "measured_seconds", "cpu_seconds", "mem_seconds")
_INTEGRALS = ("cpu_core_seconds", "mem_byte_seconds")

_SESSIONS = (
    "SELECT s.id, s.parent_session_id, s.depth, s.state, s.model_id, s.created_at, s.ended_at,"
    f" {', '.join(f'coalesce(u.{name}, 0)' for name in AI)}, coalesce(u.cost_micro_usd, 0), u.cost_basis,"
    " (SELECT coalesce(sum(c.amount_micro_usd), 0) FROM hub.charge c WHERE c.session_id = s.id)"
    " FROM hub.session s LEFT JOIN hub.usage_counter u ON u.session_id = s.id WHERE s.task_id = %s"
    " ORDER BY s.created_at DESC, s.id DESC"
)
STRIP_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
STRIP = ("input_tokens", "output_tokens", "cache_tokens", "value_micro_usd", "value_bases", "context_share")
"""The figures of `usage_totals` the summary of `task_consumption` carries (all but `updated_at`)."""
_USAGE = (
    f"SELECT s.depth, {', '.join(f'u.{name}' for name in STRIP_TOKENS)}, u.cost_micro_usd, u.cost_basis,"
    " u.context_used_tokens, u.context_window_tokens, u.updated_at"
    " FROM hub.session s LEFT JOIN hub.usage_counter u ON u.session_id = s.id WHERE s.task_id = %s"
    " ORDER BY s.created_at DESC, s.id DESC"
)
"""Every session of a task with its counter (none before its first `usage` item), the newest first."""
_MODELS = (
    f"SELECT m.model_id, {', '.join(f'sum(m.{name})' for name in AI)}, sum(m.cost_micro_usd)"
    " FROM hub.usage_model_counter m JOIN hub.session s ON s.id = m.session_id WHERE s.task_id = %s GROUP BY m.model_id"
)
_ENTITIES = (
    "WITH ents AS (SELECT 'session'::text AS entity_kind, s.id::text AS entity_id, s.id AS session_id"
    " FROM hub.session s WHERE s.task_id = %(task)s"
    " UNION ALL (SELECT DISTINCT ON (m.entity_id) 'workvm', m.entity_id, m.session_id FROM hub.metric_sample m"
    " WHERE m.entity_kind = 'workvm' AND m.session_id IN (SELECT id FROM hub.session WHERE task_id = %(task)s)"
    " ORDER BY m.entity_id, m.ts DESC))"
)
_SINCE = "coalesce((SELECT max(folded_through) FROM hub.metric_rollup_cursor), '-infinity')"
"""The fold cursor: the rollups from here on are the live part (not folded yet)."""
_FIGURES_OF_TASK = (
    f"{_ENTITIES}, cursor AS (SELECT {_SINCE} AS since)"
    f" SELECT entity_kind, entity_id, session_id, {', '.join(FIGURE_NAMES)} FROM hub.metric_total"
    " WHERE task_id = %(task)s"
    f" UNION ALL SELECT ents.entity_kind, ents.entity_id, ents.session_id, {FIGURES_SQL} FROM ents"
    " JOIN hub.metric_rollup r ON r.entity_kind = ents.entity_kind AND r.entity_id = ents.entity_id"
    " AND r.ts >= (SELECT since FROM cursor) GROUP BY ents.entity_kind, ents.entity_id, ents.session_id"
)
"""The folded totals and the live rollups after the fold cursor in one statement: one snapshot, so a rollup pass that
commits meanwhile is either wholly in the totals or wholly in the live part (never in neither)."""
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


def entity_figures(connection: Connection, task: UUID) -> dict[tuple[str, str], tuple[UUID, dict[str, Any]]]:
    """Per entity `(kind, id)` of the task its session and its figures: the folded totals plus the live rollups."""
    found: dict[tuple[str, str], tuple[UUID, dict[str, Any]]] = {}
    for row in connection.execute(_FIGURES_OF_TASK, {"task": task}).fetchall():
        key = (row[0], row[1])
        known = found.get(key)
        found[key] = (row[2], combine(None if known is None else known[1], _figures(row[3:])))
    return found


def _measured_at(connection: Connection, task: UUID, entities: Iterable[Mapping[str, Any]]) -> str | None:
    raw = cast(tuple[datetime | None], connection.execute(_NEWEST, {"task": task}).fetchone())[0]
    if raw is not None:
        return format_time(raw)
    ends = [figures["last_at"] + timedelta(seconds=BUCKET_SECONDS) for figures in entities]
    return format_time(max(ends)) if ends else None


def context_share(used: int | None, window: int | None) -> float | None:
    """The share of its context window the last request of a session filled (its input and cache tokens over the
    window), null without a usage counter or without a known window."""
    if used is None or not window:
        return None
    return int(used) / int(window)


def usage_totals(connection: Connection, task: UUID | str) -> dict[str, Any]:
    """The figures of the chat's usage strip (module docstring), the one computation of them: the summary of
    `task_consumption`, `usage` of `GET /v1/tasks/{task}` and `task_usage` of the `session` frame after a `usage` item
    and of the frame of a newly created main session (`agent_hub.sessions.lifecycle`).
    `updated_at` is the newest counter of the task (null before its first one), so a client keeps the newer figures
    when an answer and a frame cross."""
    tokens = dict.fromkeys(STRIP_TOKENS, 0)
    value = 0
    bases: set[str] = set()
    context: float | None = None
    main_seen = False
    newest: datetime | None = None
    for depth, *counts, cost, basis, used, window, updated in connection.execute(_USAGE, (task,)).fetchall():
        if depth == 0 and not main_seen:
            # the newest session of depth 0 is the current main session (`main_session_id` of the task row)
            main_seen = True
            context = context_share(used, window)
        if updated is None:
            continue
        for name, count in zip(STRIP_TOKENS, counts, strict=True):
            tokens[name] += int(count)
        value += int(cost)
        bases.add(basis)
        newest = updated if newest is None else max(newest, updated)
    return {
        "input_tokens": tokens["input_tokens"],
        "output_tokens": tokens["output_tokens"],
        "cache_tokens": tokens["cache_read_tokens"] + tokens["cache_write_tokens"],
        "value_micro_usd": value,
        "value_bases": sorted(bases),
        "context_share": context,
        "updated_at": None if newest is None else format_time(newest),
    }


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
        rows.append({"model_id": model, **ai, "value_micro_usd": int(values[-1])})
    if any(rest.values()) or rest_value:
        rows.append({"model_id": None, **_ai(rest[name] for name in AI), "value_micro_usd": rest_value})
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


def reserved(connection: Connection, task: UUID) -> tuple[Reserved, dict[UUID, Reserved]]:
    """The reservations of the task and of each of its sessions."""
    total, per_session = Reserved(), dict[UUID, Reserved]()
    for session, resource, quantity, amount in connection.execute(_RESERVED, {"task": task}).fetchall():
        for target in (total, per_session.setdefault(session, Reserved())):
            target.add(resource, int(quantity), None if amount is None else int(amount))
    return total, per_session


def task_consumption(connection: Connection, task: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/tasks/{task}/consumption` (module docstring); the caller checked `task:read`."""
    entities = entity_figures(connection, task)
    own = {session: figures for (kind, _id), (session, figures) in entities.items() if kind == "session"}
    workvms = sorted(
        (
            (entity_id, session, figures)
            for (kind, entity_id), (session, figures) in entities.items()
            if kind != "session"
        ),
        key=lambda item: (item[2]["last_at"], item[0]),
        reverse=True,
    )
    sessions: list[dict[str, Any]] = []
    reserved_total, reserved_of = reserved(connection, task)
    total_ai = dict.fromkeys(AI, 0)
    charged = runtime = 0
    for row in connection.execute(_SESSIONS, (task,)).fetchall():
        session_id, parent, depth, state, model, created, ended = row[:7]
        ai = _ai(row[7 : 7 + len(AI)])
        cost, basis, paid = int(row[-3]), row[-2], int(row[-1])
        ms = int(((ended or now) - created) / timedelta(milliseconds=1))
        figures = own.get(session_id)
        for name in AI:
            total_ai[name] += ai[name]
        charged, runtime = charged + paid, runtime + max(ms, 0)
        sessions.append(
            {
                "session_id": str(session_id),
                "parent_session_id": None if parent is None else str(parent),
                "depth": depth,
                "role": "main" if depth == 0 else "subagent",
                "state": state,
                "model_id": model,
                "created_at": format_time(created),
                "ended_at": None if ended is None else format_time(ended),
                "runtime_ms": max(ms, 0),
                **ai,
                "value_micro_usd": cost,
                "cost_basis": basis,
                "charged_micro_usd": paid,
                "cpu": cpu_json(figures),
                "memory": memory_json(figures),
                "equivalent": reserved_of.get(session_id, Reserved()).json(cost),
            }
        )
    every: dict[str, Any] | None = None
    for _session, figures in entities.values():
        every = combine(every, figures)
    ai_total = _ai(total_ai[name] for name in AI)
    # the usage strip's figures from the one function that also serves the task and the `session` frame
    strip = usage_totals(connection, task)
    value = strip["value_micro_usd"]
    body: dict[str, Any] = {
        "task_id": str(task),
        "at": format_time(now),
        "measured_at": _measured_at(connection, task, (figures for _session, figures in entities.values())),
        "sample_seconds": SAMPLE_SECONDS,
        "total": {
            "sessions": len(sessions),
            "workvms": len(workvms),
            **ai_total,
            **{name: strip[name] for name in STRIP},
            "charged_micro_usd": charged,
            "runtime_ms": runtime,
            "workvm_measured_ms": sum(int(figures["measured_seconds"]) for _id, _s, figures in workvms) * 1000,
            "cpu": cpu_json(every),
            "memory": memory_json(every),
            "equivalent": reserved_total.json(value),
        },
        "models": _models(connection, task, ai_total, value),
        "sessions": sessions[:ROWS_MAX],
        "workvms": [_workvm_json(*item) for item in workvms[:ROWS_MAX]],
        "sizes": SIZES,
    }
    if len(sessions) > ROWS_MAX or len(workvms) > ROWS_MAX:
        body["truncated"] = True
    return body
