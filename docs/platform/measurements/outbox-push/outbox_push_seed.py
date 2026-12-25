"""The rows of the tables a push of `POST /v1/device/outbox` reads and writes, for `measure_outbox_push.py`.

Every count is set by an environment variable; the defaults are planner estimates of production, their source is in
`docs/platform/measurements/outbox-push.md`. The rows are written by the superuser with `session_replication_role =
replica`: they are history, no trigger of the hub runs for them (those that fire always do).
"""

from __future__ import annotations

import os
import time
from datetime import datetime
from typing import Any

COUNTS = {
    name: int(os.environ.get(f"BENCH_{name.upper()}", default))
    for name, default in {
        "event": 11_765_396,
        "session": 42_192,
        "usage_counter": 39_710,
        "session_access": 22_550,
        "task": 3_004,
        "reservation_counter": 475_742,
        "cost_hour": 617_333,
        "token_usage": 242_185,
        "usage_daily": 31,
        "outbox_receipt": 72_325,
        "request_nonce": 22_522,
        "metric_sample": 404_161,
        "metric_latest": 29_593,
    }.items()
}
"""Rows per table: production's planner estimates of 2026-12-25 (`outbox-push.md`)."""
FULL_EVENTS = 11_765_396
"""Production's events, whatever `BENCH_EVENT` the disk leaves room for."""
PER_SESSION = FULL_EVENTS // 42_192
"""Events of a session, kept at every number of events: fewer events are fewer sessions with events."""
DEVICES = 100
SCOPES = 60

_AT = "(%(now)s::timestamptz - interval '1 day' - i * interval '60 seconds')"
"""When the session `i` was made: production's number of them over about 29 days."""
_SESSION = "md5('vs' || i %% %(session)s)::uuid"
_FOUR = "(ARRAY['held', 'vcpu', 'memory', 'disk'])[1 + i %% 4]"

STEPS: tuple[tuple[str, str], ...] = (
    (
        "task",
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, created_at, state_at, status_at,"
        " last_activity_at, closed_at, number, rank)"
        " SELECT md5('vt' || i)::uuid, md5('vo' || i %% 20)::uuid, md5('vw' || i %% 60)::uuid,"
        " md5('vu' || i %% 300)::uuid, 'closed', 'completed', at, at, at, at, at, i, lpad(to_hex(i), 8, '0') || '1'"
        f" FROM generate_series(1, %(task)s) i, LATERAL (SELECT {_AT} AS at) x",
    ),
    (
        "session",
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, model_access,"
        " model_id, created_at, ready_at, first_working_at, ended_at, active_at)"
        " SELECT md5('vs' || i)::uuid, md5('vt' || 1 + i %% %(task)s)::uuid, md5('vo' || i %% 20)::uuid,"
        f" md5('vw' || i %% 60)::uuid, md5('vu' || i %% 300)::uuid, md5('vd' || i %% {DEVICES})::uuid, 0, 'stopped',"
        " 'subscription', 'm', at, at, at, at + interval '90 minutes', at + interval '90 minutes'"
        f" FROM generate_series(0, %(session)s - 1) i, LATERAL (SELECT {_AT} AS at) x",
    ),
    (
        "usage_counter",
        "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, output_tokens, cost_micro_usd, cost_basis,"
        " updated_at)"
        f" SELECT {_SESSION}, 10, 1000 + i, 200, 1500, 'provider', {_AT}"
        " FROM generate_series(0, %(usage_counter)s - 1) i",
    ),
    (
        "session_access",
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at, placed_at)"
        f" SELECT {_SESSION}, 1, 'subscription', 'shared', 'k' || i %% 40, '{{}}'::jsonb, true, {_AT}, {_AT}"
        " FROM generate_series(0, %(session_access)s - 1) i",
    ),
    (
        "reservation_counter",
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        f" SELECT md5('vs' || (i / 4) %% %(session)s)::uuid, 'vm-' || lpad(to_hex(i / 4), 8, '0'), 'session', {_FOUR},"
        " i %% 4, 1000000 + i FROM generate_series(0, %(reservation_counter)s - 1) i",
    ),
    (
        "cost_hour",
        "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, price_id, quantity,"
        " value_micro_usd)"
        " SELECT date_trunc('hour', %(now)s::timestamptz - interval '1 day' - n * interval '60 seconds')"
        " + (j / 5 / %(session)s) * interval '1 hour', md5('vs' || n)::uuid, md5('vt' || 1 + n %% %(task)s)::uuid,"
        " md5('vo' || n %% 20)::uuid, md5('vw' || n %% 60)::uuid,"
        " (ARRAY['held', 'vcpu', 'memory', 'disk', 'tokens'])[1 + j %% 5], CASE WHEN j %% 5 = 4 THEN 'm' ELSE '' END,"
        " CASE WHEN j %% 5 = 4 THEN 0 ELSE j %% 5 END, 1000 + n, CASE WHEN j %% 5 = 4 THEN 7 ELSE 0 END"
        " FROM generate_series(0, %(cost_hour)s - 1) j, LATERAL (SELECT (j / 5) %% %(session)s AS n) x",
    ),
    (
        "token_usage",
        "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, model_id, requests, input_tokens)"
        " SELECT date_bin('300 seconds', %(now)s::timestamptz - interval '1 day'"
        " - (i %% %(session)s) * interval '60 seconds',"
        " timestamptz '2000-01-01 00:00:00+00') + (i / %(session)s) * interval '5 minutes',"
        f" {_SESSION}, md5('vo' || i %% 20)::uuid, md5('vu' || i %% 300)::uuid, 'own_subscription', 'm', 1, 1000 + i"
        " FROM generate_series(0, %(token_usage)s - 1) i",
    ),
    (
        "usage_daily",
        "INSERT INTO hub.usage_daily (org_id, day, device_id, cost_micro_usd)"
        " SELECT md5('vo0')::uuid, (%(now)s::timestamptz - i * interval '1 day')::date, md5('vd0')::uuid, 1000 + i"
        " FROM generate_series(0, %(usage_daily)s - 1) i",
    ),
    (
        "metric_sample",
        "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes,"
        " mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable,"
        " state, received_at)"
        " SELECT 'session', md5('vs' || i %% 240)::uuid::text, at,"
        f" md5('vd' || i %% {DEVICES})::uuid, 0.5, 1024, 4096, 10, 100, 7, 8, 60, true, 'running', at"
        " FROM generate_series(0, %(metric_sample)s - 1) i, LATERAL (SELECT %(now)s::timestamptz"
        " - interval '1 second' - (i / 240) * interval '15 seconds' AS at) x",
    ),
    (
        "metric_latest",
        "INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, state, mem_used_bytes)"
        f" SELECT 'session', md5('vl' || i)::uuid::text, {_AT}, md5('vd' || i %% {DEVICES})::uuid, 'running', 1024"
        " FROM generate_series(0, %(metric_latest)s - 1) i",
    ),
    (
        "outbox_receipt",
        "INSERT INTO hub.outbox_receipt (device_id, origin_seq, item_kind, item_sha256, status, received_at)"
        f" SELECT md5('vd' || i %% 13)::uuid, 1 + i / 13, 'metrics', sha256(i::text::bytea), 'ok',"
        " %(now)s::timestamptz - (i %% 3600) * interval '1 second' FROM generate_series(0, %(outbox_receipt)s - 1) i",
    ),
    (
        "device_stream",
        "INSERT INTO hub.device_stream (device_id, last_origin_seq)"
        f" SELECT md5('vd' || i)::uuid, 1000000 FROM generate_series(0, {DEVICES} - 1) i",
    ),
    (
        "request_nonce",
        "INSERT INTO hub.request_nonce (key_id, nonce, seen_at, owner_kind, owner_id)"
        f" SELECT 'dev:' || md5('vd' || i %% {DEVICES}), md5('vn' || i),"
        f" %(now)s::timestamptz - (i %% 600) * interval '1 second', 'device', md5('vd' || i %% {DEVICES})::uuid"
        " FROM generate_series(1, %(request_nonce)s) i",
    ),
)
TABLES = (*(table for table, _statement in STEPS), "event", "scope_head")

EVENTS = (
    # one event in 200 lies in `SCOPES` other scopes, the others (99.5 %, as in production) in the measured workgroup's;
    # version 7 IDs in the order of their time, as the devices make them; the sealed text and the header are minimal
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind,"
    " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
    " SELECT scope_id, seq, (left(ms, 8) || '-' || right(ms, 4) || '-7' || substr(h, 1, 3) || '-8' || substr(h, 4, 3)"
    " || '-' || substr(h, 7, 12))::uuid, 'wg', org_id, scope_id, md5('vt' || 1 + n %% %(task)s)::uuid,"
    f" md5('vs' || n)::uuid, md5('vd' || n %% {DEVICES})::uuid, CASE WHEN k < 6 THEN 'user' ELSE 'device' END,"
    " CASE WHEN k = 0 THEN 'task.meta' WHEN k = 1 THEN 'task.agent_name' WHEN k < 6 THEN 'prompt'"
    " ELSE (ARRAY['session.output', 'session.tool', 'session.output', 'session.file'])[1 + k %% 4] END, '', 1, at, 1,"
    " '{}', '\\x00'::bytea, decode(repeat('00', 64), 'hex'), 1, at"
    " FROM generate_series(%(first)s::bigint, %(last)s::bigint) i, LATERAL (SELECT"
    f" (i / {PER_SESSION}) %% %(session)s AS n, i %% {PER_SESSION} AS k, md5('ve' || i) AS h,"
    " %(now)s::timestamptz - interval '1 hour' - (%(event)s - i) * interval '300 milliseconds' AS at,"
    f" CASE WHEN i %% 200 = 0 THEN md5('vw' || (i / 200) %% {SCOPES})::uuid ELSE %(wg)s::uuid END AS scope_id,"
    f" CASE WHEN i %% 200 = 0 THEN 1 + i / 200 / {SCOPES}"
    " ELSE %(base)s + i - %(first)s + 1 - (i / 200 - (%(first)s - 1) / 200) END AS seq,"
    " CASE WHEN i %% 200 = 0 THEN md5('vo' || (i / 200) %% 20)::uuid ELSE %(org)s::uuid END AS org_id) x,"
    " LATERAL (SELECT lpad(to_hex((extract(epoch FROM at) * 1000)::bigint), 12, '0') AS ms) y"
)
HEADS = (
    "INSERT INTO hub.scope_head (scope_id, scope, seq) SELECT scope_id, 'wg', max(scope_seq) FROM hub.event"
    " WHERE scope = 'wg' GROUP BY scope_id ON CONFLICT (scope_id) DO UPDATE SET seq = EXCLUDED.seq"
)


def _timed(admin: Any, what: str, statement: str, values: dict[str, Any]) -> None:
    begun = time.monotonic()
    admin.execute(statement, values)
    print(f"  seed {what}: {time.monotonic() - begun:.1f} s", flush=True)


def seed(admin: Any, *, now: datetime) -> None:
    """Fill every table but the events through the superuser's autocommit connection."""
    admin.execute("SET session_replication_role = replica")
    for table, statement in STEPS:
        _timed(admin, table, statement, {**COUNTS, "now": now})
    admin.execute("SET session_replication_role = origin")


def seed_events(admin: Any, first: int, last: int, *, now: datetime, org: str, wg: str) -> None:
    """Add the events `first` to `last` of `COUNTS["event"]` after those the measured scope holds, and raise the
    heads; so the same database is measured at several sizes. No push runs meanwhile."""
    [(base,)] = admin.execute("SELECT coalesce(max(scope_seq), 0) FROM hub.event WHERE scope_id = %s", (wg,)).fetchall()
    values = {**COUNTS, "now": now, "org": org, "wg": wg, "base": base, "first": first, "last": last}
    admin.execute("SET session_replication_role = replica")
    _timed(admin, f"event {first} to {last}", EVENTS, values)
    _timed(admin, "scope_head", HEADS, values)
    admin.execute("SET session_replication_role = origin")


def counts(admin: Any) -> dict[str, int]:
    """The rows each table holds now."""
    return {table: int(admin.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0]) for table in TABLES}
