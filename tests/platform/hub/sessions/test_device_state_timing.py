"""U-HUB-sessions (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/device/state` of a device that lists hundreds
of sessions, every single request and every statement behind it (the violation V1 of
`docs/platform/hub-call-inventory.md`).

The fixture is the one of `tests/platform/hub/placement/test_density_timing.py` of pull request #1872, which verifies
its own change on it; the SQL below is copied from there unchanged. Two scenes, each measured on its own:

- `original`: the estate of `test_runner_version_timing.py` (`DEVICES` online devices, 100,000 tasks, 500,000 ended
  and 20,000 resting main sessions, all resting on the measured device), and on that device `OWN_VMS` running 4-core
  VMs with `PER_VM` occupying sessions each;
- `device_600`: the same estate with the resting sessions on the scene's other device, so the measured device holds
  only the 600 sessions on its VMs.

Both have `OTHER_VMS` running VMs spread over the other devices, and a sample of every VM and of every occupying
session every `STEP` seconds over `HISTORY` samples, with `hub.metric_latest` kept as the outbox handler keeps it.

On top of that fixture (`_CHECKPOINTS` to `_FAILURES`, not part of #1872's): a complete checkpoint of every one of the
100,000 tasks, and the listed main sessions spread over every branch of the checkpoint offer
(`agent_hub.contexts.start_failures.offered`) by their rank - a pinned checkpoint (complete, gone, or of a session that
overflowed), a checkpoint whose session crossed families, two failed starts, one failed previous start, one failed
earlier start, the newest as it is - so each statement of `start_failures.offered_many` runs for hundreds of sessions;
the test asserts that each of them ran.

Measured: the device state of the device at the hub (`HubTime`, ADR-1191 section 2: the first request cold, then
`TRIES` more) and every statement of those requests by the hub's own timing (`agent_hub.http.timing.TIMINGS`, per
statement shape of the route: this scene's runs and runs over the maximum; the slowest is the process's, so a figure per
scene comes from a run of that scene alone).

On top of that as well (`_pulls`, contracts/changes/PULL-REPOS.md): every listed task holds `PULLS_PER_TASK` open core
pull requests it created. The device state names the repositories (`pull_repos`) for every listed main session, at
rest included, in one statement driven from the open pull requests; the test asserts that it ran and named them.

And in every scene (`_mixed_page`, ADR-4685): the listed main sessions have a large backlog of undelivered pings,
`WAITING` of every kind - open wakes, closes of an open step, wakes of sessions that hold their prompts, whiteboard
pings, wakes the hub gave up - beside `PINGS_TOLD` delivered ones, and every seventh of them continues a session ended
`runner_not_updated`. The test asserts that the answer holds a full page shared by both kinds and exactly the successors
that repeat an instruction, and that no statement counts the rows of the page beside reading it. Nobody acknowledges a
ping, so the page is stalled, and an older close of a step waits behind it (`_BEHIND`): after the measured requests the
test reads the page turn by turn, as far as one round and the turn that runs, and asserts that the close is listed.

A third scene, `restarts` (V1, the cold first request after #2162): `original` with tasks that were started again
and again. The other sessions of each listed task started three hours before the listed main session (`_EARLIER`),
and after the newest of them the task had `RESTARTS` more main sessions, each worked and stopped (`_RESTARTS`); the
checkpoints are seeded on top, so they name the restarts. The device state read every session of each task for its
overflowed sessions and every main session of each task without a start of the routing for the prompt routing: about
66,000 rows of `hub.session` per request in each of the two reads. The partial index
`session_overflowed` and `prompts.routing_of`, which reads no main session of a task without a prompt since its start,
read none of them. The statement budget of the test run
(`tests/platform/hub/statement_budget.py`) fails the test on any statement over the maximum as well. Printed: every
figure. The bound holds for every single request and statement, the cold one included; nothing is retried, averaged or
skipped.

The hub of this test has the pools of the served hub (`hub_pool`, `open_served_pool`), and before the first request it
prepares the connections of the device calls with the function the served hub calls at its start, before it listens
(`agent_hub.device.rehearsal.prepare`, `agent_hub.app`): here after the seed, since the served hub starts on a database
that has its rows. So the first request is the first one after a start of the served hub. What the preparation did is
printed with the figures (`agent_hub.device.rehearsal.Prepared`).

In every scene the preferred Review 2 model is in effect and no task of the estate holds a record of its family, beside
`CREDENTIALS` records of other owners: the device state names the base's model for every listed task
(`review2_task_models`, ADR-1882 second amendment of 2026-12-23), and the test asserts that its live read ran inside the
statement of the fallbacks (`review2_fallback.OF_TASKS_LIVE`), so the route runs no statement more for it."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.db import kept
from agent_hub.db.pool import HubPool, open_served_pool
from agent_hub.device import rehearsal
from agent_hub.http import maximum, timing
from agent_hub.notifications import pings
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, V7, HubTime, _copied, _estate
from tests.platform.hub.tasks.support import Desk

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request and every statement within the maximum, each single one."""
ROUTE = "/v1/device/state"
TRIES = 20
OWN_VMS = 40
PER_VM = 15
OTHER_VMS = 600
STEP = 15
HISTORY = 3600 // STEP
"""An hour of samples per VM and session."""
OWN_FIRST = 0xF0000000

_VMS = """
INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(%(first)s + i), 8, '0'), %(device)s, %(wg)s::uuid, 'running', 'golden-1', 4, 8192, 60,
  %(now)s, %(now)s
FROM generate_series(0, %(own)s - 1) i
UNION ALL
SELECT 'vm-' || lpad(to_hex(i), 8, '0'), d.a[1 + i %% cardinality(d.a)], %(wg)s::uuid, 'running', 'golden-1', 4, 8192,
  60, %(now)s, %(now)s
FROM (SELECT array_agg(id ORDER BY id) AS a FROM hub.device WHERE id <> %(device)s) d, generate_series(1, %(other)s) i
"""
_OCCUPY = """
UPDATE hub.session s SET vm_id = 'vm-' || lpad(to_hex(%(first)s + (n.r - 1) / %(per)s), 8, '0'), device_id = %(device)s,
  state = CASE WHEN n.r %% 3 = 0 THEN 'working' ELSE 'idle' END
FROM (SELECT id, row_number() OVER (ORDER BY id) AS r FROM hub.session WHERE state = 'idle' AND vm_id IS NULL) n
WHERE s.id = n.id AND n.r <= %(own)s * %(per)s
"""
_ELSEWHERE = """
UPDATE hub.session SET device_id = %(other_device)s WHERE device_id = %(device)s AND vm_id IS NULL AND state = 'idle'
"""
_VM_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, mem_used_bytes, mem_limit_bytes, reachable,
  state, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, load1, mem_psi_some_avg60,
  mem_psi_full_avg60)
SELECT 'vm', v.id, %(now)s - make_interval(secs => k * %(step)s + 1), v.device_id, 4 * 2^30, 8 * 2^30, true, 'running',
  4, 8 * 2^30, (2 + (v.id > 'vm-f') :: int) * 2^30, 793 * 2^20, 1.5, 0, 0
FROM hub.vm v, generate_series(0, %(history)s - 1) k
"""
_SESSION_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, mem_used_bytes, reachable, state)
SELECT 'session', s.id::text, %(now)s - make_interval(secs => k * %(step)s + 2), s.device_id, 280 * 2^20, true,
  'running'
FROM hub.session s, generate_series(0, %(history)s - 1) k
WHERE s.vm_id IS NOT NULL
"""
_LATEST = """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state, mem_used_bytes,
  guest_mem_available_bytes, mem_reserve_bytes, load1, mem_psi_some_avg60, mem_psi_full_avg60)
SELECT DISTINCT ON (entity_kind, entity_id) entity_kind, entity_id, ts, device_id, session_id, state, mem_used_bytes,
  guest_mem_available_bytes, mem_reserve_bytes, load1, mem_psi_some_avg60, mem_psi_full_avg60
FROM hub.metric_sample ORDER BY entity_kind, entity_id, ts DESC
ON CONFLICT (entity_kind, entity_id) DO UPDATE SET ts = EXCLUDED.ts, mem_used_bytes = EXCLUDED.mem_used_bytes,
  guest_mem_available_bytes = EXCLUDED.guest_mem_available_bytes, mem_reserve_bytes = EXCLUDED.mem_reserve_bytes,
  load1 = EXCLUDED.load1, mem_psi_some_avg60 = EXCLUDED.mem_psi_some_avg60,
  mem_psi_full_avg60 = EXCLUDED.mem_psi_full_avg60
WHERE hub.metric_latest.ts < EXCLUDED.ts
"""
TABLES = ("hub.vm", "hub.session", "hub.metric_sample", "hub.metric_latest", "hub.device")

BRANCHES = 8
"""The listed main sessions are spread over the branches of the checkpoint offer by their rank modulo this
(`_CHECKPOINTS`)."""
_CHECKPOINTS = f"""
INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch, digest,
  manifest_text, sig, created_at, updated_at, completed_at)
SELECT DISTINCT ON (s.task_id) {V7}, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, 'complete', 1, 64, 1, 'digest',
  '{{}}', '\\x00', %(now)s, %(now)s, %(now)s
FROM hub.session s WHERE s.state = 'stopped' AND s.depth = 0 ORDER BY s.task_id, s.created_at DESC, s.id DESC
"""
"""A complete checkpoint of every task, of its newest ended main session (the hub keeps one per task)."""
_LISTED = (
    f"SELECT s.id, s.task_id, s.created_at, row_number() OVER (ORDER BY s.id) %% {BRANCHES} AS b FROM hub.session s"
    " WHERE s.device_id = %(device)s AND s.depth = 0 AND s.state NOT IN ('stopped', 'failed')"
)
"""The measured device's listed main sessions with their branch `b` (`_CHECKPOINTS`)."""
_PINS = f"""
UPDATE hub.session s SET restore_object = CASE WHEN l.b = 1 THEN {V7} ELSE o.id END
FROM ({_LISTED}) l JOIN hub.context_object o ON o.task_id = l.task_id WHERE s.id = l.id AND l.b IN (0, 1, 2)
"""
"""Branches 0 to 2 pin their task's checkpoint (0: complete, 1: gone, 2: its session overflowed)."""
_OWNERS = f"""
UPDATE hub.session s SET state = 'failed', state_reason = CASE WHEN l.b = 2 THEN 'context_overflow'
  ELSE 'model_not_allowed' END
FROM ({_LISTED}) l JOIN hub.context_object o ON o.task_id = l.task_id WHERE s.id = o.session_id AND l.b IN (2, 3)
"""
"""Branch 2: the checkpoint's session overflowed; branch 3: it crossed families."""
_FAILED_STARTS = """
INSERT INTO hub.context_start_failure (session_id, task_id, object_id, failed_at)
SELECT f.id, l.task_id, o.id, %(now)s FROM ({listed}) l JOIN hub.context_object o ON o.task_id = l.task_id
CROSS JOIN LATERAL (SELECT p.id FROM hub.session p WHERE p.task_id = l.task_id AND p.depth = 0
  AND (p.created_at, p.id) < (l.created_at, l.id) ORDER BY p.created_at {order}, p.id {order} LIMIT {limit}) f
WHERE l.b = {branch}
ON CONFLICT (session_id) DO NOTHING
"""
"""Starts of the task before the listed session that failed from its checkpoint."""
_FAILURES = tuple(
    _FAILED_STARTS.format(listed=_LISTED, order=order, limit=limit, branch=branch)
    for branch, order, limit in ((4, "DESC", 2), (5, "DESC", 1), (6, "ASC", 1))
)
"""Branch 4: the two previous starts failed from the checkpoint (never offered again); branch 5: the previous start did
(refused); branch 6: the oldest start did once (offered unless that was the previous one). Branch 7 keeps the newest
checkpoint as it is."""
CHECKPOINT_TABLES = ("hub.context_object", "hub.context_start_failure", "hub.session")
OFFER_STATEMENTS = (
    "SELECT o.task_id::text, o.id::text, o.session_id",
    "SELECT w.task_id::text, n.id, n.session_id",
    "SELECT id::text, bound_family, bound_model_id",
    "SELECT f.task_id::text, f.object_id::text, count(*)",
    "SELECT w.session_id::text, w.object_id::text, EXISTS",
)
"""The starts of the statements of `start_failures.offered_many` (pinned, newest, sessions, failures, previous starts):
the measurement asserts that each of them ran."""

CREDENTIALS = 60_000
"""Records of other owners in `hub.credential` (`_CREDENTIALS`): the live read of a task that cannot start the preferred
Review 2 model (`review2_fallback.NO_ACCESS_OF_TASKS`) probes that table per listed task."""
_CREDENTIALS = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
  is_primary)
SELECT {V7}, {V7}, (ARRAY['github', 'openai_subscription', 'openai_api_key', 'claude'])[1 + i %% 4], 1, 1, '{{}}',
  '\\x00', decode(repeat('00', 64), 'hex'), now(), now(), true
FROM generate_series(1, %(count)s) i
"""
PREFERRED_READ = "SELECT t.id::text, f.reason, f.model, f.preferred, f.created_at, t.org_id::text,"
"""The start of `review2_fallback.OF_TASKS_LIVE` with the column of the preferred model in effect, as far as the hub's
timing keeps a statement's text (`timing.SQL_SHOWN`); its last comma stands only before that column: the measurement
asserts that it ran, in place of the statement of the fallbacks alone."""
SEPARATE_READ = "SELECT t.id::text, t.org_id::text, EXISTS ("
"""The start of `review2_fallback.NO_ACCESS_OF_TASKS`, which the route never runs (no statement more, ADR-1191)."""

REPOS = 50
PULLS_PER_TASK = 2
"""`pull_repos` (contracts/changes/PULL-REPOS.md, `_pulls`): every listed task has `PULLS_PER_TASK` open core pull
requests it created, spread over `REPOS` repositories of the organization; the device state names them for every listed
main session, at rest included."""
_CORE_REPOS = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s FROM generate_series(1, {REPOS}) r
"""
_PULL_LINKS = f"""
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, r.a[1 + (l.n * {PULLS_PER_TASK} + k) %% cardinality(r.a)], l.n * {PULLS_PER_TASK} + k, l.task_id,
  {V7}, 'created', 'operation', %(now)s
FROM (SELECT d.task_id, row_number() OVER (ORDER BY d.task_id) AS n FROM (SELECT DISTINCT task_id FROM hub.session
    WHERE device_id = %(device)s AND depth = 0 AND state NOT IN ('stopped', 'failed')) d) l,
  (SELECT array_agg(id ORDER BY id) AS a FROM hub.core_repo WHERE org_id = %(org)s) r,
  generate_series(1, {PULLS_PER_TASK}) k
"""
"""The `created` link of each pull request to its listed task, written before the pull requests: each pull request's
insert then takes its responsible task from its link (the trigger of `20261222190503_core_pull_responsible_task`)."""
_CORE_PULLS = f"""
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, x.org_id, x.repo_id, x.number, 'Pull ' || x.number, 'author', true, 'open', 'develop',
  'feature-' || x.number, repeat('b', 40), %(now)s, %(now)s, 'draft', false, false, false, %(now)s, 'reconcile'
FROM hub.core_pull_task x WHERE x.org_id = %(org)s
"""
PULL_TABLES = ("hub.core_repo", "hub.core_pull_task", "hub.core_pull")
PULL_READ = "SELECT p.responsible_task::text, r.full_name FROM hub.core_repo r"
"""The start of `agent_hub.sessions.pull_repos.OPEN_PULL_REPOS`: the measurement asserts that it ran."""

RESTARTS = 100
"""The ended main sessions each listed task had before the listed one (scene `restarts`)."""
_EARLIER = """
UPDATE hub.session s SET created_at = s.created_at - interval '3 hours'
FROM (SELECT DISTINCT task_id FROM hub.session
  WHERE device_id = %(device)s AND depth = 0 AND state NOT IN ('stopped', 'failed')) l
WHERE s.task_id = l.task_id AND NOT (s.device_id = %(device)s AND s.state NOT IN ('stopped', 'failed'))
"""
"""Scene `restarts`: the other sessions of the listed tasks started three hours before the listed main sessions, in
their order (the estate gives every session the same time)."""
_RESTARTS = """
INSERT INTO hub.session (<columns>)
SELECT <values>
FROM (SELECT DISTINCT ON (l.task_id) p.* FROM hub.session l JOIN hub.session p ON p.task_id = l.task_id
    AND p.depth = 0 AND (p.created_at, p.id) < (l.created_at, l.id)
  WHERE l.device_id = %(device)s AND l.depth = 0 AND l.state NOT IN ('stopped', 'failed')
  ORDER BY l.task_id, p.created_at DESC, p.id DESC) x, generate_series(1, %(restarts)s) i
"""
"""Scene `restarts`: `RESTARTS` main sessions of each listed task after its newest earlier one, each started a second
after the one before, worked and stopped, on the other device."""
_RESTART_VALUES = {
    "id": V7,
    "device_id": "%(other_device)s::uuid",
    "vm_id": "NULL",
    "state": "'stopped'",
    "state_reason": "NULL",
    "created_at": "x.created_at + make_interval(secs => i)",
    "ended_at": "x.created_at + make_interval(secs => i + 1)",
    "first_working_at": "x.created_at + make_interval(secs => i)",
    "restore_object": "NULL",
    "failover_of": "NULL",
    "moved_from": "NULL",
    "retry_of": "NULL",
}

PAGE = pings.STATE_LIMIT
WAITING = 20 * PAGE
"""The undelivered pings of each of the `KINDS` of `_PINGS`."""
PINGS_TOLD = 100_000
_MAIN = (
    "SELECT s.id, s.task_id, s.state, row_number() OVER (ORDER BY s.id) AS n FROM hub.session s"
    " WHERE s.device_id = %(device)s AND s.depth = 0 AND s.state NOT IN ('stopped', 'failed')"
)
"""The measured device's listed main sessions, numbered as in `_LISTED`."""
_HELD = f"""
UPDATE hub.session s SET state_reason = 'credit_exhausted' FROM ({_MAIN}) l
WHERE s.id = l.id AND l.n %% 5 = 0 AND s.state = 'idle'
"""
"""Every fifth listed main session that rests holds its prompts for want of credit (`steps.holds_sql`)."""
_PINGS = f"""
INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, gave_up_at,
  gave_up_reason, step_ended_at)
SELECT {V7}, CASE WHEN k.name = 'held' THEN l.held[1 + i %% cardinality(l.held)]
    ELSE l.free[1 + i %% cardinality(l.free)] END,
  CASE WHEN k.name IN ('entry', 'step') THEN 'whiteboard.entry' ELSE 'operation.finished' END,
  CASE WHEN k.name IN ('entry', 'step') THEN 'task' END,
  CASE WHEN k.name = 'step' THEN l.tasks[1 + i %% cardinality(l.tasks)] ELSE {V7} END::text,
  %(now)s::timestamptz - make_interval(secs => i), CASE WHEN k.name IN ('open', 'gave up') THEN 1 END,
  CASE WHEN k.name = 'gave up' THEN 'infinity'::timestamptz
    WHEN k.name IN ('open', 'held') THEN %(now)s::timestamptz END,
  CASE WHEN k.name = 'gave up' THEN %(now)s::timestamptz END, CASE WHEN k.name = 'gave up' THEN 'undelivered' END,
  CASE WHEN k.name = 'step' THEN %(now)s::timestamptz - make_interval(secs => i) END
FROM (SELECT array_agg(s.id ORDER BY s.id) FILTER (WHERE s.state_reason = 'credit_exhausted') AS held,
    array_agg(s.id ORDER BY s.id) FILTER (WHERE s.state_reason IS DISTINCT FROM 'credit_exhausted') AS free,
    array_agg(s.task_id ORDER BY s.id) AS tasks
  FROM hub.session s JOIN ({_MAIN}) m ON m.id = s.id) l,
  (VALUES ('open'), ('step'), ('held'), ('entry'), ('gave up')) AS k (name), generate_series(1, %(waiting)s) i
"""
"""The undelivered pings of every kind (`WAITING` each): open wakes, closes of an open step (their `ref` is its task),
wakes of sessions that hold their prompts, whiteboard pings, and wakes the hub gave up."""
KINDS = 5
_BEHIND = f"""
INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, step_ended_at)
SELECT {V7}, l.id, 'whiteboard.entry', 'task', l.task_id::text, %(now)s::timestamptz - interval '1 day',
  %(now)s::timestamptz - interval '1 day'
FROM ({_MAIN}) l JOIN hub.session s ON s.id = l.id
WHERE s.state = 'idle' AND s.state_reason IS DISTINCT FROM 'credit_exhausted' ORDER BY l.n LIMIT 1 RETURNING id::text
"""
"""The close of a step for a resting session that can run, older than every other ping of the stalled page."""
_TOLD = f"""
INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, delivered_at)
SELECT {V7}, l.a[1 + i %% cardinality(l.a)], 'operation.finished', NULL, {V7}::text,
  %(now)s::timestamptz - make_interval(secs => i), 1, %(now)s::timestamptz
FROM (SELECT array_agg(m.id) AS a FROM ({_MAIN}) m) l, generate_series(1, %(told)s) i
"""
"""The delivered pings of the same sessions, which the hub keeps."""
_MOVED = f"""
UPDATE hub.session p SET state_reason = 'runner_not_updated', redeliver_event_id = CASE WHEN x.n %% 2 = 0 THEN {V7} END
FROM (SELECT DISTINCT ON (l.id) l.n, e.id FROM ({_MAIN}) l JOIN hub.session e ON e.task_id = l.task_id
    AND e.depth = 0 AND e.state = 'stopped' WHERE l.n %% 7 = 3 ORDER BY l.id, e.created_at, e.id) x
WHERE p.id = x.id
"""
"""An ended main session of every seventh listed task was moved off a device with an outdated runner; every second of
them rested for open work, so its successor repeats its last instruction."""
_SUCCESSORS = f"""
UPDATE hub.session s SET failover_of = p.id FROM ({_MAIN}) l JOIN hub.session p ON p.task_id = l.task_id
  AND p.state = 'stopped' AND p.state_reason = 'runner_not_updated' WHERE s.id = l.id
RETURNING p.redeliver_event_id IS NOT NULL
"""
PING_TABLES = ("hub.session_ping", "hub.session")
PINGS_READ = "WITH RECURSIVE waiting AS MATERIALIZED"
"""The start of `agent_hub.notifications.pings.undelivered_read`: the measurement asserts that it ran once per
request, and so no statement that only counts its rows."""
FAILOVERS_READ = "SELECT s.id, s.failover_of, s.wg_id"
"""The start of `agent_hub.failover.device_state._read`: the measurement asserts that it ran."""


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[HubPool]:
    """The served hub's pools as `agent_hub.app` opens them (`open_served_pool`), not the smaller pool of the other hub
    tests: the device calls on their own connections, all of them open and warmed."""
    pool = open_served_pool(parse_connection_string(migrated_db.writer_url))
    try:
        yield pool
    finally:
        pool.close()


def _checkpoints(owner: psycopg.Connection[Any], desk: Desk) -> None:
    """The checkpoints, pins and failed starts of `_CHECKPOINTS` to `_FAILURES` (seeded after the fixture of #1872)."""
    values = {"now": desk.hub.clock(), "device": desk.scene.device.id}
    with owner.transaction():
        for statement in (_CHECKPOINTS, _PINS, _OWNERS, *_FAILURES):
            owner.execute(statement, values)
    owner.execute("ANALYZE " + ", ".join(CHECKPOINT_TABLES))


def _restarts(owner: psycopg.Connection[Any], desk: Desk) -> int:
    """Scene `restarts` (`_EARLIER`, `_RESTARTS`, seeded before the checkpoints, which then name the restarts); the
    number of main sessions added."""
    values = {"device": desk.scene.device.id, "other_device": desk.scene.other_device.id, "restarts": RESTARTS}
    with owner.transaction():
        owner.execute(_EARLIER, values)
        added = owner.execute(_copied(owner, _RESTARTS, "session", _RESTART_VALUES), values).rowcount
    owner.execute("ANALYZE hub.session")
    return added


def _pulls(owner: psycopg.Connection[Any], desk: Desk) -> int:
    """The open core pull requests of the listed tasks; their number. The seed runs as a backup restore does
    (`agent_hub.restoring`): one `created` link per listed task in one transaction would take a lock per task
    (`max_locks_per_transaction`, the migration's header)."""
    values = {"now": desk.hub.clock(), "device": desk.scene.device.id, "org": desk.org}
    with owner.transaction():
        owner.execute("SET LOCAL agent_hub.restoring = 'on'")
        owner.execute(_CORE_REPOS, values)
        owner.execute(_PULL_LINKS, values)
        pulls = owner.execute(_CORE_PULLS, values).rowcount
    owner.execute("ANALYZE " + ", ".join(PULL_TABLES))
    return pulls


def _mixed_page(owner: psycopg.Connection[Any], desk: Desk) -> tuple[int, str]:
    """More undelivered pings of every kind than one page holds, and successors of sessions ended `runner_not_updated`
    (`_HELD` to `_SUCCESSORS`, seeded after the checkpoints); how many of these the device state lists in
    `failovers`, and the ID of the ping behind the page (`_BEHIND`)."""
    values = {"now": desk.hub.clock(), "device": desk.scene.device.id, "waiting": WAITING, "told": PINGS_TOLD}
    with owner.transaction():
        for statement in (_HELD, _PINGS, _TOLD, _MOVED):
            assert owner.execute(statement, values).rowcount, statement
        behind = owner.execute(_BEHIND, values).fetchone()
        repeats = [row[0] for row in owner.execute(_SUCCESSORS, values).fetchall()]
    owner.execute("ANALYZE " + ", ".join(PING_TABLES))
    assert {True, False} <= set(repeats), "the successors after runner_not_updated are not of both kinds"
    assert behind is not None, "no resting session can run"
    return sum(repeats), str(behind[0])


def _turn_of(desk: Desk, behind: str) -> int | None:
    """After how many turns a stalled page lists the ping `behind`, read and stored as the route does it, within the
    round that runs; None: not in this round."""
    turning = PAGE // pings.TURNING_SHARE
    device, now = UUID(desk.scene.device.id), desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        for turn in range(-(-(KINDS * WAITING + 1) // turning) + 1):
            rows = kept.rows(connection, pings.undelivered_read(device, now))
            page = pings.listed(rows)
            assert PAGE - turning <= len(page) <= PAGE
            if any(item["ping_id"] == behind for item in page):
                return turn
            following = pings.next_turn(rows, now)
            if following is not None:
                pings.keep_turn(connection, device, following)
            now += timedelta(seconds=2 * pings.TURN_SECONDS)
    return None


def _assert_pings(desk: Desk, answer: dict[str, Any], repeated: int, behind: str, figures: str) -> None:
    """The answer holds a full page of pings, both kinds at its front, and the successors that repeat an instruction;
    the ping `behind` the stalled page has its turn."""
    kinds = [item["kind"] for item in answer["pings"]]
    front = PAGE - PAGE // pings.TURNING_SHARE
    assert len(kinds) == PAGE, figures
    assert kinds.count("whiteboard.entry") >= front // 2, figures
    assert _turn_of(desk, behind) is not None, "the ping behind a stalled page is not listed within a round"
    assert len(answer["failovers"]) == repeated, figures


def _offers(sessions: list[dict[str, Any]]) -> dict[str, int]:
    """How many listed main sessions the answer offers a checkpoint, refuses one (by reason) or neither."""
    found: dict[str, int] = {}
    for item in sessions:
        if item["depth"] != 0:
            continue
        refused = item.get("context_refused")
        kind = "context" if "context" in item else "none" if refused is None else f"refused {refused.get('reason', '')}"
        found[kind.strip()] = found.get(kind.strip(), 0) + 1
    return found


def _vms(owner: psycopg.Connection[Any], desk: Desk, *, elsewhere: bool) -> None:
    """The VMs, their occupying sessions and their samples of the module docstring (the SQL of #1872)."""
    values: dict[str, Any] = {
        "now": desk.hub.clock(), "device": desk.scene.device.id, "other_device": desk.scene.other_device.id,
        "wg": desk.wg, "first": OWN_FIRST, "own": OWN_VMS, "other": OTHER_VMS, "per": PER_VM, "step": STEP,
        "history": HISTORY,
    }  # fmt: skip
    with owner.transaction():
        owner.execute(_VMS, values)
        owner.execute(_OCCUPY, values)
        if elsewhere:
            owner.execute(_ELSEWHERE, values)
        owner.execute(_VM_SAMPLES, values)
        owner.execute(_SESSION_SAMPLES, values)
        owner.execute(_LATEST)
        owner.execute(
            "UPDATE hub.device SET capacity = '{\"pool_ready\": 0}'::jsonb WHERE id = %s",
            (desk.scene.device.id,),
        )
    owner.execute("ANALYZE " + ", ".join(TABLES))


def _route_statements() -> dict[str, tuple[int, int, float]]:
    """Per statement shape of the route: how many ran, how many of them over the maximum and the slowest of the process,
    from the hub's own timing."""
    found: dict[str, tuple[int, int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if ROUTE in item.owner:
            found[f"{item.shape.digest} {item.shape.text}"] = (item.count, item.over, item.largest)
    return found


def _seed(owner: psycopg.Connection[Any], desk: Desk, scene: str) -> tuple[int, int, int, str]:
    """The whole scene of the module docstring: how many ended main sessions `_restarts` added, how many pull requests
    `_pulls`, and the two values of `_mixed_page`."""
    _estate(desk, owner)
    _vms(owner, desk, elsewhere=scene == "device_600")
    restarts = _restarts(owner, desk) if scene == "restarts" else 0
    _checkpoints(owner, desk)
    pulls = _pulls(owner, desk)
    repeated, behind = _mixed_page(owner, desk)
    owner.execute(_CREDENTIALS, {"count": CREDENTIALS})
    owner.execute("ANALYZE hub.credential")
    return restarts, pulls, repeated, behind


@pytest.mark.timing
@pytest.mark.timeout(1800)
@pytest.mark.parametrize("scene", ["original", "device_600", "restarts"])
def test_the_device_state_of_a_device_with_hundreds_of_sessions_answers_within_the_maximum(  # noqa: PLR0917
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    hub_pool: HubPool,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    scene: str,
) -> None:
    desk = Desk(org_device_scene(world))
    restarts, pulls, repeated, behind = _seed(owner, desk, scene)
    seeded = (*SEEDED, *TABLES, *CHECKPOINT_TABLES, *PULL_TABLES, *PING_TABLES, "hub.credential")
    quiet(migrated_db, *dict.fromkeys(seeded))
    # ADR-1882 second amendment of 2026-12-23: the preferred Review 2 model is in effect, and no task of the estate
    # holds a record of its family, so the device state names the base's model for every listed task
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)
    hub = desk.hub
    listed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE device_id = %s AND state NOT IN ('stopped', 'failed')",
        desk.scene.device.id,
    )[0][0]
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    client = fleet.client(desk.scene.device)
    prepared = rehearsal.prepare(hub_pool, hub.config, hub.clock)  # the start of the served hub (module docstring)
    before = _route_statements()
    for _ in range(1 + TRIES):  # the first one cold
        response = client.get(ROUTE)
        assert response.status_code == 200, response.text
    assert len(hub_time.seconds) == 1 + TRIES
    sessions = response.json()["sessions"]
    assert len(sessions) == listed
    assert len(response.json()["agent_profiles"]["sessions"]) == listed
    offers = _offers(sessions)
    named = [item for item in sessions if "pull_repos" in item]
    # this scene's runs and runs over the maximum of each statement (the hub keeps its figures per process; the slowest
    # is the process's, so the bound is judged on the runs over the maximum of this scene)
    statements = {
        shape: (count - before.get(shape, (0, 0, 0.0))[0], over - before.get(shape, (0, 0, 0.0))[1], largest)
        for shape, (count, over, largest) in _route_statements().items()
    }
    lines = [
        f"{scene}: {listed} sessions listed for the measured device, {restarts} ended main sessions added",
        f"{scene} the start: {prepared}",
        f"{scene} device state at the hub: slowest {max(hub_time.seconds) * 1000:.1f} ms,"
        f" cold {hub_time.seconds[0] * 1000:.1f} ms,"
        f" {sum(value > BOUND for value in hub_time.seconds)} over the maximum,"
        f" every request ms {[round(value * 1000, 1) for value in hub_time.seconds]}",
        f"{scene} statements of the route: {sum(count for count, _, _ in statements.values())} runs in"
        f" {1 + TRIES} requests",
        f"{scene} checkpoint offers of the listed main sessions: {dict(sorted(offers.items()))}",
        f"{scene} pings: {len(response.json()['pings'])} listed of {KINDS * WAITING + 1} undelivered ones, {repeated}"
        " successors after runner_not_updated that repeat an instruction",
        f"{scene} pull_repos: {pulls} open core pull requests of the listed tasks, {len(named)} sessions named them",
    ]
    lines.extend(
        f"{scene} statement: {count} runs, {over} over the maximum, slowest in the process {largest * 1000:.1f} ms:"
        f" {shape[:160]}"
        for shape, (count, over, largest) in sorted(statements.items(), key=lambda item: (-item[1][1], -item[1][2]))
        if count
    )
    print("\n".join(lines))
    # every branch of the offer was answered, so every statement behind it ran at this volume
    assert {"context", "refused", "refused model_family", "refused context_overflow"} <= set(offers), offers
    ran = {
        start for start in OFFER_STATEMENTS for shape, (count, _, _) in statements.items() if count and start in shape
    }
    assert ran == set(OFFER_STATEMENTS), "\n".join(lines)
    assert any(count and PREFERRED_READ in shape for shape, (count, _, _) in statements.items()), "\n".join(lines)
    assert not any(count and SEPARATE_READ in shape for shape, (count, _, _) in statements.items()), "\n".join(lines)
    assert response.json()["review2_task_models"], "the preferred model's live read named no task"
    # `pull_repos`: every listed main session names its task's repositories, at rest included, in one statement
    assert len(named) == sum(item["depth"] == 0 for item in sessions), "\n".join(lines)
    assert all(len(item["pull_repos"]) == PULLS_PER_TASK and item["depth"] == 0 for item in named), named[:3]
    assert any(count and PULL_READ in shape for shape, (count, _, _) in statements.items()), "\n".join(lines)
    _assert_pings(desk, response.json(), repeated, behind, "\n".join(lines))
    assert any(count and FAILOVERS_READ in shape for shape, (count, _, _) in statements.items()), "\n".join(lines)
    assert sum(count for shape, (count, _, _) in statements.items() if PINGS_READ in shape) == 1 + TRIES
    assert (restarts > 0) == (scene == "restarts"), restarts
    statements_over = sum(over for _, over, _ in statements.values())
    assert (max(hub_time.seconds) <= BOUND, statements_over) == (True, 0), "\n".join(lines)
