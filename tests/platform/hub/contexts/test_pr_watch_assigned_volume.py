"""ADR-1191 sections 4 and 6 for the assignment of `GET /v1/device/pr-watch` (`agent_hub.contexts.watch._ASSIGNED`, and
`_ASSIGNED_ENDS` while the switch `rounds_from_hub` is on), at a volume shaped like production's on 2026-12-24.

Production measured `_ASSIGNED` alone at 111 to 152 ms in `EXPLAIN ANALYZE` (all 11 workgroups, one device; 5,810
links, about 150,000 rows of `hub.pr_involvement`): its plan was estimated at about 217,000 (above `jit_above_cost`
100,000, so PostgreSQL compiled it, about 48 ms) and read `HUB_OUTCOME` as two sequential scans of `hub.pr_involvement`
(the roles `resolved_conflicts`, and `created` and `adopted`, about 20 ms each). One condition over every link of the
workgroups made the planner estimate every per-link read for all of them; #2450 took the candidate links by their
outcome. Since #2703 the statement finds the links from the reading device (`watch._FOUND`) and reads the told session,
the waiting notice and the reader's row only for the links of its page, each by its key.

The seed (`SEED`, written by the superuser with `session_replication_role = replica`, so no trigger runs for it, as
`tests/platform/hub/attention/test_inputs_timing.py` writes its rows): one organization with 11 workgroups, 4,000 tasks
(every fifth open), per task two main sessions and three subagents (20,000 sessions; the newest main session of seven
tasks in ten on the measured device), 5,810 links (three in four merged, one in ten closed, the rest open; every tenth a
person's link), 150,000 rows of `hub.pr_involvement` (26 per link in every role, every ninth by an open task that
adopted the pull request; a third of the closed links' sessions resolved conflicts without creating the link), a watch
row for 19 of 20 links (half of the unmerged ones naming a pull request of 20 listed repositories that the hub's
records tie to the link's task, among 20,000 kept pull requests), an auto-merge state for every third link (every 97th
link pending: `merging`) and a notice for about half of the conflicts.

`test_the_assignment_answers_as_one_condition_over_every_link_did` compares both statements with the statement of
before (`_develop`, the one condition) on that seed: the same rows in the same order, for the measured device and
another one, a page of `ASSIGNED_MAX` and every link.

`test_the_plan_of_the_assignment_is_not_compiled_and_scans_no_large_table` reads the plan of each statement with JIT on,
as production runs: neither compiled (no `JIT`) nor scanning `hub.pr_involvement` or, per page, every kept pull request.
On this seed the plan of the statement of before does all three, so a smaller seed would prove less. Each statement
answers the whole page with the hub's defaults and with `plan_cache_mode = force_generic_plan`.

`test_the_assignment_beside_a_busy_thread_waits_for_the_interpreter_once` (marked `timing`: only a measuring run of the
response times runs it, ADR-3753) measures the statement on the hub's timer beside a thread that computes in Python,
received whole (`agent_hub.db.whole`) as the route reads it since #2703. In parts, psycopg's own way, each part of the
answer waits for the interpreter's lock again: 16 of 16 executions took 125.2 to 167.9 ms there on a test VM with 4
cores (test run tr-6cd57c934ba1).

`test_the_open_tasks_of_other_workgroups_cost_the_assignment_no_lookup` adds a workgroup the device does not serve,
with 5,000 open tasks of 25,000 (`OTHERS`): the same rows, no lookup of their sessions and no compiled plan. Without
`watch._MINE`'s workgroups the estimate passed `jit_above_cost` there.

`test_the_auto_fix_read_takes_the_open_and_running_orders_through_their_index` proves auto-fix's read of the same page
(#2497, `autofix.store._FIXING`: the orders of the page's watching tasks with their turns, one statement) on that seed
with the orders and session turns of `FIXES`. The test of the statements counts that read's on the same seed (two) and
those of the whole assignment with auto-fix on (five).

`test_the_scan_of_the_untold_audits_looks_up_each_link_in_a_generic_plan` reads the plan of the watch's scan of the
untold audits (`watch._LAST_AUDITED`) on rows of its own. It works on the database alone and takes no `switches`, so it
stands here and not in `test_pr_watch_bound.py`, whose mark `without_auto_fix` pytest refuses for such a test.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.autofix import pulls as autofix_pulls
from agent_hub.autofix import store as autofix_store
from agent_hub.contexts import watch as hub_watch
from agent_hub.contexts import watch_text
from agent_hub.crypto.ids import uuid7
from agent_hub.db.whole import whole_results
from agent_hub.features import AUTO_FIX_CONFLICTS, ROUNDS_FROM_HUB, Switches
from agent_hub.http import maximum
from agent_hub.http.timing import TimedConnection, TimedCursor
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_device_record_reads_load import busy
from tests.platform.hub.quiet import quiet

BOUND_MS = maximum.DEFAULT_MS
"""ADR-1191 section 1: every single execution."""
EXECUTIONS = 16
"""Executions of the measured statement on one connection."""
PLAN_MODES = ("auto", "force_generic_plan")
"""`plan_cache_mode`: the hub's default, a plan for the parameters of the execution, and the generic plan a prepared
statement can get from its sixth execution on."""
WORKGROUPS = 11
LINKS = 5_810
INVOLVEMENT = 150_000
SEEDED = (
    "hub.task",
    "hub.session",
    "hub.pr_link",
    "hub.pr_link_watch",
    "hub.pr_involvement",
    "hub.auto_merge_state",
    "hub.pr_link_notice",
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_task",
    "hub.core_pull_facts",
)
SEED = f"""
INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)
VALUES (md5('org')::uuid, false, md5('wg-0')::uuid, md5('user')::uuid, now(), 0, '');
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT md5('wg-' || w)::uuid, md5('org')::uuid, w = 0, w FROM generate_series(0, {WORKGROUPS - 1}) w;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, closed_at, created_at, state_at, last_activity_at,
  number, status_at, rank)
SELECT md5('task-' || n)::uuid, md5('org')::uuid, md5('wg-' || (n % {WORKGROUPS}))::uuid, md5('user')::uuid,
  CASE WHEN n % 5 = 0 THEN 'idle' ELSE 'closed' END, CASE WHEN n % 5 = 0 THEN 'inProgress' ELSE 'completed' END,
  CASE WHEN n % 5 = 0 THEN NULL ELSE timestamptz '2026-12-01' + make_interval(secs => n * 60 + 3600) END,
  timestamptz '2026-12-01' + make_interval(secs => n * 60), now(), now(), n + 1, now(), 'a'
FROM generate_series(0, 3999) n;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, agent_path, state,
  created_at, active_at)
SELECT md5('s-' || n || '-' || m)::uuid, md5('task-' || n)::uuid, md5('org')::uuid,
  md5('wg-' || (n % {WORKGROUPS}))::uuid, md5('user')::uuid,
  CASE WHEN m = 1 THEN md5('device-b')::uuid WHEN m = 2 AND n % 10 >= 7 THEN md5('device-b')::uuid
    ELSE md5('device-a')::uuid END,
  CASE WHEN m > 2 THEN md5('s-' || n || '-2')::uuid END, CASE WHEN m > 2 THEN 1 ELSE 0 END,
  CASE WHEN m > 2 THEN '1.' || (m - 2) END, CASE WHEN n % 5 = 0 AND m = 2 THEN 'idle' ELSE 'stopped' END,
  timestamptz '2026-12-01' + make_interval(secs => n * 60 + m * 600), now()
FROM generate_series(0, 3999) n, generate_series(1, 5) m;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, created_at, sealed, outcome, outcome_at,
  outcome_seen_at)
SELECT md5('wg-' || (k % 4000 % {WORKGROUPS}))::uuid, 1, rpad(md5('tag-' || k), 42, 'x') || 'A',
  md5('task-' || (k % 4000))::uuid, CASE WHEN k % 10 <> 9 THEN md5('s-' || (k % 4000) || '-1')::uuid END,
  CASE WHEN k % 10 = 9 THEN md5('user')::uuid END, timestamptz '2026-12-01' + make_interval(secs => k * 60),
  repeat('A', 379), o.outcome, CASE WHEN o.outcome IS NOT NULL THEN now() END,
  CASE WHEN o.outcome IS NOT NULL THEN now() END
FROM generate_series(0, {LINKS - 1}) k,
  LATERAL (SELECT CASE WHEN abs(hashtext('o' || k)) % 20 < 15 THEN 'merged'
    WHEN abs(hashtext('o' || k)) % 20 < 17 THEN 'closed' END AS outcome) o;
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, coordinated)
SELECT md5('repo-' || r)::uuid, md5('org')::uuid, 'example/repo-' || r, now(), 'ok', 60, true
FROM generate_series(0, 19) r;
INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, conflict_since, conflict_at, checked_at,
  polled_at, repo_id, number)
SELECT l.wg_id, l.epoch, l.tag, s.state, CASE WHEN s.state = 'conflict' THEN repeat('B', 42) || 'A' END,
  CASE WHEN s.state = 'conflict' THEN now() END, CASE WHEN s.state = 'conflict' THEN now() END,
  timestamptz '2026-12-20' + make_interval(secs => abs(hashtext('p' || k)) % 100000),
  timestamptz '2026-12-20' + make_interval(secs => abs(hashtext('p' || k)) % 100000),
  CASE WHEN s.state <> 'merged' AND k % 2 = 0 THEN md5('repo-' || (k % 20))::uuid END,
  CASE WHEN s.state <> 'merged' AND k % 2 = 0 THEN k + 1 END
FROM generate_series(0, {LINKS - 1}) k
JOIN hub.pr_link l ON l.tag = rpad(md5('tag-' || k), 42, 'x') || 'A',
  LATERAL (SELECT CASE WHEN l.outcome IS NOT NULL THEN l.outcome WHEN abs(hashtext('w' || k)) % 10 < 6 THEN 'clean'
    WHEN abs(hashtext('w' || k)) % 10 < 8 THEN 'conflict' ELSE 'checking' END AS state) s
WHERE k % 20 <> 7;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by, mergeable, mergeable_head_sha,
  mergeable_base_sha, mergeable_current)
SELECT md5('cp-' || p)::uuid, md5('org')::uuid, md5('repo-' || (p % 20))::uuid, p + 1, 't', 'a', false, 'open',
  'develop', 'b' || p, substr(md5('h' || p) || md5('h' || p), 1, 40), now(), now(), 'waiting', true, false, false,
  now(), 'read', 'clean', substr(md5('h' || p) || md5('h' || p), 1, 40), substr(md5('b') || md5('b'), 1, 40), true
FROM generate_series(0, 19999) p;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT repo_id, number, org_id, head_sha, base, jsonb_build_object('wording', number % 3 <> 0, 'summary_both', true,
  'text_check', 'summary-links',
  'open', true, 'migration_files', (SELECT jsonb_agg(md5(number || '-' || i)) FROM generate_series(1, 120) i)), true,
  now(), now()
FROM hub.core_pull;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT md5('cpt-' || w.number)::uuid, md5('org')::uuid, w.repo_id, w.number, l.task_id, 'title', now()
FROM hub.pr_link_watch w JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag
WHERE w.repo_id IS NOT NULL;
INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, user_id, role, sealed, at, created_at)
SELECT md5('inv-' || v)::uuid, l.wg_id, 1, l.tag, r.task_id, r.session_id, r.user_id, r.role, repeat('A', 379),
  l.created_at + make_interval(mins => kj.j), l.created_at + make_interval(mins => kj.j)
FROM generate_series(0, {INVOLVEMENT - 1}) v,
  LATERAL (SELECT v % {LINKS} AS k, v / {LINKS} AS j) kj
JOIN hub.pr_link l ON l.tag = rpad(md5('tag-' || kj.k), 42, 'x') || 'A',
  LATERAL (SELECT kj.k % 4000 AS tn, ((kj.k % 4000) / 5 + 1) * 5 % 4000 AS other) t,
  LATERAL (SELECT
    CASE WHEN kj.j = 0 AND l.session_id IS NULL THEN 'asked'
      WHEN kj.j = 0 AND l.outcome = 'closed' AND kj.k % 3 = 0 THEN 'resolved_conflicts'
      WHEN kj.j = 0 THEN 'created'
      WHEN kj.j % 9 = 4 THEN CASE WHEN kj.j = 4 THEN 'adopted' ELSE 'pushed' END
      ELSE (ARRAY['pushed', 'commented', 'read', 'reviewed', 'updated', 'rebased', 'merged',
        'resolved_conflicts'])[kj.j % 8 + 1] END AS role,
    CASE WHEN kj.j % 9 = 4 THEN md5('task-' || t.other)::uuid ELSE l.task_id END AS task_id) rt,
  LATERAL (SELECT rt.role, rt.task_id,
    CASE WHEN rt.role = 'asked' THEN NULL WHEN kj.j % 9 = 4 THEN md5('s-' || t.other || '-2')::uuid
      ELSE md5('s-' || t.tn || '-1')::uuid END AS session_id,
    CASE WHEN rt.role = 'asked' THEN md5('user')::uuid END AS user_id) r;
INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, attempt, head_key, facts_key, refusals, updated_at)
SELECT l.wg_id, 1, l.tag, CASE WHEN k % 97 = 0 THEN 'merging' ELSE 'waiting' END,
  CASE WHEN k % 97 = 0 THEN NULL ELSE 'checks' END, CASE WHEN k % 97 = 0 THEN md5('att-' || k)::uuid END,
  CASE WHEN k % 97 = 0 THEN repeat('C', 42) || 'A' END, CASE WHEN k % 97 = 0 THEN repeat('C', 42) || 'A' END, 0, now()
FROM generate_series(0, {LINKS - 1}) k JOIN hub.pr_link l ON l.tag = rpad(md5('tag-' || k), 42, 'x') || 'A'
WHERE k % 3 = 0 OR k % 97 = 0;
INSERT INTO hub.pr_link_notice (wg_id, epoch, tag, task_id, conflict_key, sealed, created_at)
SELECT w.wg_id, w.epoch, w.tag, l.task_id, w.conflict_key, 'A', now()
FROM hub.pr_link_watch w JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag
WHERE w.state = 'conflict' AND hashtext(w.tag) % 2 = 0
"""
"""The volume of the module docstring; `md5(...)::uuid` names every row, so each part finds the others."""


def _develop(columns: str, join: str = "") -> str:
    """The assignment of before: one condition over every link of the read's workgroups, with `HUB_OUTCOME` and the
    pending auto-merge outcome read as conditions (positional parameters: workgroups, device, limit)."""
    task = hub_watch.WATCHING_TASK
    return (
        f"SELECT l.wg_id, l.epoch, l.tag, COALESCE(i.sealed, l.sealed), {task},"
        " CASE WHEN i.task_id IS NULL THEN l.session_id ELSE i.session_id END,"
        " CASE WHEN i.task_id IS NULL THEN l.linked_by ELSE i.user_id END, n.id, n.state,"
        f" w.state, {hub_watch._TOLD}, w.checked_at, w.conflict_key, {hub_watch._CONFLICT_AT}, {hub_watch._OPEN},"
        " EXISTS (SELECT 1 FROM hub.pr_link_notice p WHERE p.wg_id = l.wg_id AND p.epoch = l.epoch AND p.tag = l.tag"
        f" AND p.task_id = {task}), {columns} FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
        f"{hub_watch.WATCHER} JOIN LATERAL ({hub_watch.NEWEST_MAIN.format(task=task)}) n ON true"
        " LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
        f" LEFT JOIN hub.session ts ON ts.id = w.told_session_id{hub_watch.PULL_STATE}{join}"
        " WHERE l.wg_id = ANY(%s) AND l.sealed IS NOT NULL"
        f" AND (({hub_watch.WATCHED_OPEN} AND (l.outcome IS NULL OR (l.outcome = 'closed' AND"
        f" {hub_watch.HUB_OUTCOME})) AND w.state IS DISTINCT FROM 'merged') OR {hub_watch._PENDING})"
        " AND n.device_id = %s ORDER BY w.polled_at ASC NULLS FIRST, l.created_at DESC, l.epoch DESC,"
        ' l.tag COLLATE "C" DESC LIMIT %s'
    )


STATEMENTS = {
    "_ASSIGNED": (hub_watch._ASSIGNED, _develop(hub_watch.PULL_COLUMNS)),
    "_ASSIGNED_ENDS": (
        hub_watch._ASSIGNED_ENDS,
        _develop(f"{hub_watch.PULL_COLUMNS}, {hub_watch.END_COLUMNS}, {watch_text.COLUMNS}", watch_text.JOIN),
    ),
}
"""Each assignment statement with the statement of before of the same columns."""


@pytest.fixture
def seeded(migrated_db: HubDatabase) -> tuple[list[UUID], UUID, UUID]:
    """`SEED` as marked fixture setup (`tests/platform/hub/statement_budget.py`), then the seed's vacuum, analyze and
    checkpoint (`quiet`): the workgroups, the measured device and the other device."""
    with statement_budget.fixture_setup("seeded"):
        with migrated_db.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            for statement in SEED.split(";"):
                admin.execute(statement)
        with migrated_db.admin() as admin:
            wgs = [row[0] for row in admin.execute("SELECT id FROM hub.wg ORDER BY created_seq").fetchall()]
            found = admin.execute("SELECT md5('device-a')::uuid, md5('device-b')::uuid").fetchone()
            assert found is not None
            counts = admin.execute(
                "SELECT (SELECT count(*) FROM hub.pr_link), (SELECT count(*) FROM hub.pr_involvement)"
            ).fetchone()
    assert counts == (LINKS, INVOLVEMENT), counts
    quiet(migrated_db, *SEEDED)
    return wgs, found[0], found[1]


FIXES = """
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)
SELECT s.id, q, CASE WHEN q % 2 = 1 THEN 'working' ELSE 'idle' END, CASE WHEN q % 2 = 1 THEN 'platform_prompt' END,
  timestamptz '2026-12-23 09:00' + make_interval(mins => q), timestamptz '2026-12-23 09:00' + make_interval(mins => q)
FROM hub.session s, generate_series(1, 20) q;
INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, session_id, ordered_at,
  handed_at, taken_at)
SELECT md5('fix-' || n)::uuid, md5('cp-' || n)::uuid, md5('org')::uuid, md5('task-' || n)::uuid,
  substr(md5('h' || n) || md5('h' || n), 1, 40), substr(md5('b') || md5('b'), 1, 40), 'develop', 'taken',
  md5('s-' || n || '-2')::uuid, timestamptz '2026-12-23 08:00',
  CASE WHEN n % 30 = 0 THEN timestamptz '2026-12-23 09:21' ELSE timestamptz '2026-12-23 09:05' END,
  timestamptz '2026-12-23 09:06'
FROM generate_series(0, 3999) n WHERE n % 15 = 0;
INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, session_id, ordered_at)
SELECT md5('fix-o-' || n)::uuid, md5('cp-' || (n + 1))::uuid, md5('org')::uuid, md5('task-' || n)::uuid,
  substr(md5('h' || n) || md5('h' || n), 1, 40), substr(md5('c') || md5('c'), 1, 40), 'develop', 'ordered',
  md5('s-' || n || '-2')::uuid, timestamptz '2026-12-23 08:00'
FROM generate_series(0, 3999) n WHERE n % 25 = 0;
INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, session_id, ordered_at,
  handed_at, taken_at, settled_at)
SELECT md5('fix-s-' || n)::uuid, md5('cp-' || (n + 2))::uuid, md5('org')::uuid, md5('task-' || (n % 4000))::uuid,
  substr(md5('h' || n) || md5('h' || n), 1, 40), substr(md5('d' || n) || md5('d'), 1, 40), 'develop', 'taken',
  md5('s-' || (n % 4000) || '-2')::uuid, timestamptz '2026-12-22 08:00', timestamptz '2026-12-22 08:01',
  timestamptz '2026-12-22 08:02', timestamptz '2026-12-22 09:00'
FROM generate_series(0, 1999) n
"""
"""The auto-fix orders on top of `SEED` (`autofix.store._FIXING`): 20 transitions per session (400,000 rows, a platform
turn every other one); a taken order for every 15th task, its turn still running (handed after its session's last
platform turn) for every 30th and ended but not settled for the others; an `ordered` one for every 25th; and 2,000
settled orders the read never reads (`pr_fix_task_unsettled`)."""


def _parameters(wgs: list[UUID], device: UUID, limit: int) -> dict[str, Any]:
    return {"wgs": wgs, "device": device, "max": limit}


def test_the_assignment_answers_as_one_condition_over_every_link_did(
    migrated_db: HubDatabase, seeded: tuple[list[UUID], UUID, UUID]
) -> None:
    wgs, measured, other = seeded
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        for name, (statement, before) in STATEMENTS.items():
            for device in (measured, other):
                for limit in (hub_watch.ASSIGNED_MAX, LINKS):
                    found = connection.execute(statement, _parameters(wgs, device, limit)).fetchall()
                    expected = connection.execute(before, (wgs, device, limit)).fetchall()
                    assert found == expected, (name, device, limit, len(found), len(expected))
        # the seed reaches every part of the condition: links without an outcome, closed links the hub settles,
        # merged links whose auto-merge outcome is pending, and links of closed tasks an open task adopted
        rows = connection.execute(hub_watch._ASSIGNED, _parameters(wgs, measured, LINKS)).fetchall()
        kinds = connection.execute(
            "SELECT l.outcome, l.task_id FROM hub.pr_link l JOIN unnest(%s::uuid[], %s::int[], %s::text[]) k(wg, epoch,"
            " tag) ON l.wg_id = k.wg AND l.epoch = k.epoch AND l.tag = k.tag",
            ([row[0] for row in rows], [row[1] for row in rows], [row[2] for row in rows]),
        ).fetchall()
    assert len(rows) > hub_watch.ASSIGNED_MAX
    assert {outcome for outcome, _task in kinds} == {None, "closed", "merged"}
    adopted = {row[4] for row in rows} - {task for _outcome, task in kinds}
    assert adopted, "an adopted link is watched for the open task"


def _plan(connection: psycopg.Connection[Any], statement: str, parameters: Any) -> str:
    rows = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {statement}", parameters).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def test_the_plan_of_the_assignment_is_not_compiled_and_scans_no_large_table(
    migrated_db: HubDatabase, seeded: tuple[list[UUID], UUID, UUID]
) -> None:
    wgs, measured, _other = seeded
    parameters = _parameters(wgs, measured, hub_watch.ASSIGNED_MAX)
    for name, (statement, _before) in STATEMENTS.items():
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
            connection.execute("SET jit = on")  # production's setting; the plan must not need it either way
            plan = _plan(connection, statement, parameters)
            print(f"\n{name}:\n{plan}")
            assert "JIT:" not in plan, plan
            assert "Seq Scan on pr_involvement" not in plan, plan
            assert "Seq Scan on core_pull " not in plan, plan
            for mode in PLAN_MODES:
                connection.execute(f"SET plan_cache_mode = {mode}")
                rows = connection.execute(statement, parameters, prepare=True).fetchall()
                assert len(rows) == hub_watch.ASSIGNED_MAX, (name, mode)


@pytest.mark.timing
def test_the_assignment_beside_a_busy_thread_waits_for_the_interpreter_once(
    migrated_db: HubDatabase, seeded: tuple[list[UUID], UUID, UUID]
) -> None:
    """The overruns after #2450 and #2497 (#2703): production's timer read up to 442.6 ms for a statement the server
    answers in under 20 ms, because every part of its answer waited for the busy interpreter. Received whole, every
    single execution stays below the maximum beside the busy thread and answers the rows of a plain connection."""
    wgs, measured, _other = seeded
    parameters = _parameters(wgs, measured, hub_watch.ASSIGNED_MAX)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as plain:
        expected = plain.execute(hub_watch._ASSIGNED_ENDS, parameters).fetchall()
    took: list[float] = []
    with TimedConnection.connect(migrated_db.writer_url, cursor_factory=TimedCursor) as connection:
        connection.autocommit = True
        with whole_results(connection), busy(1):
            for _ in range(EXECUTIONS):
                started = time.perf_counter()
                cursor = connection.execute(hub_watch._ASSIGNED_ENDS, parameters)
                took.append((time.perf_counter() - started) * 1000)
                rows = cursor.fetchall()
    print("ms per execution beside a busy thread, received whole:", [round(value, 1) for value in took])
    assert rows == expected
    assert len(rows) == hub_watch.ASSIGNED_MAX
    assert max(took) < BOUND_MS, took


FOREIGN = 5_000
"""Open tasks of a workgroup the measured device does not serve, among five times as many tasks of it (`SEED`'s share
of open tasks), with one main session each."""
OTHERS = f"""
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
VALUES (md5('wg-other')::uuid, md5('org')::uuid, false, {WORKGROUPS});
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, closed_at, created_at, state_at, last_activity_at,
  number, status_at, rank)
SELECT md5('foreign-' || n)::uuid, md5('org')::uuid, md5('wg-other')::uuid, md5('user')::uuid,
  CASE WHEN n % 5 = 0 THEN 'idle' ELSE 'closed' END, CASE WHEN n % 5 = 0 THEN 'inProgress' ELSE 'completed' END,
  CASE WHEN n % 5 = 0 THEN NULL ELSE timestamptz '2026-12-01' + make_interval(secs => n + 3600) END,
  timestamptz '2026-12-01' + make_interval(secs => n), now(), now(), 100000 + n, now(), 'a'
FROM generate_series(1, {FOREIGN * 5}) n;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, active_at)
SELECT md5('foreign-s-' || n)::uuid, md5('foreign-' || n)::uuid, md5('org')::uuid, md5('wg-other')::uuid,
  md5('user')::uuid, md5('device-b')::uuid, 0, CASE WHEN n % 5 = 0 THEN 'idle' ELSE 'stopped' END,
  timestamptz '2026-12-01' + make_interval(secs => n), now()
FROM generate_series(1, {FOREIGN * 5}) n
"""


def _buffers(plan: str) -> int:
    """The shared buffers the whole statement touched: the first `Buffers` line of the plan, that of its top node."""
    line = next(line for line in plan.splitlines() if "Buffers: shared" in line)
    return sum(int(part.partition("=")[2]) for part in line.split() if part.startswith(("hit=", "read=")))


def test_the_open_tasks_of_other_workgroups_cost_the_assignment_no_lookup(
    migrated_db: HubDatabase, seeded: tuple[list[UUID], UUID, UUID]
) -> None:
    """`watch._MINE` reads the open tasks of the read's workgroups only (#2703): with `FOREIGN` open tasks more in a
    workgroup the device does not serve, the statement answers the same rows, looks up no main session of theirs (each
    lookup touches at least one buffer) and its plan is not compiled."""
    wgs, measured, _other = seeded
    parameters = _parameters(wgs, measured, hub_watch.ASSIGNED_MAX)
    statement = hub_watch._ASSIGNED_ENDS
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        expected = connection.execute(statement, parameters).fetchall()
        before = _buffers(_plan(connection, statement, parameters))
    with statement_budget.fixture_setup("others"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for part in OTHERS.split(";"):
            admin.execute(part)
    quiet(migrated_db, "hub.task", "hub.session")
    with TimedConnection.connect(migrated_db.writer_url, cursor_factory=TimedCursor) as timed:
        timed.autocommit = True
        timed.execute("SET jit = on")
        with whole_results(timed):  # as the route reads it: never prepared, so every execution has a plan of its own
            plan = _plan(timed, statement, parameters)
            assert timed.execute(statement, parameters).fetchall() == expected
    touched = _buffers(plan)
    print(f"\nbuffers: {before} before, {touched} with {FOREIGN} open tasks of another workgroup")
    assert "JIT:" not in plan, plan
    assert touched - before < FOREIGN, plan


@pytest.fixture
def fixed(migrated_db: HubDatabase, seeded: tuple[list[UUID], UUID, UUID]) -> tuple[list[UUID], UUID, UUID]:
    """`FIXES` on `seeded`, as marked fixture setup, then its vacuum, analyze and checkpoint (`quiet`)."""
    with statement_budget.fixture_setup("fixed"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in FIXES.split(";"):
            admin.execute(statement)
    quiet(migrated_db, "hub.session_transition", "hub.pr_fix")
    return seeded


def test_the_auto_fix_read_takes_the_open_and_running_orders_through_their_index(
    migrated_db: HubDatabase, fixed: tuple[list[UUID], UUID, UUID]
) -> None:
    """The auto-fix read of every pr-watch read (`autofix.store._FIXING`, #2497) for the watching tasks of the measured
    device's page of `ASSIGNED_MAX` links, with `FIXES` on the seed: one statement whatever the number of links and
    orders, which reads the orders through `pr_fix_task_unsettled` and the turns through the transitions' primary key.
    With the hub's defaults and with `force_generic_plan` it answers the open and the running orders, never an ended
    one."""
    wgs, measured, _other = fixed
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        rows = connection.execute(
            hub_watch._ASSIGNED_ENDS, _parameters(wgs, measured, hub_watch.ASSIGNED_MAX)
        ).fetchall()
        tasks = sorted({cast(UUID, row[4]) for row in rows})
        parameters = {**autofix_store._TURN_PARAMETERS, "tasks": tasks}
        connection.execute("SET jit = on")
        plan = _plan(connection, autofix_store._FIXING, parameters)
        print(f"\n_FIXING:\n{plan}")
        assert "pr_fix_task_unsettled" in plan, plan
        assert "Seq Scan on session_transition" not in plan, plan
        answers: dict[str, list[Any]] = {}
        for mode in PLAN_MODES:
            connection.execute(f"SET plan_cache_mode = {mode}")
            answers[mode] = connection.execute(autofix_store._FIXING, parameters, prepare=True).fetchall()
        # the unsettled orders of the page's tasks by branch (`FIXES`): open, taken with the turn running (handed
        # after the session's last transition, so no turn of it began), taken with the turn ended; compared with the
        # seeded transitions, not with a time literal of this connection's time zone
        branches: dict[str, set[tuple[UUID, UUID]]] = {"open": set(), "running": set(), "ended": set()}
        for task, pull, branch in connection.execute(
            "SELECT f.task_id, f.pull_id, CASE WHEN f.state = 'ordered' THEN 'open' WHEN f.handed_at >"
            " (SELECT max(e.at) FROM hub.session_transition e WHERE e.session_id = f.session_id) THEN 'running'"
            " ELSE 'ended' END FROM hub.pr_fix f WHERE f.task_id = ANY(%s) AND f.settled_at IS NULL",
            (tasks,),
        ).fetchall():
            branches[branch].add((cast(UUID, task), cast(UUID, pull)))
    # the seed reaches every branch of the read for some of the page's tasks: the open and the running orders are
    # read, the ended ones are not
    print("orders of the page by branch:", {branch: len(found_) for branch, found_ in branches.items()})
    assert all(branches.values()), branches
    for mode, found in answers.items():
        assert set(found) == branches["open"] | branches["running"], mode
        assert not set(found) & branches["ended"], mode
        assert {task for task, _pull in found} < set(tasks), mode


class Counting:
    """A connection that counts the statements sent through it (`execute`), for the reads under test."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        self.statements.append(str(query)[:60])
        return self.connection.execute(query, params, **options)


class Assigned:
    """The device view of the measured device for `watch.assigned`: assigned to every workgroup of the seed."""

    def __init__(self, wgs: list[UUID]) -> None:
        self.wgs = wgs

    def assigned(self) -> list[tuple[str, str]]:
        return [("org", str(wg)) for wg in self.wgs]


def test_the_auto_fix_read_and_the_whole_assignment_run_a_fixed_few_statements(
    migrated_db: HubDatabase, fixed: tuple[list[UUID], UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statements #2497 names, on the seed with `FIXES`: auto-fix's read of a page of `ASSIGNED_MAX` links
    (`autofix.store.fixing`) is two - the orders with their turns (`_FIXING`) and their pull requests - and the whole
    assignment of `GET /v1/device/pr-watch` with auto-fix on (`watch.assigned`) is six: the links, their auto-merge
    state with the setting before it (`automerge.store.NO_JIT`), those two and the notices (a device outside the core
    organization reads no core repositories)."""
    wgs, measured, _other = fixed
    monkeypatch.setitem(autofix_pulls._state, "bound", autofix_pulls._DEFAULT)  # ADR-1137's tables, as the hub binds
    switches = Switches("test", frozenset({AUTO_FIX_CONFLICTS, ROUNDS_FROM_HUB}))
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        rows = connection.execute(
            hub_watch._ASSIGNED_ENDS, _parameters(wgs, measured, hub_watch.ASSIGNED_MAX)
        ).fetchall()
        watched = {(cast(UUID, row[0]), row[1], row[2]): cast(UUID, row[4]) for row in rows}
        counting = Counting(connection)
        named = autofix_store.fixing(cast(Any, counting), watched)
        assert len(counting.statements) == 2, counting.statements
        assert any(named.values()), "the seed's orders name pull requests of the page"
        counting = Counting(connection)
        answer = hub_watch.assigned(
            cast(Any, counting), cast(Any, Assigned(wgs)), measured, now=datetime.now(UTC), switches=switches
        )
        assert len(counting.statements) == 6, counting.statements
        assert connection.execute("SHOW jit").fetchone() == ("off",)  # also without a transaction around the read
    assert len(answer["items"]) == hub_watch.ASSIGNED_MAX
    assert all("auto_fix" in item for item in answer["items"])
    assert answer["core_repos"] == []


SCANNED, AUDITS = 200, 6
"""The links of the scan below and the untold audits of each. Of its `EXECUTIONS` on one connection the first five are
planned for their values, from the sixth the statement is prepared on the server, which may then keep one plan."""
AUDITED = f"""
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT s.base + row_number() OVER (), date_trunc('milliseconds', now() - make_interval(mins => k)), 'hub',
  '{hub_watch.AUDIT}', 'ok', %(org)s::uuid, l.task_id, 'pr_link', l.tag,
  jsonb_build_object('epoch', 1 + k %% 2, 'event', '{hub_watch.UNTOLD_EVENT}', 'reason', 'r' || k),
  md5(l.tag || 'p' || k) || md5(l.tag || 'q' || k), md5(l.tag || 'h' || k) || md5(l.tag || 'j' || k)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s,
  unnest(%(tasks)s::uuid[], %(tags)s::text[]) AS l(task_id, tag) CROSS JOIN generate_series(1, {AUDITS}) k
"""
"""`AUDITS` untold audits of each pair as `untold_link` writes them, each with an epoch and a reason of its own, after
the chain's newest row (after 1 in an empty chain: only the row 1 goes without `prev_hash`)."""


def test_the_scan_of_the_untold_audits_looks_up_each_link_in_a_generic_plan(migrated_db: HubDatabase) -> None:
    """`watch._LAST_AUDITED` (ADR-1191, Review 2 of #1725): also once the server keeps one generic plan for the
    prepared statement it looks up each pair of task and link in the partial index `audit_untold`. Its earlier shape,
    `task_id = ANY(...) AND target_id = ANY(...)`, left the links to a filter compared element by element there. Every
    execution answers every link's newest audit per epoch and reason."""
    links = sorted((str(uuid7()), f"untold-plan-{index:05d}") for index in range(SCANNED))
    tasks, tags = [task for task, _tag in links], [tag for _task, tag in links]
    with migrated_db.admin() as admin:
        admin.execute(AUDITED, {"org": uuid7(), "tasks": tasks, "tags": tags})
        admin.execute("VACUUM ANALYZE hub.audit")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        for _ in range(EXECUTIONS):
            assert len(connection.execute(hub_watch._LAST_AUDITED, (tasks, tags)).fetchall()) == SCANNED * AUDITS
        # the connection prepared nothing but the statement: exactly one row
        [(custom, generic)] = connection.execute(
            "SELECT custom_plans, generic_plans FROM pg_catalog.pg_prepared_statements"
        ).fetchall()
        numbered = hub_watch._LAST_AUDITED.replace("%s::uuid[]", "$1::uuid[]").replace("%s::text[]", "$2::text[]")
        plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN (GENERIC_PLAN) {numbered}").fetchall())
    assert generic > 0, f"the server kept no generic plan ({custom} custom plans)"
    assert "audit_untold" in plan, plan
    assert "Index Cond: ((task_id = l.task_id) AND (target_id = l.target_id))" in plan, plan
    assert "ANY" not in plan, plan
