"""U-HUB-earlystop (timing, ADR-1191 sections 2 and 4; #2194): every parameterised read of the early-stop check stays
below the maximum in every execution, also in a generic plan, at the volume of a hub that has run the check for a long
time - the pattern of `tests/platform/hub/movedtarget/test_movedtarget_plan_timing.py`, whose lessons the check's
statements follow (the listing starts from the device's live main sessions and reads each one's continuations in a
lateral subquery kept by `OFFSET 0`; the job's read of undecided cases has its cursor as its only bound).

The scene (`_seed`): `TASKS` tasks with one main session and one working mode each (the coordinator mode on every
second one, the mode `monitor` on every tenth) on `DEVICES` other devices, a third of them closed; `CASES` cases of
those sessions in `hub.early_stop_event` (found and ordered, every second one delivered: more than 600,000 rows), half
of them within `LIST_WINDOW`; `TRANSITIONS` transitions of `MOVING` other sessions and `OPERATIONS` operations of the
other sessions; and `LISTED` idle main sessions on the measured device, each with a continuation ordered a minute ago.
Beside them the reads of a person's stop and interrupt and of an urgency hold at volume (`seed_holds_and_controls`,
Review 1 at 0d43cda): `HOLDS` urgency holds of the other sessions (2,000 open), `audit_rows()` audit rows of the other
sessions continuing the chain (2,000,000, or production's 11.8 million with
`AGENT_HUB_AUDIT_TIMING_VOLUME=production`), every `CONTROL_EVERY`th a person's `session.control`, and `OWN_ROWS`
control rows and released holds of each listed session that hold none of them. The listing's custom plan (`CUSTOM`)
and its generic plan name `audit_session_action` and `urgency_hold_open`, and so do the decision's reads of them
(`store._SESSION`, `failover.HELD_SQL`). The read of a handed job runs for two tasks of `OWN_STEPS` audit rows each: one
of the hub's own steps, and one whose whole window holds nothing but late reports (`_LATE_REPORTS`); its slowest
execution is the row `WORK earlystop.handed_job` (`measured-work.csv`), printed with the rows of `hub.audit`.
What the record, the close and the booking of a report ask about the early stops of a task (ADR-4681 section 7,
`agent_hub.tasks.pending`, `completion._AFTER_STOP`) runs for a task of `EARLIER_SESSIONS` main sessions with
`EARLIER_CASES` earlier cases each and a report that arrived late, and so does the proof of a checked turn
(`outbox._CHECKED`).

Each statement of `_statements` runs `EXECUTIONS` times on a connection with the hub's defaults and `EXECUTIONS` times
on a connection with `plan_cache_mode = force_generic_plan` (a setting of that test connection alone); every execution
is timed from the call to its last row and must stay below `BOUND_MS` - no average, percentile or repetition excuses
one. The generic plan of each statement (`EXPLAIN (GENERIC_PLAN)`) reads none of the seeded tables in a sequential scan
and names the indexes of `INDEXES`; the inserts of the check (`INSERTS`) are planned the same way and not run. The
job's read of undecided cases is proven by its work as well: `EXPLAIN (ANALYZE)` of its custom and its forced generic
plan shows the scan of `early_stop_event_found` return exactly one page with no filter beside its index condition.

The seed is a bulk load, so that it fits the test's hard limit: the secondary indexes of `_SEEDED` are built after the
rows, from their own definitions (`deferred_indexes`); the other sessions' transitions are written before the sessions,
whose insert then takes `active_at` from the newest one (`hub.session_active_at`) instead of one update per transition;
and the bulk tasks carry their `number` and `rank`, which the triggers would draw one by one from the organization's
counter. The volume, the constraints and the indexes are the same either way.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.coordinator import turns
from agent_hub.crypto.ids import uuid7
from agent_hub.earlystop import jobs, outbox, store
from agent_hub.notices import early_stop
from agent_hub.operations.types import HUMAN_TYPES
from agent_hub.sessions import failover
from agent_hub.tasks import completion, pending
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured as measured_work
from tests.platform.hub.merging.test_merge_managers_timing import audit_rows
from tests.platform.hub.models.test_program_limits_timing import deferred_indexes
from tests.platform.hub.movedtarget.test_movedtarget_plan_timing import BOUND_MS, EXECUTIONS, _numbered, _plan, _timed
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing]
TASKS = 300_000
DEVICES = 50
CASES = 260_000
"""Cases of other sessions: a found and an ordered row each, a delivered row for every second one (650,000 rows)."""
TRANSITIONS, OPERATIONS = 200_000, 200_000
MOVING = 5_000
"""The other sessions the transitions belong to, 40 each, working and idle in turn: a session's history. With at most
one transition per session the primary key costs the planner as much as `session_transition_idle`: it takes either."""
LISTED = 30
UNDECIDED_COND = "Index Cond: (ROW(at, id) > ROW($1, $2))"
_SEEDED = (
    "hub.task",
    "hub.task_mode",
    "hub.session",
    "hub.early_stop_event",
    "hub.session_transition",
    "hub.operation",
    "hub.urgency_hold",
    "hub.audit",
)
_SCANNED = re.compile(
    r"Seq Scan on (early_stop_event|task|task_mode|session|session_transition|operation|urgency_hold|audit)\b"
)
_SEED = (
    # tasks of the other devices in 30,000 organizations, a third closed
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at,"
    " number, rank)"
    " SELECT md5('t' || g)::uuid, md5('org-' || (g %% 30000))::uuid, md5('wg-' || (g %% 30000))::uuid,"
    " md5('owner-' || (g %% 500))::uuid, (ARRAY['idle', 'closed', 'working'])[1 + g %% 3],"
    " %(now)s - make_interval(secs => g), %(now)s, %(now)s,"
    " CASE WHEN g %% 3 = 1 THEN %(now)s END, 1 + g / 30000, hub.rank_head(g)"
    " FROM generate_series(1, %(tasks)s) g",
    # one working mode per task: the coordinator mode on every second one, the monitor on every tenth (step 1)
    "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
    " SELECT md5('t' || g)::uuid, CASE WHEN g %% 10 = 0 THEN 'monitor' WHEN g %% 2 = 0 THEN 'coordinator'"
    " ELSE 'auto_merge' END, 1, (ARRAY['on', 'off'])[1 + (g / 2) %% 2], %(owner)s, 'web', %(now)s"
    " FROM generate_series(1, %(tasks)s) g",
    # transitions of the other sessions, before the sessions (module docstring)
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('s' || (1 + g %% %(moving)s))::uuid, g, (ARRAY['working', 'idle'])[1 + g / %(moving)s %% 2], NULL,"
    " %(now)s - make_interval(secs => g), %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(transitions)s) g",
    # one main session per task on one of the other devices
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('s' || g)::uuid, md5('t' || g)::uuid, %(org)s, %(wg)s, %(owner)s,"
    " md5('d' || (g %% %(devices)s))::uuid, 0, (ARRAY['idle', 'stopped', 'suspended', 'working'])[1 + g %% 4],"
    " %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(tasks)s) g",
    # their cases: found (by the session's device), ordered and every second one delivered, half within the list window
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,"
    " turn_seq, answers, device_id, at)"
    " SELECT CASE WHEN e = 'found' THEN md5('c' || c)::uuid ELSE gen_random_uuid() END, md5('c' || c)::uuid,"
    " %(org)s, %(wg)s, md5('t' || (1 + c %% %(tasks)s))::uuid, md5('s' || (1 + c %% %(tasks)s))::uuid, e,"
    " CASE WHEN e = 'found' THEN 1 END, CASE WHEN e = 'found' THEN 'question' END,"
    " CASE WHEN e = 'found' THEN %(now)s - make_interval(mins => c %% 720) END,"
    " CASE WHEN e = 'found' THEN c END, CASE WHEN e = 'ordered' THEN 1 END,"
    " CASE WHEN e IN ('found', 'delivered') THEN md5('d' || ((1 + c %% %(tasks)s) %% %(devices)s))::uuid END,"
    " %(now)s - make_interval(mins => c %% 720)"
    " FROM generate_series(1, %(cases)s) c CROSS JOIN unnest(ARRAY['found', 'ordered', 'delivered']) e"
    " WHERE e <> 'delivered' OR c %% 2 = 0",
    # operations of the other sessions
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    " SELECT gen_random_uuid(), %(org)s, %(wg)s, md5('t' || (1 + g %% %(tasks)s))::uuid,"
    " md5('s' || (1 + g %% %(tasks)s))::uuid, md5('d' || (g %% %(devices)s))::uuid, %(owner)s,"
    " (ARRAY['github.commit', 'human.question', 'test.run', 'task.complete', 'github.get_checks'])[1 + g %% 5],"
    " (ARRAY['succeeded', 'executing', 'rejected'])[1 + g %% 3], %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(operations)s) g",
    # the measured device's idle main sessions, each with its working transition and a continuation a minute ago
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " SELECT md5('mt' || g)::uuid, %(org)s, %(wg)s, %(owner)s, 'idle', %(now)s, %(now)s, %(now)s"
    " FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('ms' || g)::uuid, md5('mt' || g)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'idle',"
    " %(now)s - interval '1 hour' FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('ms' || g)::uuid, 1, 'working', NULL, %(now)s - interval '10 minutes', %(now)s - interval '10 minutes'"
    " FROM generate_series(0, %(listed)s - 1) g",
    # ... and the end of that turn, the `idle` transition each one's case names (`turn_at`, `turn_seq` 2): the read of
    # the reported turn end (`store._TURN_END`) runs on a turn end it finds (#2310, Review 2 of #2194 finding 9)
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('ms' || g)::uuid, 2, 'idle', NULL, %(now)s - interval '2 minutes', %(now)s - interval '2 minutes'"
    " FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,"
    " turn_seq, answers, device_id, at)"
    " SELECT CASE WHEN e = 'found' THEN md5('mc' || g)::uuid ELSE gen_random_uuid() END, md5('mc' || g)::uuid,"
    " %(org)s, %(wg)s, md5('mt' || g)::uuid, md5('ms' || g)::uuid, e, CASE WHEN e = 'found' THEN 1 END,"
    " CASE WHEN e = 'found' THEN 'open' END, CASE WHEN e = 'found' THEN %(now)s - interval '2 minutes' END,"
    " CASE WHEN e = 'found' THEN 2 END, CASE WHEN e = 'ordered' THEN 1 END,"
    " CASE WHEN e = 'found' THEN %(device)s::uuid END, %(now)s - interval '1 minute'"
    " FROM generate_series(0, %(listed)s - 1) g CROSS JOIN unnest(ARRAY['found', 'ordered']) e",
)


HOLDS, OPEN_EVERY = 102_000, 51
"""Urgency holds of other sessions, one in every `OPEN_EVERY` still open (2,000 open, 100,000 released): the volume of
the largest workgroup in `tests/platform/hub/urgency/test_timing.py`."""
CONTROL_EVERY = 10
"""One in this many seeded audit rows is a person's `session.control` (stop, interrupt or suspend) of another session;
the others are other actions of those sessions."""
OWN_ROWS = 20
"""The measured sessions' own control rows and released holds each: suspensions and interrupts before their newest
turn, which hold none of them, so the listing reads them and still lists every one."""
_HOLDS = (
    "INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent,"
    " measured_at, held_at, released_at, release_cause, release_percent)"
    " SELECT gen_random_uuid(), md5(%(session_prefix)s::text || g)::uuid, md5(%(task_prefix)s::text || g)::uuid,"
    " %(org)s::uuid, 'normal', 6, 'general', 4.5, %(now)s - interval '2 hours', %(now)s - interval '2 hours',"
    " CASE WHEN g %% %(open_every)s <> 0 THEN %(now)s - interval '1 hour' END,"
    " CASE WHEN g %% %(open_every)s <> 0 THEN 'figure' END, CASE WHEN g %% %(open_every)s <> 0 THEN 7.5 END"
    " FROM generate_series(1, %(holds)s) g"
)
"""The holds of other sessions (`HOLDS`), as `agent_hub.urgency.store` writes them."""
_OWN_HOLDS = (
    "INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent,"
    " measured_at, held_at, released_at, release_cause, release_percent)"
    " SELECT gen_random_uuid(), s.id, COALESCE((SELECT x.task_id FROM hub.session x WHERE x.id = s.id), s.id),"
    " %(org)s::uuid, 'normal', 6, 'general', 4.5, %(before)s - make_interval(hours => k + 1),"
    " %(before)s - make_interval(hours => k + 1), %(before)s - make_interval(hours => k), 'figure', 7.5"
    " FROM unnest(%(sessions)s::uuid[]) AS s(id) CROSS JOIN generate_series(1, %(own)s) k"
)
"""Released holds of the measured sessions (`OWN_ROWS` each): none holds them now."""
_CONTROLS = (
    "WITH head AS (SELECT COALESCE(max(seq), 0) AS seq FROM hub.audit)"
    " INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, session_id, target_kind,"
    " target_id, detail, prev_hash, hash)"
    " SELECT head.seq + g, date_trunc('milliseconds', %(now)s - make_interval(secs => g)), %(owner)s::uuid,"
    " CASE WHEN g %% %(every)s = 0 THEN 'user' ELSE 'device' END,"
    " CASE WHEN g %% %(every)s = 0 THEN 'session.control' ELSE 'operation.succeeded' END, 'ok', %(org)s::uuid,"
    " %(wg)s::uuid, s.id, 'session', s.id::text,"
    " CASE WHEN g %% %(every)s = 0 THEN jsonb_build_object('action',"
    " (ARRAY['stop', 'interrupt', 'suspend'])[1 + g / %(every)s %% 3]) ELSE '{}'::jsonb END,"
    " CASE WHEN head.seq + g > 1 THEN md5('p' || (head.seq + g)) || md5('q' || (head.seq + g)) END,"
    " md5('h' || (head.seq + g)) || md5('j' || (head.seq + g))"
    " FROM head, generate_series(1, %(audits)s) g,"
    " LATERAL (SELECT md5(%(session_prefix)s::text || (1 + g %% %(sessions_count)s))::uuid AS id) s"
)
"""`audit_rows()` audit rows of other sessions continuing the chain's sequence, with stand-in hashes, as the other
timing tests write the audit (`tests/platform/hub/contexts/test_merge_obligations_timing.py`); one in `CONTROL_EVERY` a
person's `session.control` in the shape `agent_hub.sessions.controls` writes it (actor `user`, target the session,
`detail {action}`)."""
_OWN_CONTROLS = (
    "WITH head AS (SELECT COALESCE(max(seq), 0) AS seq FROM hub.audit),"
    " own AS (SELECT s.id, k, row_number() OVER (ORDER BY s.id, k) AS n"
    " FROM unnest(%(sessions)s::uuid[]) AS s(id) CROSS JOIN generate_series(1, %(own)s) k)"
    " INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, session_id, target_kind,"
    " target_id, detail, prev_hash, hash)"
    " SELECT head.seq + o.n, date_trunc('milliseconds', %(before)s - make_interval(secs => o.k)), %(owner)s::uuid,"
    " 'user', 'session.control', 'ok', %(org)s::uuid, %(wg)s::uuid, o.id, 'session', o.id::text,"
    " jsonb_build_object('action', CASE WHEN o.k %% 2 = 0 THEN 'suspend' ELSE 'interrupt' END),"
    " CASE WHEN head.seq + o.n > 1 THEN md5('p' || (head.seq + o.n)) || md5('q' || (head.seq + o.n)) END,"
    " md5('h' || (head.seq + o.n)) || md5('j' || (head.seq + o.n))"
    " FROM head, own o"
)
"""The measured sessions' own control rows (`OWN_ROWS` each): suspensions, and interrupts before `before`, a time before
each one's newest turn began - none of them holds the session."""
OWN_STEPS = 20_000
"""The measured task's own audit rows, every second one a `task.mode_driver` of the hub's steps and every tenth of
those a job a device handed, all of them before the measured turn began (`store._HANDED_JOB`)."""
_OWN_STEPS = (
    "WITH head AS (SELECT COALESCE(max(seq), 0) AS seq FROM hub.audit)"
    " INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, target_kind,"
    " target_id, detail, prev_hash, hash)"
    " SELECT head.seq + g, date_trunc('milliseconds', %(now)s - interval '1 hour'),"
    " CASE WHEN g %% 20 = 0 THEN %(device)s::uuid END, CASE WHEN g %% 20 = 0 THEN 'device' ELSE 'hub' END,"
    " CASE WHEN g %% 2 = 0 THEN 'task.mode_driver' ELSE 'task.state' END, 'ok', %(org)s::uuid, %(wg)s::uuid,"
    " md5('mt0')::uuid, 'task', md5('mt0')::uuid::text,"
    " CASE WHEN g %% 2 = 0 THEN jsonb_build_object('mode', 'coordinator', 'step', 'review_1') ELSE '{}'::jsonb END,"
    " CASE WHEN head.seq + g > 1 THEN md5('p' || (head.seq + g)) || md5('q' || (head.seq + g)) END,"
    " md5('h' || (head.seq + g)) || md5('j' || (head.seq + g))"
    " FROM head, generate_series(1, %(steps)s) g"
)
_LATE_REPORTS = (
    "WITH head AS (SELECT COALESCE(max(seq), 0) AS seq FROM hub.audit)"
    " INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, target_kind,"
    " target_id, detail, prev_hash, hash)"
    " SELECT head.seq + g, date_trunc('milliseconds', %(now)s - interval '1 minute'), %(device)s::uuid, 'device',"
    " 'task.mode_driver', 'ok', %(org)s::uuid, %(wg)s::uuid, md5('mt1')::uuid, 'task', md5('mt1')::uuid::text,"
    " jsonb_build_object('mode', 'coordinator', 'step', 'review_1', 'begun', true),"
    " CASE WHEN head.seq + g > 1 THEN md5('p' || (head.seq + g)) || md5('q' || (head.seq + g)) END,"
    " md5('h' || (head.seq + g)) || md5('j' || (head.seq + g))"
    " FROM head, generate_series(1, %(steps)s) g"
)
"""The worst case of `store._HANDED_JOB`: as many rows of a second measured task, each a job a device handed since the
measured turn began, whose own turn the hub knew before the report (`begun`). So the whole window of `JOB_SCAN_LIMIT`
rows passes every other condition, and none of them answers."""
LATE_REPORTS = "store._HANDED_JOB, late reports alone"
EARLIER_SESSIONS, EARLIER_CASES = 20, 500
"""The main sessions of one task and the early stops of each, one per turn, which nothing settled."""
_EARLIER_STOPS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " SELECT md5('et0')::uuid, %(org)s, %(wg)s, %(owner)s, 'idle', %(now)s, %(now)s, %(now)s",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('es' || g)::uuid, md5('et0')::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0,"
    " CASE g WHEN 0 THEN 'idle' ELSE 'stopped' END, %(now)s - make_interval(days => g + 1)"
    " FROM generate_series(0, %(earlier_sessions)s - 1) g",
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('es' || g)::uuid, n, CASE n %% 2 WHEN 1 THEN 'working' ELSE 'idle' END, NULL,"
    " %(now)s - make_interval(days => g) - make_interval(mins => 2 * %(earlier_cases)s - n),"
    " %(now)s - make_interval(days => g) - make_interval(mins => 2 * %(earlier_cases)s - n)"
    " FROM generate_series(0, %(earlier_sessions)s - 1) g CROSS JOIN generate_series(1, 2 * %(earlier_cases)s) n",
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,"
    " turn_seq, device_id, at) SELECT k.id, k.id, %(org)s, %(wg)s, md5('et0')::uuid, t.session_id, 'found', 1,"
    " 'question', t.at, t.seq, %(device)s, t.at FROM hub.session_transition t"
    " CROSS JOIN LATERAL (SELECT md5('ec' || t.session_id::text || t.seq)::uuid AS id) k"
    " WHERE t.state = 'idle' AND t.session_id IN (SELECT md5('es' || g)::uuid"
    " FROM generate_series(0, %(earlier_sessions)s - 1) g)",
    # requested before the newest stopped turn ended, decided now
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,"
    " decided_at) SELECT md5('eo')::uuid, %(org)s, %(wg)s, md5('et0')::uuid, md5('es0')::uuid, %(device)s, %(owner)s,"
    " 'task.complete', 'succeeded', %(now)s - interval '3 hours', %(now)s",
)


def seed_holds_and_controls(
    connection: psycopg.Connection[Any],
    *,
    org: str,
    wg: str,
    owner: str,
    now: datetime,
    before: datetime,
    prefixes: tuple[str, str],
    sessions_count: int,
    measured: list[str],
) -> None:
    """The reads of a person's stop and interrupt and of an urgency hold at volume (Review 1 at 0d43cda): `HOLDS` holds
    and `audit_rows()` audit rows of the other sessions (`md5(<session prefix> || n)`, their tasks
    `md5(<task prefix> || n)`), and the measured sessions' own rows that hold none of them, written as the tables'
    owner; `before` lies before each measured session's newest turn."""
    session_prefix, task_prefix = prefixes
    values = {
        "org": org,
        "wg": wg,
        "owner": owner,
        "now": now,
        "before": before,
        "session_prefix": session_prefix,
        "task_prefix": task_prefix,
        "sessions_count": sessions_count,
        "sessions": measured,
        "holds": HOLDS,
        "open_every": OPEN_EVERY,
        "every": CONTROL_EVERY,
        "audits": audit_rows(),
        "own": OWN_ROWS,
    }
    for statement in (_HOLDS, _OWN_HOLDS, _CONTROLS, _OWN_CONTROLS):
        connection.execute(statement, values)
    found = connection.execute(
        "SELECT (SELECT count(*) FROM hub.urgency_hold WHERE released_at IS NULL),"
        " (SELECT count(*) FROM hub.audit WHERE action = 'session.control')"
    ).fetchone()
    assert found is not None
    print(f"\nseeded {HOLDS + len(measured) * OWN_ROWS} urgency holds ({found[0]} open), {audit_rows()} audit rows")
    assert found[0] >= HOLDS // OPEN_EVERY, found
    assert found[1] >= audit_rows() // CONTROL_EVERY + len(measured) * OWN_ROWS, found


def _seed(database: HubDatabase, now: datetime) -> dict[str, Any]:
    """`_SEED` at the volume of the module docstring, then a quiet database; the measured IDs."""
    org, wg, owner, device = str(uuid7()), str(uuid7()), str(uuid7()), str(uuid7())
    values = {
        "org": org,
        "wg": wg,
        "owner": owner,
        "device": device,
        "now": now,
        "tasks": TASKS,
        "devices": DEVICES,
        "cases": CASES,
        "transitions": TRANSITIONS,
        "moving": MOVING,
        "operations": OPERATIONS,
        "listed": LISTED,
    }
    measured = [str(UUID(hashlib.md5(f"ms{g}".encode()).hexdigest())) for g in range(LISTED)]
    with database.admin() as admin:
        admin.execute("SET maintenance_work_mem = '256MB'")  # this connection's alone: the index builds sort in memory
        with deferred_indexes(admin, tuple(table.removeprefix("hub.") for table in _SEEDED)):
            for statement in _SEED:
                admin.execute(statement, values)
            seed_holds_and_controls(
                admin,
                org=org,
                wg=wg,
                owner=owner,
                now=now,
                before=now - timedelta(hours=1),  # the measured sessions' turn began ten minutes ago
                prefixes=("s", "t"),
                sessions_count=TASKS,
                measured=measured,
            )
        events = admin.execute("SELECT count(*) FROM hub.early_stop_event").fetchone()[0]  # type: ignore[index]
        tasks = admin.execute("SELECT count(*) FROM hub.task").fetchone()[0]  # type: ignore[index]
        [(session, task, case)] = admin.execute(
            "SELECT md5('ms0')::uuid, md5('mt0')::uuid, md5('mc0')::uuid"
        ).fetchall()
        for statement in (_OWN_STEPS, _LATE_REPORTS):
            admin.execute(statement, {**values, "steps": OWN_STEPS})
        for statement in _EARLIER_STOPS:
            counts = {"earlier_sessions": EARLIER_SESSIONS, "earlier_cases": EARLIER_CASES}
            admin.execute(statement, {**values, **counts})
        # the chain's sequence has no gap here, so its end is the count
        [(audits,)] = admin.execute("SELECT max(seq) FROM hub.audit").fetchall()
    assert events >= 600_000, events
    assert tasks >= TASKS, tasks
    assert audits >= audit_rows() + 2 * OWN_STEPS, audits
    print(f"\nseeded {events} early_stop_event rows, {tasks} tasks, {audits} rows of hub.audit in all")
    quiet(database, *_SEEDED)
    found = {"device": device, "session": session, "task": task, "case": case, "org": org}
    return {**found, "sessions": measured, "audits": audits}


def _statements(ids: dict[str, Any], now: datetime) -> dict[str, tuple[str, Any]]:
    """Every parameterised read of the check with the parameters of the measured device, session, task and case."""
    session, task, case, device = ids["session"], ids["task"], ids["case"], ids["device"]
    stopped, last, report = (str(UUID(hashlib.md5(name).hexdigest())) for name in (b"et0", b"es0", b"eo"))
    of_task = {
        name: (f"SELECT {condition('%(task)s::uuid')}", {"task": stopped})
        for name, condition in (
            ("pending.ended_early_sql", pending.ended_early_sql),
            ("pending.broken_off_sql", pending.broken_off_sql),
            ("pending.end_unchecked_sql", pending.end_unchecked_sql),
        )
    }
    return {
        **of_task,
        "completion._AFTER_STOP": (completion._AFTER_STOP, (report,)),
        # the answer to a mere question, which settles none of the early stops read above
        "outbox._CHECKED": (outbox._CHECKED + " RETURNING s.id", {"session": last, "work": False}),
        "notices._LISTED": (
            early_stop._LISTED,
            {"device": device, "since": now - early_stop.LIST_WINDOW, "limit": 100},
        ),
        "notices._ONE": (early_stop._ONE, (case, session, device)),
        "notices._DELIVERED": (early_stop._DELIVERED, (case,)),
        "outbox._SESSION": (outbox._SESSION, (session,)),
        "store._UNDECIDED": (
            store._UNDECIDED,
            # the cursor at the start of the window, as `store.undecided` moves it there
            {"after_at": now - store.SCAN_WINDOW, "after_id": str(UUID(int=0)), "page": store.SCAN_PAGE_LIMIT},
        ),
        # the job's note at its bound, the measured case among cases of other sessions (ADR-2194 point 18)
        "store._NOTED": (store._NOTED, ([str(case), *(uuid7() for _ in range(jobs.NOTED_MAX - 1))],)),
        "store._TURN_END": (
            store._TURN_END,
            {"session": session, "scan": store.TURN_SCAN_LIMIT, "at": now - timedelta(minutes=2)},
        ),
        "store._SESSION": (store._SESSION, (list(store.UNANSWERED_MODES), turns.MODE, store.MONITOR, session)),
        "store._NEWEST_TURN": (store._NEWEST_TURN, (session,)),
        "store._TURN_REASON": (store._TURN_REASON, (session, 1)),
        "store._TURN_START": (store._TURN_START, (session, 2**30)),
        "store._PERSON_AT": (store._PERSON_AT, (session, store.TYPED_TURN, 2**30)),
        "store._RUNNING": (
            store._RUNNING,
            (session, now - store.OPEN_WINDOW, list(store.OPEN_STATES), sorted(HUMAN_TYPES)),
        ),
        "store._ORDERED": (store._ORDERED, (session, now - timedelta(days=1))),
        "store._PROGRESS": (store._PROGRESS, (session, now - timedelta(days=1), list(store.REFUSED))),
        "failover.HELD_SQL": (failover.HELD_SQL, (session, session, session)),
        # the newest rows of the task hold no delivered job since the turn began: all of them are read
        "store._HANDED_JOB": (
            store._HANDED_JOB,
            (ids["org"], str(task), store.JOB_SCAN_LIMIT, now - timedelta(minutes=10), turns.MODE),
        ),
        LATE_REPORTS: (
            store._HANDED_JOB,
            (
                ids["org"],
                str(UUID(hashlib.md5(b"mt1").hexdigest())),
                store.JOB_SCAN_LIMIT,
                now - timedelta(minutes=10),
                turns.MODE,
            ),
        ),
        # every main session of the measured device, as the listing of the coordinator's jobs reads them at most
        "store._PENDING": (store._PENDING, (ids["sessions"], now - store.PENDING_MAX)),
    }


DEVICE_INDEXES = ("session_device_live", "session_device_occupying")
"""The partial indexes of a device's sessions: the generic plan of `notices._LISTED` enters the sessions by one of them
(at this volume the planner takes `session_device_occupying`, whose rows it rechecks for `idle`)."""
INDEXES = {
    "notices._LISTED": ("early_stop_event_session", "audit_session_action", "urgency_hold_open"),
    "notices._DELIVERED": ("early_stop_event_delivered",),
    "store._UNDECIDED": ("early_stop_event_found",),
    "store._NOTED": ("early_stop_event_pkey",),
    "store._TURN_END": ("session_transition_idle",),
    "store._ORDERED": ("early_stop_event_session",),
    "store._SESSION": ("urgency_hold_open",),
    "failover.HELD_SQL": ("audit_session_action",),
    "store._HANDED_JOB": ("audit_org_target_action_newest",),
    LATE_REPORTS: ("audit_org_target_action_newest",),
    "store._PENDING": ("early_stop_event_turn", "early_stop_event_decided"),
}
"""The indexes the generic plan of a statement must name - for the listing also its custom plan (`CUSTOM`): the
person's stop and interrupt by `audit_session_action` (`session_id`, `action`, `at`, partial on the literal action
`session.control`), the open urgency hold by `urgency_hold_open` (`session_id`, partial on `released_at IS NULL`), the
reported turn end by `session_transition_idle` (`session_id`, `at`, partial on `state = 'idle'`; #2335), and a task's
newest rows of a handed job by `audit_org_target_action_newest`, whose order `(- seq)` no other index returns."""
CUSTOM = ("notices._LISTED",)
"""The statements whose custom plan for the measured values must name `INDEXES` as well (Review 1 at 0d43cda)."""
INSERTS = {"notices._DELIVER": early_stop._DELIVER, "store._DECISION": store._DECISION, "store._FOUND": store._FOUND}


def _one_page(connection: psycopg.Connection[Any], statement: str, params: dict[str, Any], *, generic: bool) -> None:
    """`EXPLAIN (ANALYZE)` of the read of undecided cases: the custom plan for the values, or - with `generic` - the
    statement prepared on the server and executed under `force_generic_plan`. Its scan of `early_stop_event_found`
    returns exactly `SCAN_PAGE_LIMIT` rows, bounded by its index condition alone (no `Filter` beside it)."""
    explain = "EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) "
    if generic:
        names = list(dict.fromkeys(re.findall(r"%\((\w+)\)s", statement)))
        connection.execute("SET plan_cache_mode = force_generic_plan")
        connection.execute(f"PREPARE one_page AS {_numbered(statement)}")
        values = sql.SQL(", ").join(sql.Literal(params[name]) for name in names)
        query = sql.SQL(explain + "EXECUTE one_page ({})").format(values)
        lines = [row[0] for row in connection.execute(query).fetchall()]
        connection.execute("DEALLOCATE one_page")
    else:
        lines = [row[0] for row in connection.execute(explain + statement, params).fetchall()]
    text = "\n".join(lines)
    print(text)
    assert ("$1" in text) == generic, text
    [start] = [index for index, line in enumerate(lines) if "Index Scan using early_stop_event_found" in line]
    depth = len(lines[start]) - len(lines[start].lstrip())
    node = [lines[start]]
    for line in lines[start + 1 :]:
        if len(line) - len(line.lstrip()) <= depth or line.lstrip().startswith("->"):
            break
        node.append(line)
    assert f"rows={store.SCAN_PAGE_LIMIT} loops=1" in node[0], text
    conditions = [line.strip() for line in node[1:]]
    assert [line for line in conditions if line.startswith("Index Cond:")] != [], text
    assert [line for line in conditions if "Filter" in line] == [], text


def test_every_read_of_the_check_stays_within_the_bound_in_its_generic_plan(migrated_db: HubDatabase) -> None:
    now = datetime.now().astimezone() - timedelta(seconds=1)
    ids = _seed(migrated_db, now)
    statements = _statements(ids, now)
    over: list[str] = []
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as default,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as forced,
    ):
        forced.execute("SET plan_cache_mode = force_generic_plan")
        # the measured read of the reported turn end finds exactly the turn end the measured case names
        matched = default.execute(store._TURN_END, statements["store._TURN_END"][1]).fetchall()
        assert len(matched) == 1, matched
        for name, statement in INSERTS.items():
            plan = _plan(forced, statement)
            assert not _SCANNED.search(plan), f"{name}\n{plan}"
        for name, (statement, params) in statements.items():
            plan = _plan(forced, statement)
            assert not _SCANNED.search(plan), f"{name}\n{plan}"
            for index in INDEXES.get(name, ()):
                assert index in plan, f"{name} does not name {index}\n{plan}"
            if name in CUSTOM:
                custom = "\n".join(row[0] for row in default.execute("EXPLAIN " + statement, params).fetchall())
                print(f"{name} custom plan\n{custom}")
                assert not _SCANNED.search(custom), f"{name}\n{custom}"
                for index in INDEXES[name]:
                    assert index in custom, f"{name} custom plan does not name {index}\n{custom}"
            by_default, answered = _timed(default, statement, params)
            by_force, forced_answered = _timed(forced, statement, params)
            assert answered == forced_answered, name
            if name == "notices._LISTED":
                assert answered == LISTED, answered
                assert any(index in plan for index in DEVICE_INDEXES), plan
            if name == "store._PENDING":
                assert answered == LISTED, answered  # each one's continuation is ordered and its turn has not begun
            if statement is store._HANDED_JOB:
                assert answered == 0, name  # the whole window was read, and none of its rows answers
                what = f"{name}, {ids['audits']} audit rows"
                measured_work("earlystop.handed_job", max(by_default + by_force) / 1000, what)
            if name == "store._UNDECIDED":
                assert UNDECIDED_COND in plan, plan
                assert answered == store.SCAN_PAGE_LIMIT, answered
                _one_page(default, statement, params, generic=False)
                _one_page(forced, statement, params, generic=True)
            print(
                f"{name}: ms max default {max(by_default):.1f}, forced generic {max(by_force):.1f}"
                f" (median {sorted(by_force)[EXECUTIONS // 2]:.1f})"
            )
            over += [f"{name} {value:.1f}" for value in by_default + by_force if value >= BOUND_MS]
    assert over == [], f"executions at or over {BOUND_MS} ms: {over}"
