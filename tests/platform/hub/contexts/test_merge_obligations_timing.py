"""ADR-1191 section 6 (owner rule of 2026-12-14, "ein api call bei agent hub darf nie länger brauchen als 100ms"): the
two hub calls ADR-1153 adds to or changes answer every single request within 100 ms at a volume like production's.

- `POST /v1/device/pr-outcomes` (`agent_hub.tasks.completion.report` with `agent_hub.tasks.obligations`): a page of
  `MAX_ITEMS` (50) merged items of `REPORT_TASKS` tasks, each with its review facts, under the task locks - the first
  report of a page (it records each merge, opens the obligations and keeps the facts) and the same page again (the
  device asks again for a task that stays open). Each page reports every pull request of its tasks, so each task is
  judged to the end of the rule (its obligations, `obligations.holds`).
- `GET /v1/workgroups/{wg}/pr-links` (`agent_hub.contexts.store.list_links` with `obligations.views`): every page of
  the whole list and every page of `?state=obligation` (the rows the job `contexts.link_states` stored).
- `POST /v1/device/pr-outcomes` whose tasks complete: a page of `MAX_ITEMS` merged items over 5, 25 and 50 tasks
  (`COMPLETING`), with and without `reviews`, each of which the system books as completed - its close, the stop of its
  session, their transitions, frames, signals and audit rows (`completion.complete_all`) - in a workgroup with the
  history of `VOLUME_TASKS` further tasks (`VOLUME`: 200,000 sessions, 1,000,000 session transitions, operations,
  events and audit rows, every task's transitions and attention record) and each completing task's own history
  (`OWN`).
- `POST /v1/device/pr-outcomes` for merges the hub booked from the watch, reported at the stored time without read
  review facts: a page of `MAX_ITEMS` items of open or of closed tasks, each kept once (`obligations.confirmed`).
- `POST /v1/device/pr-outcomes` for links the hub booked from its own state (ADR-1316 P8, second slice): a page of
  `MAX_ITEMS` merged items each of whose links has the hub's booking, counted per day instead of written.

The volume is that of the largest workgroup with every merge of it owing something (the worst case of ADR-1153):
`LINKS` links of `TASKS` tasks, an obligation for every merged link (`OPEN_EVERY`: one in fifteen still open, the
others met with four steps), a third of them opened from a core pull request and attached (`linked`), the review facts
of every merged link, 50,000 core pull requests of 50 core repositories, and `NOISE` obligations of other workgroups.

Each request is measured on its own, from the client's call to its answer through the hub app (signature and rights,
the worker thread, every statement, the JSON answer; the client's contract check is left out, it is no part of the
hub), and every single one must hold the bound - no percentile and no second round (ADR-1191 section 2). The
statements are inside that time, so none of them exceeds it either. The first two tests send one warm-up first, which
is not measured and whose answer they check: the first page of a report, one read of each list. The two completing
tests send one page of 50 tasks first and hold it to the bound like every other page (ADR-1191 binds every single
request, the first call of a process included); every request is measured exactly once. Every connection is warmed
before the first request, as the served hub warms its own before it serves (`warm`). The seeded tables are
quieted before the first request
(`tests/platform/hub/quiet.py`, CONTRIBUTING): without it the server's checkpoints and autovacuum of the millions of
seeded rows fell into the measured pages (develop ad2afe52 on 4 cores: among pages of 45 to 92 ms, one took 197 ms).
Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.contexts import jobs
from agent_hub.db.pool import configure_warm
from agent_hub.http import timing
from agent_hub.tasks import completion
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, link_pass
from tests.platform.hub.quiet import quiet
from tests.platform.hub.resting_sessions import REPORTED

BOUND_MS = 100.0
LINKS = 6000
"""The links the workgroup ever had (as `test_pr_links_timing`)."""
TASKS = 2000
OPEN_EVERY = 15
"""One obligation in `OPEN_EVERY` is open; the others are met."""
LINKED_EVERY = 3
"""One obligation in `LINKED_EVERY` was opened from a core pull request and has its link attached (`linked`)."""
NOISE = 20000
"""Obligations of other workgroups, each with four steps and its review facts."""
REPOS, PULLS = 50, 1000
REPORT_TASKS = 25
BATCHES = 8
"""First reports per round, each of `MAX_ITEMS` new links."""
AGAIN = 30
"""Repeated reports of the same page per round."""
LIMIT = 200
PAGE_RUNS = 3
"""Reads of the whole list per round."""
MERGED_AT = "2026-11-30T09:15:00.000Z"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
FACTS = (("ok", "missing"), ("ok", "defects"), ("ok", "clean"), ("stale", "missing"), ("missing", "missing"))
"""The review facts of the items of a report, in turn: every kind of open obligation, and a clean merge."""

SEED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {V7}, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, 'idle', now(), now(), now() FROM generate_series(1, {TASKS});
CREATE TEMP TABLE seeded_task AS SELECT id, row_number() OVER (ORDER BY id) AS n FROM hub.task
  WHERE wg_id = %(wg)s::uuid AND id <> ALL(%(own)s::uuid[]);
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at, outcome_seen_at)
SELECT %(wg)s::uuid, 1, substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'w', t.id, {V7},
  now() - make_interval(secs => i), CASE WHEN i %% 2 = 0 THEN 'merged' WHEN i %% 4 = 1 THEN 'closed' END,
  CASE WHEN i %% 4 <> 3 THEN now() END, CASE WHEN i %% 4 <> 3 THEN now() END
FROM generate_series(1, {LINKS}) i JOIN seeded_task t ON t.n = 1 + i %% {TASKS};
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues, reader, reconcile_seconds)
SELECT {V7}, %(org)s::uuid, 'dfxswiss/repo-' || r, now(), now(), 0, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at, written_by,
  merged_at)
SELECT {V7}, %(org)s::uuid, r.id, n, 'Pull ' || n, 'author', false, ARRAY['label'], 'merged', 'develop',
  'feature-' || n, repeat('b', 40), now(), now(), 'clean', repeat('b', 40), 'success', 'waiting', true, false, false,
  now(), 'reconcile', now()
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n WHERE r.org_id = %(org)s::uuid;
CREATE TEMP TABLE seeded_merge AS SELECT l.epoch, l.tag, l.task_id, row_number() OVER (ORDER BY l.tag) AS n
  FROM hub.pr_link l WHERE l.wg_id = %(wg)s::uuid AND l.outcome = 'merged' AND l.tag LIKE '%%w';
CREATE TEMP TABLE seeded_obligation AS SELECT {V7} AS id, m.*,
  (SELECT r.id FROM hub.core_repo r WHERE r.org_id = %(org)s::uuid ORDER BY r.full_name OFFSET m.n %% {REPOS} LIMIT 1)
    AS repo_id FROM seeded_merge m;
INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, repo_id, number, opened_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, task_id, CASE WHEN n %% {LINKED_EVERY} <> 0 THEN epoch END,
  CASE WHEN n %% {LINKED_EVERY} <> 0 THEN tag END, CASE WHEN n %% {LINKED_EVERY} = 0 THEN repo_id END,
  CASE WHEN n %% {LINKED_EVERY} = 0 THEN 1 + n END, now() - make_interval(secs => n)
FROM seeded_obligation;
INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2, epoch, tag)
SELECT id, 1, now(), 'facts', 'device', 'ok', 'missing', NULL, NULL FROM seeded_obligation
UNION ALL SELECT id, 2, now(), 'linked', NULL, NULL, NULL, epoch, tag FROM seeded_obligation
  WHERE n %% {LINKED_EVERY} = 0
UNION ALL SELECT id, 3, now(), 'instructed', NULL, NULL, NULL, NULL, NULL FROM seeded_obligation
  WHERE n %% {OPEN_EVERY} <> 0
UNION ALL SELECT id, 4, now(), 'facts', 'device', 'ok', 'clean', NULL, NULL FROM seeded_obligation
  WHERE n %% {OPEN_EVERY} <> 0
UNION ALL SELECT id, 5, now(), 'met', NULL, NULL, NULL, NULL, NULL FROM seeded_obligation WHERE n %% {OPEN_EVERY} <> 0;
INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2)
SELECT %(wg)s::uuid, epoch, tag, 1, now(), 'ok', 'missing' FROM seeded_merge
UNION ALL SELECT %(wg)s::uuid, epoch, tag, 2, now(), 'ok', 'clean' FROM seeded_merge WHERE n %% {OPEN_EVERY} <> 0;
CREATE TEMP TABLE seeded_noise AS SELECT {V7} AS id, {V7} AS wg_id, i FROM generate_series(1, {NOISE}) i;
INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, opened_at)
SELECT id, {V7}, wg_id, {V7}, 1, substr(md5(i::text), 1, 42) || 'w', now() FROM seeded_noise;
INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2)
SELECT id, s, now(), (ARRAY['facts', 'instructed', 'facts', 'met'])[s], CASE WHEN s IN (1, 3) THEN 'device' END,
  CASE WHEN s IN (1, 3) THEN 'ok' END, CASE s WHEN 1 THEN 'missing' WHEN 3 THEN 'clean' END
FROM seeded_noise CROSS JOIN generate_series(1, 4) s;
INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2)
SELECT wg_id, 1, substr(md5(i::text), 1, 42) || 'w', 1, now(), 'ok', 'clean' FROM seeded_noise;
ANALYZE hub.task, hub.pr_link, hub.core_repo, hub.core_pull, hub.merge_obligation, hub.merge_obligation_step,
  hub.merge_obligation_open, hub.merge_review;
"""
SEEDED = (
    "hub.task",
    "hub.session",
    "hub.pr_link",
    "hub.core_repo",
    "hub.core_pull",
    "hub.merge_obligation",
    "hub.merge_obligation_step",
    "hub.merge_obligation_open",
    "hub.merge_review",
)
"""The tables `seed`, the report's tasks and sessions (`checkpoints.outbox.session`) and its own links fill, quieted
before the warm-up (`tests/platform/hub/quiet.py`)."""


def seed(checkpoints: Checkpoints, owner: psycopg.Connection[Any], own: list[str]) -> None:
    """The workgroup's volume (module docstring) beside the report's own tasks `own`, written and analyzed as the
    owner of the tables (`ANALYZE` needs the owner; what autovacuum does after a load)."""
    scene = checkpoints.scene
    params = {"org": scene.org, "wg": scene.wg, "owner": scene.writer.id, "own": own}
    for statement in SEED.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)


VOLUME_TASKS = 20_000
"""Further tasks of the workgroup, each with the history below (`VOLUME`)."""
SESSIONS_PER_TASK = 10
"""200,000 sessions."""
TRANSITIONS_PER_SESSION = OPERATIONS_PER_SESSION = 5
"""1,000,000 session transitions and 1,000,000 operations."""
EVENTS_PER_TASK = AUDITS_PER_TASK = 50
"""1,000,000 events of the workgroup's scope and 1,000,000 audit rows."""
TASK_TRANSITIONS_PER_TASK = 5
"""100,000 task transitions; every task has its attention record."""
OWN_OPERATIONS, OWN_EVENTS, OWN_AUDITS = 20, 40, 40
"""What each task of a completing page did before its pull requests ended: its session's operations, the task's events
and its audit rows (`own_history`)."""
VOLUME = f"""
CREATE TEMP TABLE volume_task AS SELECT {V7} AS id, i FROM generate_series(1, {VOLUME_TASKS}) i;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, 'idle', now() - make_interval(days => 1 + i %% 300),
  now() - make_interval(hours => i %% 2000), now() - make_interval(hours => i %% 2000) FROM volume_task;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, 'done', 'idle', now(), 1, 0, 0, now() FROM volume_task;
INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id)
SELECT t.id, k, (ARRAY['scheduling', 'starting', 'working', 'idle', 'idle'])[k], NULL,
  now() - make_interval(hours => 10 - k), NULL
FROM volume_task t CROSS JOIN generate_series(1, {TASK_TRANSITIONS_PER_TASK}) k;
CREATE TEMP TABLE volume_session AS SELECT {V7} AS id, t.id AS task_id, t.i, s
  FROM volume_task t CROSS JOIN generate_series(1, {SESSIONS_PER_TASK}) s;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)
SELECT id, task_id, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, %(device)s::uuid, 0, 'stopped',
  now() - make_interval(hours => 100 - s), now() - make_interval(hours => 99 - s) FROM volume_session;
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)
SELECT v.id, k, (ARRAY['requested', 'vm_assigning', 'working', 'idle', 'stopped'])[k], NULL,
  now() - make_interval(hours => 100 - v.s, mins => 10 - k), now() - make_interval(hours => 100 - v.s, mins => 10 - k),
  NULL FROM volume_session v CROSS JOIN generate_series(1, {TRANSITIONS_PER_SESSION}) k;
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,
  decided_at, finished_at)
SELECT {V7}, %(org)s::uuid, %(wg)s::uuid, v.task_id, v.id, %(device)s::uuid, %(owner)s::uuid,
  (ARRAY['github.get_pull_request', 'github.commit', 'github.push', 'github.comment', 'workvm.request'])[k],
  'succeeded', now() - make_interval(hours => 100 - v.s, mins => 10 - k),
  now() - make_interval(hours => 100 - v.s, mins => 10 - k), now() - make_interval(hours => 100 - v.s, mins => 9 - k)
FROM volume_session v CROSS JOIN generate_series(1, {OPERATIONS_PER_SESSION}) k;
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind, kind,
  ref, epoch, ts, lh, header_text, ct, sig, size, received_at)
SELECT %(wg)s::uuid, %(events)s::bigint + row_number() OVER (), {V7}, 'wg', %(org)s::uuid, %(wg)s::uuid, t.id, NULL,
  %(device)s::uuid, 'device', CASE WHEN k = 1 THEN 'prompt' ELSE 'session.turn' END, md5(t.i::text || '.' || k), 1,
  now() - make_interval(hours => 200 - k), 0, '{{}}', decode(md5(t.i::text || '/' || k), 'hex'),
  decode(repeat('ab', 64), 'hex'), 16, now() - make_interval(hours => 200 - k)
FROM volume_task t CROSS JOIN generate_series(1, {EVENTS_PER_TASK}) k;
UPDATE hub.scope_head SET seq = seq + {VOLUME_TASKS * EVENTS_PER_TASK} WHERE scope_id = %(wg)s::uuid;
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, target_kind, target_id,
  prev_hash, hash)
SELECT %(audits)s::bigint + row_number() OVER (), date_trunc('milliseconds', now() - make_interval(hours => 200 - k)),
  %(device)s::uuid, 'device', 'session.idle', 'ok', %(org)s::uuid, %(wg)s::uuid, t.id, 'task', t.id::text,
  md5(t.i || 'p' || k) || md5(t.i || 'q' || k), md5(t.i || 'h' || k) || md5(t.i || 'j' || k)
FROM volume_task t CROSS JOIN generate_series(1, {AUDITS_PER_TASK}) k
"""
"""The history of `VOLUME_TASKS` further tasks of the workgroup: what production keeps for a workgroup of that size,
so every statement of a completing report reads tables of that volume. The events continue the workgroup's scope (its
`scope_head` moves past them) and the audit rows continue the chain's sequence, so what the request appends follows
them as it would in production."""
VOLUME_SEEDED = (
    "hub.task",
    "hub.task_attention",
    "hub.task_transition",
    "hub.session",
    "hub.session_transition",
    "hub.operation",
    "hub.event",
    "hub.scope_head",
    "hub.audit",
    "hub.pr_link",
    "hub.merge_review",
)
"""The tables `VOLUME`, `OWN`, the pages' tasks and sessions (`checkpoints.outbox.session`), their links and, for the
watched merges, `WATCHED` fill, quieted before the warm-up (`tests/platform/hub/quiet.py`)."""
OWN = f"""
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,
  decided_at, finished_at)
SELECT {V7}, %(org)s::uuid, %(wg)s::uuid, o.task, o.session, %(device)s::uuid, %(owner)s::uuid,
  (ARRAY['github.get_pull_request', 'github.commit', 'github.push', 'github.comment'])[1 + k %% 4], 'succeeded',
  now() - make_interval(hours => 5, mins => k), now() - make_interval(hours => 5, mins => k),
  now() - make_interval(hours => 5, mins => k - 1)
FROM unnest(%(tasks)s::uuid[], %(sessions)s::uuid[]) AS o(task, session)
  CROSS JOIN generate_series(1, {OWN_OPERATIONS}) k;
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind, kind,
  ref, epoch, ts, lh, header_text, ct, sig, size, received_at)
SELECT %(wg)s::uuid, %(events)s::bigint + row_number() OVER (), {V7}, 'wg', %(org)s::uuid, %(wg)s::uuid, o.task,
  o.session, %(device)s::uuid, 'device', 'session.turn', md5(o.task::text || '.' || k), 1,
  now() - make_interval(hours => 5, mins => k), 0, '{{}}', decode(md5(o.task::text || '/' || k), 'hex'),
  decode(repeat('ab', 64), 'hex'), 16, now() - make_interval(hours => 5, mins => k)
FROM unnest(%(tasks)s::uuid[], %(sessions)s::uuid[]) AS o(task, session) CROSS JOIN generate_series(1, {OWN_EVENTS}) k;
UPDATE hub.scope_head SET seq = seq + %(own_events)s WHERE scope_id = %(wg)s::uuid;
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, target_kind,
  target_id, prev_hash, hash)
SELECT %(audits)s::bigint + row_number() OVER (),
  date_trunc('milliseconds', now() - make_interval(hours => 5, mins => k)), %(device)s::uuid, 'device',
  'operation.succeeded', 'ok', %(org)s::uuid, %(wg)s::uuid, o.task, o.session, 'session', o.session::text,
  md5(o.task || 'p' || k) || md5(o.task || 'q' || k), md5(o.task || 'h' || k) || md5(o.task || 'j' || k)
FROM unnest(%(tasks)s::uuid[], %(sessions)s::uuid[]) AS o(task, session) CROSS JOIN generate_series(1, {OWN_AUDITS}) k;
UPDATE hub.session s SET state = 'idle', {REPORTED} WHERE s.id = ANY(%(sessions)s::uuid[]);
UPDATE hub.task SET state = 'idle' WHERE id = ANY(%(tasks)s::uuid[])
"""
"""What the tasks of the completing pages did before their pull requests ended (`OWN_OPERATIONS`, `OWN_EVENTS`,
`OWN_AUDITS` each), and then their turns ended: each task and its session idle, as the device's transition leaves them
(`test_pr_outcomes.idle`)."""


def heads(owner: psycopg.Connection[Any], wg: str) -> dict[str, int]:
    """The workgroup scope's event head and the audit chain's head, where seeded rows continue; a scope without an event
    gets its head row as the hub's first append creates it (`agent_hub.events.store`)."""
    owner.execute(
        "INSERT INTO hub.scope_head (scope_id, scope, seq) VALUES (%s, 'wg', 0) ON CONFLICT (scope_id) DO NOTHING",
        (wg,),
    )
    events = owner.execute("SELECT seq FROM hub.scope_head WHERE scope_id = %s", (wg,)).fetchone()
    audits = owner.execute("SELECT max(seq) FROM hub.audit").fetchone()
    assert events is not None
    assert audits is not None
    assert audits[0] is not None
    return {"events": int(events[0]), "audits": int(audits[0])}


def seed_volume(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> None:
    """`VOLUME` beside the workgroup's own rows, written as the owner of the tables; the test analyzes them with
    `quiet` (`VOLUME_SEEDED`)."""
    scene = checkpoints.scene
    params = {
        "org": scene.org,
        "wg": scene.wg,
        "owner": scene.writer.id,
        "device": checkpoints.outbox.device.id,
        **heads(owner, scene.wg),
    }
    for statement in VOLUME.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)


def own_history(checkpoints: Checkpoints, owner: psycopg.Connection[Any], own: list[tuple[str, str]]) -> None:
    """`OWN` for the tasks and sessions of the completing pages."""
    scene = checkpoints.scene
    params = {
        "org": scene.org,
        "wg": scene.wg,
        "owner": scene.writer.id,
        "device": checkpoints.outbox.device.id,
        "tasks": [task for task, _session in own],
        "sessions": [session for _task, session in own],
        "own_events": len(own) * OWN_EVENTS,
        **heads(owner, scene.wg),
    }
    for statement in OWN.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)


def warm(checkpoints: Checkpoints) -> None:
    """Every connection of the scene's pool opened and warmed (`configure_warm`), as the served hub opens and warms
    every connection of its lanes on its seeded database before it serves (`agent_hub.db.pool.open_served_pool`; the
    pool of the scene opens them cold, during its first requests). So the first page is the first request after a
    start of the served hub: the catalog caches know the tables of `hub`, no statement is prepared."""
    pool = checkpoints.outbox.hub.pool
    opened = [pool.getconn() for _ in range(pool.max_size)]
    for connection in opened:
        configure_warm(connection)
    for connection in opened:
        pool.putconn(connection)


def timed(call: Callable[[], Any]) -> tuple[Any, float]:
    """The answer of one request and its time in ms."""
    start = time.perf_counter()
    answer = call()
    return answer, (time.perf_counter() - start) * 1000


def each_time(measure: Callable[[], float], count: int) -> list[float]:
    """The time in ms of each of `count` calls of `measure` (each answers the time of its slowest request): one pass,
    no call measured again (module docstring)."""
    return [measure() for _ in range(count)]


def tag(number: int) -> str:
    """A tag of a report's link, as the device makes them (43 characters)."""
    return f"r{number:041d}A"


@pytest.mark.timing
def test_a_page_of_merged_pull_requests_with_their_review_facts_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    scene = checkpoints.scene
    per_task = completion.MAX_ITEMS // REPORT_TASKS
    count = BATCHES + 1  # the last page is first sent as the warm-up (module docstring)
    # every page reports the pull requests of tasks of its own, all of them merged with it
    own = [checkpoints.outbox.session() for _ in range(count * REPORT_TASKS)]
    seed(checkpoints, owner, [task for task, _session in own])
    numbers = range(count * completion.MAX_ITEMS)
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %s, 1, t, k, s, now()"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS u(t, k, s)",
        (
            scene.wg,
            [tag(number) for number in numbers],
            [own[number // per_task][0] for number in numbers],
            [own[number // per_task][1] for number in numbers],
        ),
    )
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the warm-up
    warm(checkpoints)
    client = checkpoints.client()
    pages = [
        {
            "items": [
                {
                    "session_id": own[number // per_task][1],
                    "epoch": 1,
                    "tag": tag(number),
                    "outcome": "merged",
                    "at": MERGED_AT,
                    "reviews": dict(zip(("review1", "review2"), FACTS[number % len(FACTS)], strict=True)),
                }
                for number in range(first, first + completion.MAX_ITEMS)
            ]
        }
        for first in range(0, count * completion.MAX_ITEMS, completion.MAX_ITEMS)
    ]

    def post(body: dict[str, Any]) -> float:
        """One report; its time in ms."""
        response, took = timed(lambda: client.post("/v1/device/pr-outcomes", json=body, extensions=NOT_CONTRACT))
        assert response.status_code == 200, response.text
        return took

    # the warm-up, not measured: the answer is what the rule asks - every item found, an obligation for every merge
    # whose reviews owe something, each task kept open by it
    answer = client.post("/v1/device/pr-outcomes", json=pages[-1], extensions=NOT_CONTRACT).json()
    assert len(answer["items"]) == completion.MAX_ITEMS
    assert {item["task"]["state"] for item in answer["items"]} == {"open"}
    owed = [item for item in answer["items"] if "obligation" in item]
    assert len(owed) == completion.MAX_ITEMS - completion.MAX_ITEMS // len(FACTS)
    assert {item["obligation"]["state"] for item in owed} >= {"review"}
    assert len(answer["core_repos"]) == REPOS
    fresh = iter(pages[:-1])
    first = each_time(lambda: post(next(fresh)), BATCHES)
    assert max(first) <= BOUND_MS, f"a first report took {max(first):.1f} ms (every report: {first})"
    repeated = each_time(lambda: post(pages[-1]), AGAIN)
    print(f"reports with review facts, ms: first {first}, repeated {repeated}")  # the figures of a pull request's text
    assert max(repeated) <= BOUND_MS, f"a repeated report took {max(repeated):.1f} ms (every report: {repeated})"


FELL_BACK = 20_000
"""Fallbacks of other tasks (ADR-1882 amendment of 2026-12-23), beside two of every further task of the workgroup."""


CREDENTIALS = 60_000
"""Records of other owners in `hub.credential` (scene `live`)."""


def _without_access(
    owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, tasks: list[Any], *, live: bool
) -> None:
    """The tasks' Review 2 of the base's model: a recorded fallback of each, or (`live`) the preferred model in effect
    with `CREDENTIALS` records of other owners and none of the tasks' own."""
    if not live:
        owner.execute(
            "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
            " SELECT gen_random_uuid(), t, 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2', 'credential',"
            " now() FROM unnest(%s::uuid[]) t",
            (tasks,),
        )
        return
    owner.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) SELECT gen_random_uuid(), gen_random_uuid(),"
        " (ARRAY['github', 'openai_subscription', 'openai_api_key', 'claude'])[1 + i %% 4], 1, 1, '{}', '\\x00',"
        " decode(repeat('00', 64), 'hex'), now(), now(), true FROM generate_series(1, %s) i",
        (CREDENTIALS,),
    )
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)


@pytest.mark.timing
@pytest.mark.parametrize("live", [False, True], ids=["recorded", "live"])
def test_a_page_of_pull_requests_of_tasks_that_fell_back_answers_within_100_ms(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    live: bool,
) -> None:
    """ADR-1882 amendment of 2026-12-23: the report of the first test whose answers ask for the facts
    (`read_reviews`) and name the fallback model (`review2_fallback`): every task of the report fell back, half of the
    items name a core pull request linked to another task that fell back (`completion._fallbacks`:
    `review2_fallback.models_of_pulls` and `of_tasks`), beside `FELL_BACK` fallbacks of other tasks and two of every
    further task of the workgroup (`TASKS`), at least 24,000 rows checked.

    Scene `live` (ADR-1882 second amendment of 2026-12-23): the preferred model is in effect and none of the report's
    tasks has a recorded fallback; none of them, and not the other task, holds a record of the family, beside
    `CREDENTIALS` records of other owners, so the base's model of every item comes from the live read
    (`review2_fallback.NO_ACCESS_OF_TASKS` and `NO_ACCESS_OF_PULLS`), which the test asserts ran."""
    scene = checkpoints.scene
    per_task = completion.MAX_ITEMS // REPORT_TASKS
    count = BATCHES + 1
    own = [checkpoints.outbox.session() for _ in range(count * REPORT_TASKS)]
    seed(checkpoints, owner, [task for task, _session in own])
    numbers = range(count * completion.MAX_ITEMS)
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %s, 1, t, k, s, now()"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS u(t, k, s)",
        (
            scene.wg,
            [tag(number) for number in numbers],
            [own[number // per_task][0] for number in numbers],
            [own[number // per_task][1] for number in numbers],
        ),
    )
    [(other,)] = owner.execute(
        "SELECT id FROM hub.task WHERE wg_id = %s AND id <> ALL(%s::uuid[]) ORDER BY id LIMIT 1",
        (scene.wg, [task for task, _session in own]),
    ).fetchall()
    [(repo,)] = owner.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = 'dfxswiss/repo-1'", (scene.org,)
    ).fetchall()
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, n, %s, 'title', now() FROM generate_series(1, %s) n",
        (scene.org, repo, other, count * completion.MAX_ITEMS),
    )
    # `FELL_BACK` fallbacks of other tasks (a task ID of no task of this workgroup: the table has no foreign key), and
    # two of every further task of the workgroup
    owner.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
        " SELECT gen_random_uuid(), gen_random_uuid(), 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2',"
        " 'quota', now() - n * interval '1 second' FROM generate_series(1, %s) n",
        (FELL_BACK,),
    )
    owner.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
        " SELECT gen_random_uuid(), t.id, 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2', 'quota',"
        " now() - k * interval '1 minute' FROM hub.task t CROSS JOIN generate_series(1, 2) k"
        " WHERE t.wg_id = %s AND t.id <> ALL(%s::uuid[])",
        (scene.wg, [task for task, _session in own]),
    )
    [(background,)] = owner.execute("SELECT count(*) FROM hub.review2_fallback").fetchall()
    assert background >= FELL_BACK + 2 * TASKS, background
    _without_access(owner, monkeypatch, [str(task) for task, _session in own] + [str(other)], live=live)
    owner.execute("ANALYZE hub.review2_fallback, hub.core_pull_task, hub.credential")
    quiet(migrated_db, *SEEDED, "hub.review2_fallback", "hub.core_pull_task", "hub.credential")
    warm(checkpoints)
    client = checkpoints.client()
    pages = [
        {
            "items": [
                {
                    "session_id": own[number // per_task][1],
                    "epoch": 1,
                    "tag": tag(number),
                    "outcome": "merged",
                    "at": MERGED_AT,
                    "reviews": {"review1": "ok", "review2": "missing"},
                    **({"pull": {"repo": "dfxswiss/repo-1", "number": 1 + number}} if number % 2 == 0 else {}),
                }
                for number in range(first, first + completion.MAX_ITEMS)
            ]
        }
        for first in range(0, count * completion.MAX_ITEMS, completion.MAX_ITEMS)
    ]

    def post(body: dict[str, Any]) -> float:
        response, took = timed(lambda: client.post("/v1/device/pr-outcomes", json=body, extensions=NOT_CONTRACT))
        assert response.status_code == 200, response.text
        return took

    answer = client.post("/v1/device/pr-outcomes", json=pages[-1], extensions=NOT_CONTRACT).json()
    named = [item for item in answer["items"] if item.get("read_reviews")]
    assert named
    assert {item.get("review2_fallback") for item in named} == {"claude-fable-5-2"}
    # ADR-1191 section 2: the time of each request at the hub - a timer around the hub app's whole stack, which the
    # warm-up built - and every statement as the hub records it (`agent_hub.http.timing`)
    hub = checkpoints.outbox.hub
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    fresh = iter(pages[:-1])
    first = each_time(lambda: post(next(fresh)), BATCHES)
    repeated = each_time(lambda: post(pages[-1]), AGAIN)
    at_hub = [seconds * 1000 for seconds in timer.seen]
    assert len(at_hub) == BATCHES + AGAIN  # one request of the hub per report
    statements = [kept for kept in figures.snapshot().statements if kept.owner == "POST /v1/device/pr-outcomes"]
    longest = max(statements, key=lambda kept: kept.largest)
    if live:
        texts = [kept.shape.text for kept in statements]
        # the live reads as #2595 shaped them (ADR-1882: each row names the organization and whether it holds a further
        # record): `review2_fallback.NO_ACCESS_OF_TASKS` and `NO_ACCESS_OF_PULLS`
        starts = ("SELECT t.id::text, t.org_id::text, EXISTS", "SELECT DISTINCT ct.repo_id, ct.number, t.org_id")
        for start in starts:
            assert any(text.startswith(start) for text in texts), (start, texts)
    print(
        f"reports of tasks that fell back ({'live' if live else 'recorded'}), ms: client first {first},"
        f" repeated {repeated}; hub {at_hub};"
        f" longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
    )
    assert max(first) <= BOUND_MS, f"a first report took {max(first):.1f} ms (every report: {first})"
    assert max(repeated) <= BOUND_MS, f"a repeated report took {max(repeated):.1f} ms (every report: {repeated})"
    assert max(at_hub) <= BOUND_MS, f"a report took {max(at_hub):.1f} ms at the hub (every report: {at_hub})"
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"


@pytest.mark.timing
def test_every_page_of_the_pull_requests_with_their_obligations_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    scene = checkpoints.scene
    seed(checkpoints, owner, [])
    link_pass(checkpoints)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the warm-up
    warm(checkpoints)
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def read(query: dict[str, str]) -> tuple[list[dict[str, Any]], float]:
        """Every page of the list: its rows and the slowest request in ms."""
        rows: list[dict[str, Any]] = []
        slowest = 0.0
        cursor: str | None = None
        while True:
            params = {**query, "limit": str(LIMIT), **({"cursor": cursor} if cursor else {})}
            response, took = timed(
                functools.partial(scene.reader.browser.get, path, params=params, extensions=NOT_CONTRACT)
            )
            slowest = max(slowest, took)
            assert response.status_code == 200, response.text
            answer = response.json()
            rows += answer["items"]
            cursor = answer["next_cursor"]
            if cursor is None:
                return rows, slowest

    merged = LINKS // 2
    # the warm-up, not measured: one read of each list, whose answer is what the rule asks
    every, _took = read({})
    assert len(every) == LINKS
    assert sum(row["obligation"] is not None for row in every) == merged
    owed, _took = read({"state": "obligation"})
    assert len(owed) == merged // OPEN_EVERY
    assert {row["obligation"]["state"] for row in owed} == {"review"}
    every_page = each_time(lambda: read({})[1], PAGE_RUNS)
    assert max(every_page) <= BOUND_MS, f"a page of the whole list took {max(every_page):.1f} ms ({every_page})"
    owed_page = each_time(lambda: read({"state": "obligation"})[1], PAGE_RUNS)
    assert max(owed_page) <= BOUND_MS, f"a page of the open obligations took {max(owed_page):.1f} ms ({owed_page})"


COMPLETING = (5, 25, 50)
"""The tasks of a completing page: its `MAX_ITEMS` merged items are every pull request of that many tasks."""
COMPLETING_PAGES = 4
"""Measured pages per number of tasks, with and without `reviews`."""


def completing(tasks: set[str]) -> dict[str, dict[str, str]]:
    """The answer's `task` of each task of a page the rule books (`completion.complete_all`, ADR-1191 section 4): the
    first `CLOSE_IN_REQUEST` by task ID close in the request, the others are `open` with `waiting` `completing` and the
    job `contexts.pulls_done` closes them."""
    ordered = sorted(tasks, key=UUID)
    return {
        task: {"task_id": task, "state": "completed"}
        if index < completion.CLOSE_IN_REQUEST
        else {"task_id": task, "state": "open", "waiting": completion.COMPLETING}
        for index, task in enumerate(ordered)
    }


def reads_only_candidates(owner: psycopg.Connection[Any]) -> None:
    """Both statements of the job `contexts.pulls_done` - `completion._ENDED_TODOS`, which `pulls_ended` runs while an
    open to-do keeps a task open, and `completion._ENDED` - read the transitions of their candidates alone, each by its
    task, at the volume of `VOLUME`: never those of every task the hub ever had (ADR-1191)."""
    parameters = {
        "final": list(completion.FINAL_OUTCOMES),
        "running": list(completion.RUNNING),
        "calm": list(completion.NO_AGENT),
        "limit": completion.RECONCILE_MAX,
    }
    for statement in (completion._ENDED_TODOS, completion._ENDED):
        row = owner.execute("EXPLAIN (FORMAT JSON) " + statement, parameters).fetchone()
        assert row is not None
        nodes, read = [row[0][0]["Plan"]], []
        while nodes:
            node = nodes.pop()
            nodes += node.get("Plans", [])
            if node.get("Relation Name") == "task_transition":
                read.append(node.get("Index Cond") or node.get("Recheck Cond") or "")
        assert read, row[0]
        assert all("(task_id = " in condition for condition in read), row[0]


def closed_by_the_job(checkpoints: Checkpoints, tasks: set[str]) -> None:
    """Every task the pages left `completing` is closed by the job `contexts.pulls_done`, outside the measurement, with
    the switches of the test hub (the job binds `task_todos` from them, as the app does for the route)."""
    hub = checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=hub.config)
    while jobs.pulls_done(context):
        pass
    rows = checkpoints.outbox.desk.rows("SELECT id, state FROM hub.task WHERE id = ANY(%s::uuid[])", sorted(tasks))
    found = {str(row[0]): row[1] for row in rows}
    assert found == dict.fromkeys(tasks, "closed")


@pytest.mark.timing
def test_a_page_whose_tasks_complete_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page of `MAX_ITEMS` merged items whose every task the system books as completed (HOT-53): the reviews clean
    at the merged head (`reviews` ok and clean, no obligation) or an older runner without `reviews`. The first
    `CLOSE_IN_REQUEST` tasks by ID are closed and their idle sessions stopped (a stop hint to their device), with every
    row, frame, signal and audit row of a close, the others answer `completing` and the job `contexts.pulls_done` closes
    them after the measured pages (`completing`, `closed_by_the_job`) - for 5, 25 and 50 tasks per page, in a
    workgroup of production's volume (`VOLUME`) and with each task's own history (`OWN`). One page of 50 tasks is
    sent first, the first request of the hub app; every page, that first one included, is measured once, and every one
    of them must hold the bound (ADR-1191 binds every single request). The bound holds the client's time of each page
    (module docstring); the time of each page after the first as ADR-1191 section 2 measures it - a timer around the
    hub app's whole stack (`Timer` of `tests/platform/hub/autofix/test_autofix_timing.py`), which the first request
    builds, within the client's - is printed beside it, the figures of violation V9 of
    `docs/platform/hub-call-inventory.md`, with the longest statement of those pages as the hub records it
    (`agent_hub.http.timing`), which must hold the bound as well."""
    scene = checkpoints.scene
    cases = [(tasks, reviews) for tasks in COMPLETING for reviews in (True, False)]
    sizes = [COMPLETING[-1]] + [tasks for tasks, _reviews in cases for _ in range(COMPLETING_PAGES)]
    own = [checkpoints.outbox.session() for _ in range(sum(sizes))]
    seed_volume(checkpoints, owner)
    own_history(checkpoints, owner, own)
    pages: list[list[tuple[str, str, str]]] = []  # per page its items: session, tag, task
    start, number = 0, 0
    for size in sizes:
        page: list[tuple[str, str, str]] = []
        for index in range(completion.MAX_ITEMS):
            task, session = own[start + index % size]
            page.append((session, f"c{number:041d}A", task))
            number += 1
        pages.append(page)
        start += size
    links = [item for page in pages for item in page]
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %s, 1, t, k, s, now()"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS u(t, k, s)",
        (scene.wg, [link[1] for link in links], [link[2] for link in links], [link[0] for link in links]),
    )
    quiet(migrated_db, *VOLUME_SEEDED)  # the seed's checkpoints and autovacuum before the warm-up
    warm(checkpoints)
    client = checkpoints.client()

    def body(page: list[tuple[str, str, str]], reviews: bool) -> dict[str, Any]:
        facts = {"reviews": {"review1": "ok", "review2": "clean"}} if reviews else {}
        return {
            "items": [
                {"session_id": session, "epoch": 1, "tag": tag, "outcome": "merged", "at": MERGED_AT, **facts}
                for session, tag, _task in page
            ]
        }

    def post(page: list[tuple[str, str, str]], reviews: bool) -> float:
        """One report whose every task completes; its time in ms."""
        response, took = timed(
            lambda: client.post("/v1/device/pr-outcomes", json=body(page, reviews), extensions=NOT_CONTRACT)
        )
        assert response.status_code == 200, response.text
        states = {item["task"]["task_id"]: item["task"] for item in response.json()["items"]}
        assert states == completing({task for _session, _tag, task in page})
        return took

    # the first page of 50 tasks, measured and bound like every other one; it also builds the app's stack, which the
    # timer wraps
    first = post(pages[0], True)
    hub = checkpoints.outbox.hub
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    # the hub's own recording of every statement (`agent_hub.http.timing`), fresh for the measured pages
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    found: dict[tuple[int, bool], list[float]] = {}
    at_hub: dict[tuple[int, bool], list[float]] = {}
    remaining = iter(pages[1:])
    for tasks, reviews in cases:
        found[(tasks, reviews)] = [post(next(remaining), reviews) for _ in range(COMPLETING_PAGES)]
        at_hub[(tasks, reviews)] = [seconds * 1000 for seconds in timer.seen[-COMPLETING_PAGES:]]
    assert len(timer.seen) == len(cases) * COMPLETING_PAGES  # one request of the hub per page
    # the figures of a pull request's text: the client's time and the hub's (ADR-1191 section 2) of each page
    print(f"completing pages, ms (tasks per page, reviews): first {first:.1f}, client {found}, hub {at_hub}")
    statements = [kept for kept in figures.snapshot().statements if kept.owner == "POST /v1/device/pr-outcomes"]
    longest = max(statements, key=lambda kept: kept.largest)
    print(
        f"completing pages: {sum(kept.count for kept in statements)} statements and waits, together"
        f" {sum(kept.seconds for kept in statements) * 1000:.1f} ms of the pages' {sum(timer.seen) * 1000:.1f} ms at"
        f" the hub, the longest {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
    )
    assert first <= BOUND_MS, f"the first page of {COMPLETING[-1]} tasks took {first:.1f} ms"
    slow = {case: times for case, times in found.items() if max(times) > BOUND_MS}
    assert not slow, f"pages over {BOUND_MS} ms (tasks per page, reviews): {slow}"
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
    reads_only_candidates(owner)
    closed_by_the_job(checkpoints, {task for page in pages for _session, _tag, task in page})


WATCHED = """
UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now() - interval '1 hour', outcome_seen_at = now()
  WHERE wg_id = %(wg)s::uuid AND tag = ANY(%(tags)s::text[]);
INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2)
SELECT %(wg)s::uuid, 1, t, 1, now(), NULL, NULL FROM unnest(%(tags)s::text[]) t
"""
"""What the hub booked from the conflict watch before the devices reported (`completion.settle_watched`, HOT-53 of
2026-12-16): each link `merged` at the hub's time of the read and the first, unread row of its review facts."""


@pytest.mark.timing
def test_a_page_that_brings_githubs_time_of_watched_merges_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """A page of `MAX_ITEMS` merged items whose every merge the hub booked from the watch before (`WATCHED`): each item
    replaces the hub's time with GitHub's (`completion._record`), brings the review facts of a base without A38 reviews
    and completes its task - for 5, 25 and 50 tasks per page, in a workgroup of production's volume (`VOLUME`) and with
    each task's own history (`OWN`). One page of 50 tasks is sent first, the first request of the hub app; every page,
    that first one included, is measured once, and every one of them must hold the bound (ADR-1191 binds every single
    request)."""
    scene = checkpoints.scene
    sizes = [COMPLETING[-1]] + [tasks for tasks in COMPLETING for _ in range(COMPLETING_PAGES)]
    own = [checkpoints.outbox.session() for _ in range(sum(sizes))]
    seed_volume(checkpoints, owner)
    own_history(checkpoints, owner, own)
    pages: list[list[tuple[str, str, str]]] = []  # per page its items: session, tag, task
    start, number = 0, 0
    for size in sizes:
        page: list[tuple[str, str, str]] = []
        for index in range(completion.MAX_ITEMS):
            task, session = own[start + index % size]
            page.append((session, f"w{number:041d}A", task))
            number += 1
        pages.append(page)
        start += size
    links = [item for page in pages for item in page]
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %s, 1, t, k, s, now()"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS u(t, k, s)",
        (scene.wg, [link[1] for link in links], [link[2] for link in links], [link[0] for link in links]),
    )
    params = {"wg": scene.wg, "tags": [link[1] for link in links]}
    for statement in WATCHED.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)
    quiet(migrated_db, *VOLUME_SEEDED)  # the seed's checkpoints and autovacuum before the warm-up
    warm(checkpoints)
    client = checkpoints.client()

    def post(page: list[tuple[str, str, str]]) -> float:
        """One report whose every item brings GitHub's time and whose every task completes; its time in ms."""
        body = {
            "items": [
                {
                    "session_id": session,
                    "epoch": 1,
                    "tag": tag,
                    "outcome": "merged",
                    "at": MERGED_AT,
                    "reviews": {"review1": "none", "review2": "none"},
                }
                for session, tag, _task in page
            ]
        }
        response, took = timed(lambda: client.post("/v1/device/pr-outcomes", json=body, extensions=NOT_CONTRACT))
        assert response.status_code == 200, response.text
        states = {item["task"]["task_id"]: item["task"] for item in response.json()["items"]}
        assert states == completing({task for _session, _tag, task in page})
        return took

    first = post(pages[0])  # the first page of 50 tasks, measured and bound like every other one
    kept = owner.execute(
        "SELECT count(*) FROM hub.pr_link WHERE wg_id = %s AND tag = ANY(%s) AND outcome_at = %s",
        (scene.wg, [tag for _session, tag, _task in pages[0]], MERGED_AT),
    ).fetchone()
    assert kept == (completion.MAX_ITEMS,)  # GitHub's time replaced the hub's
    found: dict[int, list[float]] = {}
    remaining = iter(pages[1:])
    for tasks in COMPLETING:
        found[tasks] = [post(next(remaining)) for _ in range(COMPLETING_PAGES)]
    # the figures of the pull request's text
    print(f"watched merges, ms per page by tasks per page: first {first:.1f}, {found}")
    assert first <= BOUND_MS, f"the first page of {COMPLETING[-1]} tasks took {first:.1f} ms"
    slow = {case: times for case, times in found.items() if max(times) > BOUND_MS}
    assert not slow, f"pages over {BOUND_MS} ms (tasks per page): {slow}"


CONFIRMING_PAGES = 3
"""First reports of each kind of page of merges the hub had booked (open or closed tasks, facts unread or none)."""


@pytest.mark.timing
def test_a_page_that_confirms_merges_the_hub_booked_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """A page of `MAX_ITEMS` merged items whose every merge the hub booked before (`WATCHED`), each with the very time
    its link has and with review facts that are not read or, as an older device, none: the report is kept once per link
    (`obligations.confirmed`) - for open tasks and for closed ones, which are locked for that row
    (`completion._quiet`) -, at the volume of the first test of this file. Every page is measured once, the first
    request of the hub app included, then each page again, which adds nothing."""
    scene = checkpoints.scene
    per_task = completion.MAX_ITEMS // REPORT_TASKS
    kinds = [(closed, unread) for closed in (False, True) for unread in (True, False)]
    order = kinds * CONFIRMING_PAGES
    own = [checkpoints.outbox.session() for _ in range(len(order) * REPORT_TASKS)]
    seed(checkpoints, owner, [task for task, _session in own])
    numbers = range(len(order) * completion.MAX_ITEMS)
    tags = [f"c{number:041d}A" for number in numbers]
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %s, 1, t, k, s, now()"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS u(t, k, s)",
        (
            scene.wg,
            tags,
            [own[number // per_task][0] for number in numbers],
            [own[number // per_task][1] for number in numbers],
        ),
    )
    for statement in WATCHED.split(";\n"):
        if statement.strip():
            owner.execute(statement, {"wg": scene.wg, "tags": tags})
    same_time = "UPDATE hub.pr_link SET outcome_at = %s WHERE wg_id = %s AND tag = ANY(%s)"
    owner.execute(same_time, (MERGED_AT, scene.wg, tags))
    ended = [
        task
        for index, (closed, _unread) in enumerate(order)
        for task, _session in own[index * REPORT_TASKS : (index + 1) * REPORT_TASKS]
        if closed
    ]
    owner.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = ANY(%s::uuid[])", (ended,))
    quiet(migrated_db, *SEEDED)
    warm(checkpoints)
    client = checkpoints.client()

    def post(index: int) -> float:
        """The report of one page; its time in ms."""
        closed, unread = order[index]
        facts = {"reviews": {"review1": "unread", "review2": "unread"}} if unread else {}
        start = index * completion.MAX_ITEMS
        body = {
            "items": [
                {
                    "session_id": own[number // per_task][1],
                    "epoch": 1,
                    "tag": tags[number],
                    "outcome": "merged",
                    "at": MERGED_AT,
                    **facts,
                }
                for number in range(start, start + completion.MAX_ITEMS)
            ]
        }
        response, took = timed(lambda: client.post("/v1/device/pr-outcomes", json=body, extensions=NOT_CONTRACT))
        assert response.status_code == 200, response.text
        states = {item["task"]["state"] for item in response.json()["items"]}
        assert states == {"closed" if closed else "open"}
        return took

    first: dict[tuple[bool, bool], list[float]] = {kind: [] for kind in kinds}
    again: dict[tuple[bool, bool], list[float]] = {kind: [] for kind in kinds}
    for found in (first, again):
        for index, kind in enumerate(order):
            found[kind].append(post(index))
        kept = owner.execute(
            "SELECT count(*), count(*) FILTER (WHERE seq = 2), count(review1) FROM hub.merge_review"
            " WHERE wg_id = %s AND tag = ANY(%s)",
            (scene.wg, tags),
        ).fetchone()
        assert kept == (2 * len(tags), len(tags), 0)  # one second row without words per link, also after the repetition
    # the figures of a pull request's text
    print(f"confirmed merges, ms per page by (closed, unread): first {first}, repeated {again}")
    slow = [took for found in (first, again) for times in found.values() for took in times if took > BOUND_MS]
    assert not slow, f"pages over {BOUND_MS} ms: {slow}"


BOOKED = """
UPDATE hub.pr_link SET outcome = 'merged', outcome_at = %(at)s::timestamptz, outcome_seen_at = now()
  WHERE wg_id = %(wg)s::uuid AND (tag = ANY(%(tags)s::text[]) OR outcome = 'merged');
INSERT INTO hub.pr_link_outcome_booking (wg_id, epoch, tag, outcome, outcome_at, booked_at)
SELECT wg_id, epoch, tag, 'merged', %(at)s::timestamptz, now() FROM hub.pr_link
  WHERE wg_id = %(wg)s::uuid AND outcome = 'merged';
ANALYZE hub.pr_link, hub.pr_link_outcome_booking
"""
"""What the hub booked from its own state before the devices reported (ADR-1316 P8, second slice,
`agent_hub.tasks.hub_booking`): every link of the pages and every merged link of the seed, `merged` at GitHub's time."""


@pytest.mark.timing
def test_a_page_of_links_the_hub_booked_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """ADR-1316 P8, second slice: a page of `MAX_ITEMS` merged items whose every link the hub booked (`BOOKED`), half of
    them at GitHub's same second and half at another, so each item's booking is read with its kept outcome
    (`completion._HELD`) and counted for the day (`completion._REPORT_DAY`) instead of written, with the review facts of
    every item, at the volume of the first test of this file. The test hub has every switch on, so the route books with
    `pr_outcomes_book`. The last page is the unmeasured warm-up; every other page is measured once, then the last page
    again `AGAIN` times."""
    scene = checkpoints.scene
    per_task = completion.MAX_ITEMS // REPORT_TASKS
    count = BATCHES + 1
    own = [checkpoints.outbox.session() for _ in range(count * REPORT_TASKS)]
    seed(checkpoints, owner, [task for task, _session in own])
    numbers = range(count * completion.MAX_ITEMS)
    tags = [f"b{number:041d}A" for number in numbers]
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %s, 1, t, k, s, now()"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS u(t, k, s)",
        (
            scene.wg,
            tags,
            [own[number // per_task][0] for number in numbers],
            [own[number // per_task][1] for number in numbers],
        ),
    )
    for statement in BOOKED.split(";\n"):
        if statement.strip():
            owner.execute(statement, {"wg": scene.wg, "tags": tags, "at": MERGED_AT})
    quiet(migrated_db, *SEEDED, "hub.pr_link_outcome_booking")
    warm(checkpoints)
    client = checkpoints.client()
    other = "2026-11-30T09:15:01.000Z"
    pages = [
        {
            "items": [
                {
                    "session_id": own[number // per_task][1],
                    "epoch": 1,
                    "tag": tags[number],
                    "outcome": "merged",
                    "at": MERGED_AT if number % 2 == 0 else other,
                    "reviews": dict(zip(("review1", "review2"), FACTS[number % len(FACTS)], strict=True)),
                }
                for number in range(first, first + completion.MAX_ITEMS)
            ]
        }
        for first in range(0, count * completion.MAX_ITEMS, completion.MAX_ITEMS)
    ]

    def post(body: dict[str, Any]) -> float:
        response, took = timed(lambda: client.post("/v1/device/pr-outcomes", json=body, extensions=NOT_CONTRACT))
        assert response.status_code == 200, response.text
        return took

    answer = client.post("/v1/device/pr-outcomes", json=pages[-1], extensions=NOT_CONTRACT).json()
    assert len(answer["items"]) == completion.MAX_ITEMS
    counted = owner.execute("SELECT kind, items FROM hub.pr_link_outcome_report_day ORDER BY kind").fetchall()
    half = completion.MAX_ITEMS // 2
    assert [tuple(row) for row in counted] == [("agrees", half), ("differs", half)]
    unchanged = owner.execute(
        "SELECT count(*) FROM hub.pr_link WHERE wg_id = %s AND tag = ANY(%s) AND outcome_at = %s",
        (scene.wg, tags, MERGED_AT),
    ).fetchone()
    assert unchanged == (len(tags),)  # the hub's booking kept, no device's time written
    fresh = iter(pages[:-1])
    first = each_time(lambda: post(next(fresh)), BATCHES)
    repeated = each_time(lambda: post(pages[-1]), AGAIN)
    print(f"reports of booked links, ms: first {first}, repeated {repeated}")  # the figures of a pull request's text
    assert max(first) <= BOUND_MS, f"a first report took {max(first):.1f} ms (every report: {first})"
    assert max(repeated) <= BOUND_MS, f"a repeated report took {max(repeated):.1f} ms (every report: {repeated})"
