"""The volume of the timing test of LISTS-HUB-PARTS, written straight into the tables: one task with `CHANGES` audit
rows and `CHANGES` sealed events of its history among many times more others, `SESSIONS` sessions of `PEOPLE` people,
`CHARGES` charges and `WORKVMS` work VMs (some of both still measured), and `ENTRIES` whiteboard entries, the oldest
with `ENTRIES` edits."""

from __future__ import annotations

import json
from typing import Any, LiteralString

import psycopg

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks.support import Desk

CHANGES, OTHERS = 6000, 25
"""The changes of the task in each source, and how many other audit rows of the task stand around each of them."""
SESSIONS, PEOPLE, CHARGES, WORKVMS, LIVE = 3000, 180, 60_000, 1500, 60
"""`LIVE` of the sessions and of the work VMs have rollups the pass has not folded yet, the work VMs raw samples."""
ENTRIES = 12_000
BOARD_ENTRY = "0193b300-0000-7000-8000-000000000001"
TABLES = (
    "hub.audit",
    "hub.event",
    "hub.session",
    "hub.usage_counter",
    "hub.charge",
    "hub.metric_total",
    "hub.metric_rollup",
    "hub.metric_sample",
    "hub.reservation_counter",
    "hub.whiteboard_entry",
)

NOW: LiteralString = "date_trunc('milliseconds', now())"
V7: LiteralString = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SESSION: LiteralString = "('0193b101-0000-7000-8000-' || lpad(to_hex(({n})::integer), 12, '0'))::uuid"
SEALED: LiteralString = (
    "LATERAL (SELECT string_agg(sha256(convert_to(concat_ws(':', g, k), 'UTF8')), ''::bytea) AS ct"
    " FROM generate_series(1, CASE WHEN g %% {every} = 0 THEN {large} ELSE 12 END) k) b"
)
"""The sealed bytes of an event in pieces of 32: hashes, because sealed bytes cannot be compressed."""
_AUDIT: LiteralString = (
    "INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, target_kind,"
    " target_id, detail, prev_hash, hash)"
    f" SELECT (SELECT max(seq) FROM hub.audit) + g, {NOW} - interval '30 day' + g * interval '10 second', %(user)s,"
    " 'user', CASE WHEN g %% %(others)s <> 0 THEN 'operation.accepted' WHEN g %% (28 * %(others)s) = 0"
    " THEN 'task.close' ELSE 'task.fields' END, 'ok', %(org)s, %(wg)s, %(task)s, 'task', %(task)s::text,"
    " CASE WHEN g %% %(others)s <> 0 THEN '{}'::jsonb"
    " WHEN g %% (28 * %(others)s) = 0 THEN jsonb_build_object('by', 'user')"
    " WHEN g %% (6 * %(others)s) = 0"
    " THEN jsonb_build_object('status', (ARRAY['todo', 'inProgress'])[1 + (g / (6 * %(others)s)) %% 2])"
    " WHEN g %% (3 * %(others)s) = 0 THEN jsonb_build_object('assignee_id', %(user)s::text)"
    " ELSE jsonb_build_object('urgency', (ARRAY['low', 'high'])[1 + (g / %(others)s) %% 2]) END,"
    " repeat('0', 64), md5(g::text) || md5(g::text) FROM generate_series(1, %(changes)s * %(others)s) g"
)
_EVENTS: LiteralString = (
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind, kind, ref,"
    " epoch, ts, lh, header_text, ct, sig, size, received_at)"
    f" SELECT %(wg)s, 20000000 + g, {V7}, 'wg', %(org)s, %(wg)s, %(task)s, %(user)s, 'user', k.kind, %(task)s::text, 1,"
    f" {NOW}, 0, replace(%(header)s, 'task.meta', k.kind), b.ct, decode(repeat('00', 64), 'hex'), length(b.ct),"
    f" {NOW} - interval '30 day' + g * interval '20 second'"
    " FROM generate_series(1, %(changes)s * 5) g, LATERAL (SELECT CASE g %% 10 WHEN 0 THEN 'task.meta'"
    f" WHEN 5 THEN 'task.fields' ELSE 'session.hook' END) k(kind), {SEALED.format(every=40, large=250)}"
)
_SESSIONS: LiteralString = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, ended_at, triggered_by)"
    f" SELECT {SESSION.format(n='g')}, %(task)s, %(org)s, %(wg)s, %(user)s, 0, 'stopped',"
    f" {NOW} - interval '30 day' + g * interval '10 minute', {NOW} - interval '30 day' + g * interval '14 minute',"
    " CASE WHEN g %% 7 = 0 THEN NULL WHEN g %% 7 = 1 THEN %(user)s"
    " ELSE ('0193b1ff-0000-7000-8000-' || lpad(to_hex(g %% %(people)s), 12, '0'))::uuid END"
    " FROM generate_series(1, %(sessions)s) g"
)
_COUNTERS: LiteralString = (
    "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, output_tokens, cache_read_tokens,"
    " cache_write_tokens, thinking_tokens, cost_micro_usd, cost_basis, updated_at)"
    f" SELECT id, 5, 1000, 200, 30000, 100, 10, 1234, 'list_price', {NOW} FROM hub.session WHERE task_id = %(task)s"
    " ON CONFLICT DO NOTHING"
)
_CHARGES: LiteralString = (
    "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at, amount_micro_usd,"
    f" price_version, quantity, triggered_by) SELECT {V7}, %(org)s, %(wg)s, %(task)s, s.id, %(device)s, 900000 + g,"
    " CASE WHEN g %% 3 = 0 THEN 'runtime' ELSE 'tokens' END,"
    f" {NOW} - interval '30 day' + g * interval '40 second', 10 + g %% 1000, 1, CASE WHEN g %% 3 = 0"
    " THEN jsonb_build_object('runtime_ms', 60000) ELSE jsonb_build_object('input_tokens', 100, 'output_tokens', 20,"
    " 'cache_read_tokens', 3000, 'cache_write_tokens', 4) END, s.triggered_by"
    f" FROM generate_series(1, %(charges)s) g JOIN hub.session s ON s.id = {SESSION.format(n='1 + g %% %(sessions)s')}"
)
_FIGURES: LiteralString = (
    "INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id, samples, measured_seconds, cpu_seconds,"
    " cpu_core_seconds, cpu_peak, mem_seconds, mem_byte_seconds, mem_peak_bytes, first_at, last_at)"
    " SELECT x.kind, x.entity, x.session, %(task)s, 20, 300, 300, 150.5, 1.0, 300, 3e11, 2000000000,"
    f" {NOW} - interval '20 day', {NOW} - interval '20 day' + x.n * interval '5 minute' FROM ("
    f" SELECT 'session' AS kind, {SESSION.format(n='g')}::text AS entity, {SESSION.format(n='g')} AS session, 1 AS n"
    " FROM generate_series(1, %(sessions)s) g"
    f" UNION ALL SELECT 'workvm', 'wvm-' || lpad(to_hex(g), 8, '0'), {SESSION.format(n='1 + g * 2')}, g"
    " FROM generate_series(1, %(workvms)s - 1) g) x"
)
_SAMPLES: LiteralString = (
    "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, session_id, device_id, received_at, reachable, state,"
    " cpu_ratio, mem_used_bytes) SELECT 'workvm', 'wvm-' || lpad(to_hex(g), 8, '0'),"
    f" {NOW} - n * interval '15 second', {SESSION.format(n='CASE WHEN n > 200 THEN 2900 + g ELSE 1 + g * 2 END')},"
    f" %(device)s, {NOW}, true, 'running', 0.5, 1000000 FROM generate_series(1, %(live)s) g, generate_series(1, 250) n"
)
"""A work VM two sessions of the task used, one after the other."""
_ROLLUPS: LiteralString = (
    "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max,"
    " mem_used_bytes_avg, mem_used_bytes_max, net_tx_bytes, reachable, state) SELECT k.kind, CASE k.kind"
    f" WHEN 'workvm' THEN 'wvm-' || lpad(to_hex(g), 8, '0') ELSE {SESSION.format(n='2900 + g')}::text END,"
    " to_timestamp(floor(extract(epoch FROM now()) / 300) * 300 - n * 300), %(device)s, 20, 0.37, 0.9, 1000000,"
    " 2000000, (40 - n) * 3000000 + g, true, 'running'"
    " FROM generate_series(1, %(live)s) g, generate_series(1, 36) n, (VALUES ('workvm'), ('session')) k(kind)"
)
_RESERVED: LiteralString = (
    "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity) SELECT s.id,"
    " 'vm-00000001', 'session', r, coalesce((SELECT min(id) FROM hub.market_price p WHERE p.resource = r), 0), 1000000"
    " FROM hub.session s, unnest(ARRAY['vcpu', 'memory', 'disk', 'held']) r WHERE s.task_id = %(task)s"
    " ON CONFLICT DO NOTHING"
)
BOARD_EVENT: LiteralString = (
    "('0193b2' || lpad(to_hex({part}), 2, '0') || '-0000-7000-8000-' || lpad(to_hex(g), 12, '0'))::uuid"
)
_BOARD_EVENTS: LiteralString = (
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref, epoch,"
    " ts, lh, header_text, ct, sig, size, received_at)"
    f" SELECT %(wg)s, 40000000 + g * 4 + p.part, {BOARD_EVENT.format(part='p.part')}, 'wg', %(org)s, %(wg)s, %(user)s,"
    " 'user', p.kind, '0193b300-0000-7000-8000-' || lpad(to_hex(g), 12, '0'), 1,"
    f" {NOW}, 0, replace(%(header)s, 'task.meta', p.kind), b.ct, decode(repeat('00', 64), 'hex'), length(b.ct),"
    f" {NOW} - interval '20 day' + g * interval '1 minute' FROM generate_series(1, %(entries)s) g,"
    " (VALUES (0, 'whiteboard.entry'), (1, 'whiteboard.edit'), (2, 'whiteboard.edit'), (3, 'whiteboard.delete'))"
    f" p(part, kind), {SEALED.format(every=50, large=1000)} WHERE p.part < 1 + g %% 4"
)
_BOARD: LiteralString = (
    "INSERT INTO hub.whiteboard_entry (id, org_id, level, wg_id, author_id, created_event_id, latest_event_id,"
    " created_at, updated_at, deleted, notify)"
    " SELECT ('0193b300-0000-7000-8000-' || lpad(to_hex(g), 12, '0'))::uuid, %(org)s, 'workgroup', %(wg)s, %(user)s,"
    f" {BOARD_EVENT.format(part='0')}, {BOARD_EVENT.format(part='g %% 4')},"
    f" {NOW} - interval '20 day' + g * interval '1 minute', {NOW}, g %% 4 = 3, false"
    " FROM generate_series(1, %(entries)s) g"
)
_EDITS: LiteralString = (
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref, epoch,"
    " ts, lh, header_text, ct, sig, size, received_at)"
    f" SELECT %(wg)s, 50000000 + g, {V7}, 'wg', %(org)s, %(wg)s, %(user)s, 'user', 'whiteboard.edit', %(entry)s, 1,"
    f" {NOW}, 0, replace(%(header)s, 'task.meta', 'whiteboard.edit'), b.ct, decode(repeat('00', 64), 'hex'),"
    f" length(b.ct), {NOW} FROM generate_series(1, %(entries)s) g, {SEALED.format(every=50, large=100)}"
)
_NEWEST_EDIT: LiteralString = (
    "UPDATE hub.whiteboard_entry w SET latest_event_id = e.id FROM hub.event e WHERE w.id = %(entry)s::uuid"
    " AND e.scope_id = %(wg)s AND e.scope_seq = 50000000 + %(entries)s"
)


def seed(desk: Desk, database: HubDatabase, task: str) -> None:
    """The volume of the module docstring around `task`, a task the API created."""
    ((header,),) = desk.rows(
        "SELECT header_text FROM hub.event WHERE task_id = %s AND kind = 'task.meta' ORDER BY scope_seq LIMIT 1", task
    )
    assert json.loads(header)["kind"] == "task.meta"
    values: dict[str, Any] = {
        "task": task,
        "wg": desk.wg,
        "org": desk.org,
        "user": desk.scene.writer.id,
        "device": desk.scene.device.id,
        "header": header,
        "changes": CHANGES,
        "others": OTHERS,
        "sessions": SESSIONS,
        "people": PEOPLE,
        "charges": CHARGES,
        "workvms": WORKVMS,
        "live": LIVE,
        "entries": ENTRIES,
        "entry": BOARD_ENTRY,
    }
    # bound by the client: one value stands as an ID and as a text in the same statement
    with database.admin() as admin, psycopg.ClientCursor(admin) as cursor:
        cursor.execute("SET session_replication_role = replica")  # history, not new writes: no trigger runs for it
        for statement in (_AUDIT, _EVENTS, _SESSIONS, _COUNTERS, _CHARGES, _FIGURES, _SAMPLES, _ROLLUPS, _RESERVED):
            cursor.execute(statement, values)
        for statement in (_BOARD_EVENTS, _BOARD, _EDITS, _NEWEST_EDIT):
            cursor.execute(statement, values)
