"""The volume of the timing tests of LISTS-TOOK-PART, LISTS-TOOK-PART-MADE and LISTS-CI-RUNS, written straight into the
tables: tasks cloned from one the API created, a pull request many of them took part in many times among the rows of
other pull requests, one with more reviews under each of several key epochs than the hub numbers, and the CI runs of one
task among the events of others."""

from __future__ import annotations

from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

Connection = psycopg.Connection[Any]
TASKS = 1200
COUNTED = 990
"""The tasks of one pull request; the other one, with all of `TASKS`, has more than the hub merges of several."""
ROWS_PER_TASK = 40
OTHER_ROWS = 150_000
SESSIONS_PER_TASK = 60
RUNS = 1200
EVENTS_PER_RUN = 40
OTHER_EVENTS = 100_000
FULL_EVENTS = 12
"""The newest events of each run of the measured task that carry the largest failure tail."""
FULL_PIECES, PIECES = 282, 12
"""The sealed bytes of an event in pieces of 32: with the largest failure tail (8 KiB) about 9000, else about 400. They
are hashes, because sealed bytes cannot be compressed."""
COUNTED_TAG, LARGE_TAG, REVIEWED_TAG = "C" * 42 + "A", "L" * 42 + "A", "R" * 42 + "A"
REVIEW_EPOCHS, REVIEWS, REVIEWING = 5, 1200, 20
"""The pull request of many reviews: under each of its epochs `REVIEWS` of them, by the first sessions of `REVIEWING`
tasks, more than the hub reads of one tag (`agent_hub.contexts.took_part.REVIEWS_READ`)."""
OWN_TAG, SHARED_TAG = "D" * 42 + "A", "E" * 42 + "A"
SPREAD_EPOCHS, OWN_TASKS, SHARED_TASKS = 1000, 3, 30
"""The tags nobody named as one pull request (`spread`), as many as one request takes."""
WAITING_HEADS, WAITING_OWN, WAITING_CHECKS, WAITING_DEVICES = 500, 5, 20, 50
"""The queue of the hub's own checks (`ci_waits`): an invented volume."""

V7: LiteralString = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
_TASKS: LiteralString = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at, last_activity_at,"
    " number, status, urgency, model_consent)"
    " SELECT ('0193b000-0000-7000-8000-' || lpad(to_hex(g), 12, '0'))::uuid, s.org_id, s.wg_id, s.owner_id, s.state,"
    " s.state_reason, s.created_at + g * interval '1 minute', s.state_at, s.last_activity_at, 100000 + g, s.status,"
    " s.urgency, s.model_consent FROM hub.task s, generate_series(1, %s) g WHERE s.id = %s"
)
_SESSIONS: LiteralString = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
    " SELECT ('0193b001-0000-7000-8000-' || lpad(to_hex(t.g * 1000 + n), 12, '0'))::uuid,"
    " ('0193b000-0000-7000-8000-' || lpad(to_hex(t.g), 12, '0'))::uuid, s.org_id, s.wg_id, s.owner_id, 0, 'stopped',"
    " s.created_at + n * interval '1 minute'"
    " FROM hub.task s, generate_series(1, %s) n, generate_series(1, %s) t(g) WHERE s.id = %s"
)
_ROWS: LiteralString = (
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    f" SELECT {V7}, s.wg_id, 1, %s, ('0193b000-0000-7000-8000-' || lpad(to_hex(t.g), 12, '0'))::uuid,"
    " ('0193b001-0000-7000-8000-' || lpad(to_hex(t.g * 1000 + 1 + n %% %s), 12, '0'))::uuid,"
    " (ARRAY['read', 'read', 'pushed', 'reviewed'])[1 + n %% 4], repeat('S', 378) || 'Q',"
    " s.created_at + (n * %s + (t.g * 7919) %% %s) * interval '1 second', s.created_at"
    " FROM hub.task s, generate_series(1, %s) n, generate_series(1, %s) t(g) WHERE s.id = %s"
)
_REVIEWS: LiteralString = (
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    f" SELECT {V7}, s.wg_id, e, %s, ('0193b000-0000-7000-8000-' || lpad(to_hex(1 + n %% %s), 12, '0'))::uuid,"
    " ('0193b001-0000-7000-8000-' || lpad(to_hex((1 + n %% %s) * 1000 + 1 + n %% %s), 12, '0'))::uuid,"
    " CASE WHEN n = 0 THEN 'created' ELSE 'reviewed' END, repeat('S', 378) || 'Q',"
    " s.created_at + (n * %s + e) * interval '1 second', s.created_at"
    " FROM hub.task s, generate_series(1, %s) e, generate_series(0, %s) n WHERE s.id = %s"
)
_SPREAD: LiteralString = (
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    f" SELECT {V7}, s.wg_id, e, %s, ('0193b000-0000-7000-8000-' || lpad(to_hex((e - 1) * %s + k), 12, '0'))::uuid,"
    " ('0193b001-0000-7000-8000-' || lpad(to_hex(((e - 1) * %s + k) * 1000 + 1), 12, '0'))::uuid, 'pushed',"
    " repeat('S', 378) || 'Q', s.created_at + (e * 7919 + k * 611953) %% 1000003 * interval '1 second', s.created_at"
    " FROM hub.task s, generate_series(1, %s) e, generate_series(1, %s) k WHERE s.id = %s"
)
_OTHERS: LiteralString = (
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    f" SELECT {V7}, s.wg_id, 1, rpad(md5((g / 30)::text), 42, 'x') || 'A',"
    " ('0193b000-0000-7000-8000-' || lpad(to_hex(1 + g %% %s), 12, '0'))::uuid,"
    " ('0193b001-0000-7000-8000-' || lpad(to_hex((1 + g %% %s) * 1000 + 1), 12, '0'))::uuid, 'pushed',"
    " repeat('S', 378) || 'Q', s.created_at + g * interval '1 second', s.created_at"
    " FROM hub.task s, generate_series(1, %s) g WHERE s.id = %s"
)
_EVENTS: LiteralString = (
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind,"
    " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
    f" SELECT s.wg_id, %s + n * %s + r, {V7}, 'wg', s.org_id, s.wg_id, t.id, {V7}, %s, 'device',"
    " 'ci.check', '0193b002-' || lpad(to_hex(%s::integer), 4, '0') || '-7000-8000-' || lpad(to_hex(r), 12, '0'), 1,"
    " s.created_at, 0, json_build_object('header', repeat('x', 600))::text, b.ct, decode(repeat('00', 64), 'hex'),"
    " length(b.ct), s.created_at + (n * %s + r) * interval '1 second'"
    " FROM hub.task s, generate_series(1, %s) r, generate_series(1, %s) n,"
    " LATERAL (SELECT coalesce(%s::uuid,"
    " ('0193b000-0000-7000-8000-' || lpad(to_hex(1 + r %% %s), 12, '0'))::uuid)) t(id),"
    " LATERAL (SELECT string_agg(sha256(convert_to(concat_ws(':', n, r, k), 'UTF8')), ''::bytea) AS ct"
    " FROM generate_series(1, CASE WHEN n > %s THEN %s ELSE %s END) k) b"
    " WHERE s.id = %s"
)


def took_part(connection: Connection, source: str) -> None:
    """`TASKS` tasks with their sessions; two pull requests they took part in `ROWS_PER_TASK` times each, by turns, so
    that the rows of one task lie all over the table; the pull request of many reviews (`REVIEWED_TAG`); and
    `OTHER_ROWS` rows of other pull requests."""
    connection.execute(_TASKS, (TASKS, source))
    connection.execute(_SESSIONS, (SESSIONS_PER_TASK, TASKS, source))
    connection.execute(_OTHERS, (TASKS, TASKS, OTHER_ROWS, source))
    for tag, tasks in ((COUNTED_TAG, COUNTED), (LARGE_TAG, TASKS)):
        connection.execute(_ROWS, (tag, SESSIONS_PER_TASK, tasks, tasks, ROWS_PER_TASK, tasks, source))
    values = (REVIEWED_TAG, REVIEWING, REVIEWING, SESSIONS_PER_TASK, REVIEW_EPOCHS, REVIEW_EPOCHS, REVIEWS, source)
    connection.execute(_REVIEWS, values)


def spread(connection: Connection, source: str) -> None:
    """Two tags under each of `SPREAD_EPOCHS` epochs: `OWN_TAG` with `OWN_TASKS` other tasks under every epoch, and
    `SHARED_TAG` with the same `SHARED_TASKS` tasks under all of them."""
    tasks = SPREAD_EPOCHS * OWN_TASKS
    connection.execute(_TASKS, (tasks, source))
    connection.execute(_SESSIONS, (1, tasks, source))
    for tag, step, count in ((OWN_TAG, OWN_TASKS, OWN_TASKS), (SHARED_TAG, 0, SHARED_TASKS)):
        connection.execute(_SPREAD, (tag, step, step, SPREAD_EPOCHS, count, source))


def ci_events(connection: Connection, source: str, device: str | UUID) -> None:
    """`TASKS` tasks; `RUNS` runs of the task `source` with `EVENTS_PER_RUN` events each, written by turns, the
    `FULL_EVENTS` newest of each run with a full failure tail; and `OTHER_EVENTS` smaller events of the other tasks."""
    connection.execute(_TASKS, (TASKS, source))
    for of_task, first, mark, runs, events, full in (
        (None, 10_000_000, 2, OTHER_EVENTS // 20, 20, 20),
        (source, 50_000_000, 1, RUNS, EVENTS_PER_RUN, EVENTS_PER_RUN - FULL_EVENTS),
    ):
        values = (first, runs, device, mark, runs, runs, events, of_task, TASKS, full, FULL_PIECES, PIECES, source)
        connection.execute(_EVENTS, values)


def ci_waits(connection: Connection, source: str, now: datetime) -> None:
    """`WAITING_HEADS` heads with `WAITING_CHECKS` checks each that wait for a device, every one with a reason for each
    of `WAITING_DEVICES` devices; the task `source` bears the first `WAITING_OWN` heads."""
    connection.execute("SET LOCAL session_replication_role = replica")  # the heads need no session here
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        f" SELECT {V7}, org_id, 'invented-org/waiting', %s, 'ok', 60 FROM hub.task WHERE id = %s",
        (now, source),
    )
    connection.execute(
        "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id, session_id,"
        f" priority, state, post_after, created_at) SELECT {V7}, t.org_id, r.id, n, repeat('a', 40), 'develop',"
        f" '0123456789ab', t.wg_id, CASE WHEN n <= %s THEN t.id ELSE {V7} END, {V7}, 2, 'open', %s, %s"
        " FROM hub.task t JOIN hub.core_repo r ON r.org_id = t.org_id AND r.full_name = 'invented-org/waiting',"
        " generate_series(1, %s::integer) n WHERE t.id = %s",
        (WAITING_OWN, now, now, WAITING_HEADS, source),
    )
    connection.execute(
        "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds, n, attempt,"
        f" held, state, not_before, created_at) SELECT {V7}, h.id, h.org_id, 'check-' || k, k, 'make check', '.', 1,"
        " 600, 1, 1, false, 'queued', %s, %s FROM hub.ci_head h, generate_series(0, %s::integer - 1) k",
        (now, now, WAITING_CHECKS),
    )
    devices = {f"0193b003-0000-7000-8000-{index:012x}": "memory" for index in range(WAITING_DEVICES)}
    waits = {"why": "room", "devices": devices, "since": now.isoformat(), "judged": now.isoformat()}
    connection.execute(
        # the trigger that keeps the task does not fire for a replica
        "INSERT INTO hub.ci_placement (id, check_id, task_id, session_id, wg_id, cpus, priority, state, created_at,"
        f" waits) SELECT {V7}, c.id, h.task_id, h.session_id, h.wg_id, c.cpus, 2, 'requested', %s, %s"
        " FROM hub.ci_check c JOIN hub.ci_head h ON h.id = c.head_id",
        (now, Jsonb(waits)),
    )


def ci_waits_of_one(connection: Connection, source: str) -> None:
    """The task `source` bears every head of `ci_waits`, so the whole queue."""
    connection.execute("SET LOCAL session_replication_role = replica")  # the heads need no session here
    connection.execute("UPDATE hub.ci_head SET task_id = %s", (source,))
    connection.execute("UPDATE hub.ci_placement SET task_id = %s", (source,))
