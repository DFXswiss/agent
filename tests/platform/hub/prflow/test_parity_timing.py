"""U-HUB-prflow parity (timing, ADR-1191): every statement of the job `prflow.parity` stays within the maximum on each
single call, on a real PostgreSQL, at a volume above the core repositories' real one.

Seeded: `ENDED` closed pull requests of which `RECENT` ended within the days a pass goes back, with `CHANGED` kept
changes, a page of the others with intents of their own, those of `MOVING` with `MOVES` moves between two heads and
`REOPENED` reopenings more,
`OPEN` open ones, all of a task the coordinator drove, each
with a wait for a person that ended and as many earlier pull requests as its text can name, and one pull request with
nearly as many rows as a statement reads (`parity_store.ROWS`): intents of the hub with their runs beside its statuses,
changes, reviews with their records, auto-fix orders, GitHub's events, and `HEADS` heads with their workflow runs; a
task with more rows of the coordinator than are read at once, as many ends of its mode and a link to
each of `parity_store.ROWS` pull requests, each of which `RIVALS` other tasks with the mode created as well, among
`AUDIT` audit rows; a repository with a long record of comparisons; and more starts and stops of the hub,
and changes of the workgroup's setting whether the hub leads, than are read at once.
Measured: each of `parity_store.STATEMENTS`, the mirror's position and repository and the trusted workflows the job
reads as well, and the insert of a day's rows with every list full - every call, never an average.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import append_audits
from agent_hub.automerge import holds
from agent_hub.crypto.ids import uuid7
from agent_hub.ghmirror import ci
from agent_hub.ghmirror import runs as mirror_runs
from agent_hub.http import maximum
from agent_hub.prflow import dispatch, parity, parity_led, parity_store
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
CALLS = 20
ENDED, RECENT, OPEN = 20_000, 1_000, 1_000
ROWS = parity_store.ROWS - 100
HEADS = 300
CHANGED = 1_000_000
"""The kept changes of the ended pull requests."""
MOVING, WHOLE = [*range(1_001, 1_001 + parity_store.PLACES)], 20
MOVES = parity_store.MOVES // WHOLE - 20
"""Ended pull requests that went back and forth between the two heads `BETWEEN`, each so often that the changes of the
first `WHOLE` of them, with the others they have, are nearly as many as the comparison reads of a task."""
REOPENED = 100
"""How often each of them was reopened."""
LAST = f"{3:040x}"
"""The head the last one of those came to with its newest change."""
BETWEEN = [f"{number:040x}" for number in (1, 2)]
AUDIT = 100_000
STOPPED = 100
"""How often the task was closed."""
RIVALS = 5
"""The other tasks with the mode that created each pull request of the task."""
ORG, WG, TASK = (UUID(f"01930000-0000-7000-8000-00000000000{n}") for n in (2, 3, 4))
NAME, REPO = "invented-org", "dfxswiss/agent"
NUMBER = ENDED + 1
"""The open pull request with many rows."""
SEEDED = (
    "hub.task",
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_facts",
    "hub.measuring_run",
    "hub.pull_person_wait",
    "hub.core_pull_intent",
    "hub.core_pull_intent_run",
    "hub.core_pull_change",
    "hub.core_review",
    "hub.pull_record",
    "hub.core_pull_task",
    "hub.task_mode",
    "hub.gh_pull",
    "hub.gh_pull_event",
    "hub.gh_workflow_run",
    "hub.gh_sync_reason",
    "hub.merge_request",
    "hub.pr_fix",
    "hub.audit",
    "hub.task_transition",
    "hub.hub_start",
)
DIGEST = "decode(repeat('00', 32), 'hex')"


def _sha(number: str) -> str:
    return f"lpad(to_hex({number}), 40, '0')"


def _seed(database: HubDatabase, clock: FixedClock) -> UUID:
    """The volume (module docstring), written without triggers as a superuser."""
    now, repo = clock(), UUID(str(uuid7()))
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        run = admin.execute
        run(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, '')",
            (ORG, WG, uuid7(), now),
        )
        run("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (WG, ORG))
        run(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
            " status_at, rank) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, 1, %s, 'a')",
            (TASK, ORG, WG, uuid7(), now, now, now, now),
        )
        run(
            "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds,"
            " private) VALUES (%s, %s, %s, 70, now(), 'ok', 60, false)",
            (repo, ORG, REPO),
        )
        run(
            "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived,"
            f" default_ref, fact_digest, seq, as_of, written_at, source) VALUES (70, 'dfxswiss', 70, 'dfxswiss', %s,"
            f" false, false, false, 'develop', {DIGEST}, 1, %s, %s, 'delivery')",
            (REPO, now, now),
        )
        run(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
            " head_sha, created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by,"
            " responsible_task)"
            f" SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', true,"
            f" CASE WHEN n > %s THEN 'open' ELSE 'merged' END, 'develop', 'feature', {_sha('n')},"
            " %s::timestamptz - interval '90 days', %s, CASE WHEN n > %s THEN NULL WHEN n > %s"
            "   THEN %s::timestamptz - n * interval '10 seconds' ELSE %s::timestamptz - interval '30 days' END,"
            " 'draft', true, false, false, %s, 'reconcile', %s FROM generate_series(1, %s::integer) n",
            (ORG, repo, ENDED, now, now, ENDED, ENDED - RECENT, now, now, now, TASK, ENDED + OPEN),
        )
        run(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            f" built_at, source_read_at) SELECT %s, n, %s, {_sha('n')}, 'develop', jsonb_build_object('fork', false,"
            " 'heavy_rows_v2', 'success',"
            " 'after_pulls', (SELECT jsonb_agg(k) FROM generate_series(1, %s::integer) k)), true, %s, %s"
            " FROM generate_series(1, %s::integer) n",
            (repo, ORG, holds.NUMBERS_MAX, now, now, ENDED + OPEN),
        )
        run(
            "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at, ended_at, ended_by)"
            " SELECT id, org_id, 'dev-one', %s, %s, gen_random_uuid() FROM hub.core_pull",
            (now, now),
        )
        run(
            "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, started_by, state, commit_sha, number,"
            f" created_at, ended_at) SELECT gen_random_uuid(), %s, %s, {_sha('n')}, gen_random_uuid(), 'done',"
            f" {_sha('n')}, n, %s, %s FROM generate_series(1, %s::integer) n",
            (ORG, repo, now, now, ENDED + OPEN),
        )
        # the hub's own intents (each with its claim and its outcome) and, beside them, as many statuses
        run(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            f" recorded_at) SELECT gen_random_uuid(), %s, %s, %s, {_sha('n %% %s')},"
            " CASE WHEN n %% 2 = 0 THEN 'status' ELSE 'ci_dispatch' END, encode(sha256(('i' || n)::bytea), 'hex'),"
            ' \'live\', \'{"records": "true", "cycle": "0"}\', %s::timestamptz - n * interval \'1 second\''
            " FROM generate_series(1, %s::integer) n",
            (ORG, repo, NUMBER, HEADS, now, 2 * ROWS),
        )
        run(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) SELECT gen_random_uuid(), %s,"
            " encode(sha256(('i' || n)::bytea), 'hex'), o, %s FROM generate_series(1, %s::integer) n,"
            " unnest(ARRAY['claimed', 'done']) o",
            (ORG, now, 2 * ROWS),
        )
        # the intents of the other open pull requests, and those of a page of ended ones from before their end
        run(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            f" recorded_at) SELECT gen_random_uuid(), %s, %s, n, {_sha('n')}, 'review_1',"
            " encode(sha256(('o' || n || ':' || k)::bytea), 'hex'), 'shadow', '{}', %s::timestamptz"
            "   - CASE WHEN n <= %s THEN interval '30 days' ELSE interval '0' END"
            " FROM generate_series(1, %s::integer) n, generate_series(1, 40) k WHERE n <= %s OR n > %s",
            (ORG, repo, now, parity_store.PAGE, ENDED + OPEN, parity_store.PAGE, NUMBER),
        )
        # the read changes of the pull request among as many again it does not read
        run(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " SELECT gen_random_uuid(), %s, %s, %s, %s::timestamptz - n * interval '1 second',"
            " CASE WHEN n %% 2 = 0 THEN 'ci' WHEN n %% 8 = 3 THEN 'mergeable' WHEN n %% 4 = 1"
            " THEN 'head' ELSE 'draft' END,"
            f" CASE WHEN n %% 4 = 1 THEN {_sha('n %% %s')} ELSE 'true' END,"
            f" CASE WHEN n %% 4 = 1 THEN {_sha('(n + 1) %% %s')} ELSE 'false' END, 'reconcile'"
            " FROM generate_series(1, %s::integer) n",
            (ORG, repo, NUMBER, now, HEADS, HEADS, 2 * ROWS),
        )
        # and the changes of the ended ones, each fifth of another head
        run(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " SELECT gen_random_uuid(), %s, %s, 1 + n %% %s, %s::timestamptz - n * interval '1 second',"
            f" CASE WHEN n %% 5 = 0 THEN 'head' ELSE 'ci' END, {_sha('n + 1000000')}, {_sha('n + 1000001')},"
            " 'reconcile' FROM generate_series(1, %s::integer) n",
            (ORG, repo, ENDED, now, CHANGED),
        )
        # and those that went back and forth between two heads, once a minute
        run(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " SELECT gen_random_uuid(), %s, %s, p, %s::timestamptz - k * interval '1 minute', 'head',"
            f" {_sha('1 + (k + 1) %% 2')}, {_sha('1 + k %% 2')}, 'reconcile'"
            " FROM unnest(%s::integer[]) p, generate_series(1, %s::integer) k",
            (ORG, repo, now, MOVING, MOVES),
        )
        run(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " VALUES (gen_random_uuid(), %s, %s, %s, %s, 'head', %s, %s, 'reconcile')",
            (ORG, repo, MOVING[WHOLE - 1], now, BETWEEN[1], LAST),
        )
        run(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " SELECT gen_random_uuid(), %s, %s, p, %s::timestamptz - k * interval '1 minute', 'reopened', 'closed',"
            " 'open', 'reconcile' FROM unnest(%s::integer[]) p, generate_series(1, %s::integer) k",
            (ORG, repo, now, MOVING, REOPENED),
        )
        run(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) SELECT md5('r' || n)::uuid, %s, %s, %s,"
            f" CASE WHEN n <= %s THEN %s ELSE n END, 'review', {_sha('n')}, gen_random_uuid(), %s, %s, 1 + n %% 2, 1,"
            " ARRAY['model-a'], 0, 0, 0 FROM generate_series(1, %s::integer) n",
            (ORG, WG, repo, ROWS, NUMBER, TASK, now, 10 * ROWS),
        )
        run(
            "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects,"
            " model_read, author, at, read_at) SELECT gen_random_uuid(), %s, %s, %s, md5('r' || n)::uuid, 1 + n %% 2,"
            f" {_sha('n %% %s')}, 'no_defect', 0, true, 'dev-one', %s, %s FROM generate_series(1, %s::integer) n",
            (ORG, repo, NUMBER, HEADS, now, now, ROWS),
        )
        run(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " SELECT gen_random_uuid(), %s, %s, %s, CASE WHEN n %% 50 = 0 THEN %s ELSE md5('l' || n)::uuid END,"
            " gen_random_uuid(), 'commented', 'operation', %s FROM generate_series(1, %s::integer) n",
            (ORG, repo, NUMBER, TASK, now, ROWS),
        )
        run(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
            " status_at, rank) SELECT md5('l' || n)::uuid, %s, %s, gen_random_uuid(), 'idle', %s, %s, %s, 1 + n, %s,"
            " 'a' FROM generate_series(1, %s::integer) n",
            (ORG, WG, now, now, now, now, ROWS),
        )
        run(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " SELECT gen_random_uuid(), %s, %s, n, %s, gen_random_uuid(), 'created', 'operation', %s"
            " FROM generate_series(1, %s::integer) n",
            (ORG, repo, TASK, now, ROWS),
        )
        run(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " SELECT gen_random_uuid(), %s, %s, n, md5('t' || k)::uuid, gen_random_uuid(), 'created', 'operation', %s"
            " FROM generate_series(1, %s::integer) n, generate_series(1, %s::integer) k",
            (ORG, repo, now, ROWS, RIVALS),
        )
        run(
            "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, wg_id)"
            " SELECT md5('t' || k)::uuid, 'coordinator', 1, 'on', gen_random_uuid(), 'web', %s, %s"
            " FROM generate_series(1, %s::integer) k",
            (now, WG, RIVALS),
        )
        run(
            "INSERT INTO hub.task_transition (task_id, seq, state, at) SELECT %s, n, CASE WHEN n %% 2 = 0 THEN 'closed'"
            " ELSE 'idle' END, %s FROM generate_series(1, %s::integer) n",
            (TASK, now, 2 * STOPPED),
        )
        run(
            "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, text,"
            f" ordered_at) SELECT gen_random_uuid(), CASE WHEN n <= %s THEN p.id ELSE gen_random_uuid() END, %s, %s,"
            f" {_sha('n %% %s')}, {_sha('n')}, 'develop', 'taken', repeat('Invented. ', 100), %s"
            " FROM generate_series(1, %s::integer) n, hub.core_pull p WHERE p.number = %s",
            (ROWS, ORG, TASK, HEADS, now, 10 * ROWS, NUMBER),
        )
        run(
            "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
            " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, merged_by, auto_merge,"
            f" declared_switches, text_digest, fact_digest, seq, as_of, written_at, source) SELECT n, 'dfxswiss', 70,"
            f" n, 'open', false, true, 'feature', {_sha('n')}, 70, 'develop', {_sha('1')}, '{{}}', '{{}}', %s,"
            f" 'dev-one', false, '{{}}', {DIGEST}, {DIGEST}, 1, %s, %s, 'delivery'"
            " FROM generate_series(1, %s::integer) n",
            (now, now, now, ENDED + OPEN),
        )
        run(
            "INSERT INTO hub.gh_pull_event (id, pull_id, owner, repository_id, number, action, at, actor_id,"
            " actor_login, seq, written_at, source) SELECT gen_random_uuid(), %s, 'dfxswiss', 70, %s,"
            " CASE WHEN n %% 2 = 0 THEN 'labeled' WHEN n %% 4 = 1 THEN 'converted_to_draft' ELSE 'ready_for_review'"
            " END, %s::timestamptz - n * interval '1 second', 1, 'dev-one', n, %s, 'delivery'"
            " FROM generate_series(1, %s::integer) n",
            (NUMBER, NUMBER, now, now, 2 * ROWS),
        )
        # six light runs of each head of the pull request beside twenty of other workflows, and those of other heads
        run(
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
            " status, conclusion, linked_numbers, created_at, event, owner, fact_digest, seq, as_of, written_at,"
            f" source) SELECT h * 100 + k, 70, {_sha('h')}, 1, CASE WHEN k <= 6"
            " THEN '.github/workflows/platform-static.yml' ELSE '.github/workflows/heavy-' || k || '.yml' END, 1,"
            f" 'completed', 'success', '{{}}', %s, 'workflow_dispatch', 'dfxswiss', {DIGEST}, 1, %s, %s, 'delivery'"
            " FROM generate_series(0, %s::integer) h, generate_series(1, 26) k",
            (now, now, now, 10 * HEADS),
        )
        # reasons of each head, of which each tenth is open, and of the same number of other heads
        run(
            "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
            " closed_seq, head_sha, owner) SELECT gen_random_uuid(), 'workflow_run', n, 70, 'failed', 1, %s,"
            " CASE WHEN n %% 10 = 0 THEN NULL ELSE %s::timestamptz END, CASE WHEN n %% 10 = 0 THEN NULL ELSE 2 END,"
            f" {_sha('n / 10 %% %s')}, 'dfxswiss' FROM generate_series(1, %s::integer) n",
            (now, now, 2 * HEADS, 100 * ROWS),
        )
        run(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
            " idempotency_key, state, merge_sha, created_at, updated_at, ended_at)"
            " SELECT gen_random_uuid(), %s, %s, %s,"
            f" CASE WHEN n <= %s THEN %s ELSE n END, 'develop', {_sha('n %% %s')}, 'hub', 'auto_merge',"
            f" 'invented-' || n, 'merged', {_sha('n')}, %s, %s, %s FROM generate_series(1, %s::integer) n",
            (ORG, WG, REPO, ROWS, NUMBER, HEADS, now, now, now, 10 * ROWS),
        )
        run(
            "INSERT INTO hub.hub_start (id, kind, at, version, commit_sha) SELECT gen_random_uuid(),"
            " CASE WHEN n %% 2 = 0 THEN 'start' ELSE 'stop' END, %s::timestamptz - n * interval '1 minute', '1',"
            " 'unknown' FROM generate_series(1, %s::integer) n",
            (now, 50 * parity_led.STARTS_MOST),
        )
        # the coordinator's rows of the task, the repository's earlier results, and the rest of the audit
        run(
            "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, target_kind, target_id, detail,"
            " prev_hash, hash) SELECT h.seq + n, %(now)s, 'hub', CASE n %% 10 WHEN 0 THEN 'task.mode_driver'"
            " WHEN 1 THEN 'pr.parity' WHEN 2 THEN 'task.mode_off' WHEN 3 THEN 'workgroup.hub_leads'"
            "   ELSE 'read.org.audit' END, 'ok', %(org)s, %(wg)s,"
            " 'task', CASE n %% 10 WHEN 0 THEN %(task)s::text WHEN 1 THEN %(repo)s::text WHEN 2 THEN %(task)s::text"
            "   ELSE gen_random_uuid()::text END,"
            " CASE n %% 10 WHEN 0 THEN jsonb_build_object('mode', 'coordinator', 'step', 'review_1', 'job', 'review_1',"
            f"   'head', {_sha('n %% %(heads)s')}) WHEN 1 THEN jsonb_build_object('event', 'compared', 'day',"
            "   '2026-11-20') WHEN 2 THEN jsonb_build_object('mode', 'coordinator') ELSE '{}'::jsonb END,"
            " CASE WHEN n = 1 THEN h.hash ELSE encode(sha256((h.seq + n - 1)::text::bytea), 'hex') END,"
            " encode(sha256((h.seq + n)::text::bytea), 'hex')"
            " FROM (SELECT coalesce(max(seq), 0) AS seq, (SELECT hash FROM hub.audit ORDER BY seq DESC LIMIT 1) AS hash"
            "   FROM hub.audit) h, generate_series(1, %(count)s::integer) n",
            {"now": now, "org": ORG, "wg": WG, "task": TASK, "repo": repo, "heads": HEADS, "count": AUDIT},
        )
    return repo


def _each_call(label: str, call: Callable[[], object]) -> None:
    taken = []
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        taken.append(took * 1000)
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
    print(f"{label}: longest {max(taken):.1f} ms, median {sorted(taken)[CALLS // 2]:.1f} ms")


class Watched:
    """A connection on which each single statement keeps the bound."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection, self.taken, self.found = connection, list[float](), list[Any]()

    def execute(self, statement: str, params: Sequence[Any]) -> Watched:
        started = time.perf_counter()
        self.found = self.connection.execute(statement, params).fetchall()
        self.taken.append((time.perf_counter() - started) * 1000)
        assert self.taken[-1] <= 1000 * BOUND, f"page {len(self.taken)} took {self.taken[-1]:.1f} ms (ADR-1191)"
        return self

    def fetchall(self) -> list[Any]:
        return self.found


def _check_moves(writer: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """The heads of a task's pull requests are read whole over their pages, also the one its last change came to, and
    one pull request more is too many. A page reads what it returns, by the index alone, also where nobody ever had the
    head in question."""
    first, minute = MOVING[0], timedelta(minutes=1)
    links = [(number, now, repo, None) for number in MOVING]
    for _ in range(CALLS // 4):
        watched = Watched(writer)
        beside, times, ends = parity_store._beside(watched, (repo, first), links[:WHOLE])
        assert len(watched.taken) == 1 + parity_store.MOVES // parity_store.ROWS
        print(f"heads of {WHOLE} pull requests: longest of {len(watched.taken)} {max(watched.taken):.1f} ms")
    assert {reopened for _, reopened in ends.values()} == {now - minute}
    assert len(ends) == WHOLE
    assert all(ended is not None for ended, _ in ends.values())
    one, two = (times[sha, None] for sha in BETWEEN)
    assert one == [(now - k * minute, now - (k - 1) * minute) for k in range(MOVES, 0, -2)]
    assert two == [
        (parity.EVER, now - MOVES * minute),
        *((now - k * minute, now - (k - 1) * minute) for k in range(MOVES - 1, 1, -2)),
        (now - minute, None),
    ]
    assert beside[BETWEEN[0]] == beside[BETWEEN[1]] == {*MOVING[1:WHOLE]}
    assert (beside[LAST], times[LAST, MOVING[WHOLE - 1]]) == ({MOVING[WHOLE - 1]}, [(now, None)])
    assert "0" * 40 not in beside
    for many in (links[: WHOLE + 1], links):
        watched = Watched(writer)
        with pytest.raises(parity_store.TooMany):
            parity_store._beside(watched, (repo, first), many)
        assert len(watched.taken) <= 2 + parity_store.MOVES // parity_store.ROWS
    closes = "\n".join(r[0] for r in writer.execute("EXPLAIN " + parity_store.NEWEST_HEADS, (repo, MOVING, 201)))
    assert "core_pull_change_cycle" in closes, closes
    plan = "\n".join(row[0] for row in writer.execute("EXPLAIN " + parity_store.HOLDERS, _page(repo, MOVING)))
    assert "core_pull_change_head" in plan, plan
    assert not [step for step in ("Unique", "Aggregate", "Sort", "Seq Scan") if step in plan], plan


def _page(repo: UUID, numbers: list[int], after: datetime = parity.EVER) -> tuple[Any, ...]:
    """The parameters of a page of the changes of the heads after a time."""
    each = len(numbers)
    return (numbers, [after] * each, [UUID(int=0)] * each, repo, parity_store.ROWS, parity_store.ROWS)


@pytest.mark.timing
def test_every_statement_of_the_comparison_stays_within_the_maximum(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(migrated_db, clock)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    now = clock()
    pull, most = (repo, NUMBER), parity_store.ROWS + 1
    light = [".github/workflows/platform-static.yml", ".github/workflows/platform-pr-check.yml"]
    every = [f"{number:040x}" for number in range(HEADS)]
    heads = every[: parity_store.HEADS]
    held, whole = [*range(1, parity_store.PLACES), NUMBER], parity_store.ROWS
    pull_id = writer.execute(parity_store.PULL, pull).fetchall()[0][1]
    back = now - timedelta(days=parity_store.BACK + 1)
    page = parity_store.PAGE
    jobs = parity_store.JOB_ROWS
    further = -writer.execute(parity_store.JOBS, (-parity_store.MOST, jobs, TASK)).fetchall()[-1][0]
    results, starts, changes = parity_store.RESULTS, parity_led.STARTS_MOST + 1, parity_led.CHANGES_MOST + 1
    old = -writer.execute("SELECT max(seq) FROM hub.audit").fetchall()[0][0]
    led, long = (back, now, sorted(parity_led.PROOFS), ORG, WG), now - timedelta(days=30)
    # each statement with its parameters and the rows it must find, so none is measured on an empty read
    timed: tuple[tuple[str, str, tuple[Any, ...], int], ...] = (
        ("repositories", parity_store.REPOS, (), 1),
        ("earlier results", parity_store.EARLIER, (ORG, str(repo), -parity_store.MOST, 0, results), results),
        ("results of long ago", parity_store.EARLIER, (ORG, str(repo), old + AUDIT // 2, 0, results), results),
        ("newer results", parity_store.EARLIER, (ORG, str(repo), -parity_store.MOST, old, results), 0),
        ("changes of the setting", parity_led.CHANGES, (ORG, WG, changes), changes),
        ("starts and stops", parity_led.PROCESSES, (now, now, starts), 2),
        ("starts and stops of long", parity_led.PROCESSES, (long, long, starts), starts),
        ("position", parity_led.POSITION, (ORG, now), 1),
        ("newest proof", parity_led.NEWEST_PROOF, (*led, parity_store.MOST, parity_led.ROWS), 1),
        ("oldest proof", parity_led.OLDEST_PROOF, (*led, 0, parity_led.ROWS), 1),
        ("open pull requests", parity_store.OPEN, (repo, 0, now, page), page),
        ("ended pull requests", parity_store.ENDED, (*[back] * 4, parity.EVER, repo, 0, repo, now, page), page),
        ("newly ended pull requests", parity_store.ENDED, (*[back] * 4, back, repo, 0, repo, now, page), page),
        ("pull request", parity_store.PULL, pull, 1),
        ("intents", parity_store.INTENTS, (*pull, most), ROWS),
        ("statuses", parity_store.STATUSES, (*pull, every, most), ROWS),
        ("changes", parity_store.CHANGES, (*pull, most), ROWS),
        ("reviews", parity_store.REVIEWS, (*pull, most), ROWS),
        ("tasks", parity_store.TASKS, (*pull, *pull, most), ROWS - ROWS // 50 + 1),
        ("coordinator's rows", parity_store.JOBS, (-parity_store.MOST, jobs, TASK), jobs),
        ("coordinator's earlier rows", parity_store.JOBS, (further, jobs, TASK), jobs),
        ("ends of the coordinator's drive", parity_store.STOPS, (TASK, most, TASK), most + STOPPED),
        ("pull requests of the task", parity_store.LINKS, (TASK, most), ROWS),
        ("newest heads", parity_store.NEWEST_HEADS, (repo, held, most), parity_store.PLACES),
        ("those reopened often", parity_store.NEWEST_HEADS, (repo, MOVING, most), parity_store.PLACES),
        ("holders of the heads", parity_store.HOLDERS, _page(repo, held), whole),
        ("holders that moved often", parity_store.HOLDERS, _page(repo, MOVING), whole),
        ("their later page", parity_store.HOLDERS, _page(repo, MOVING, now - timedelta(minutes=MOVES // 2)), whole),
        ("auto-fix orders", parity_store.FIXES, (pull_id, most), ROWS),
        ("GitHub's events", parity_store.MIRRORED, (70, NUMBER, "dfxswiss", most), ROWS),
        ("heads with a reason", parity_store.UNSETTLED, (heads, 70, "dfxswiss", most), parity_store.HEADS),
        ("workflow runs", parity_store.RUNS, (70, heads, "dfxswiss", light, most), 6 * parity_store.HEADS),
        ("other pull requests", parity_store.OTHERS, (70, heads, "dfxswiss", NUMBER, most), parity_store.HEADS - 1),
        ("merged requests", parity_store.MERGED, (ORG, REPO, NUMBER, most), ROWS),
    )
    assert {statement for _, statement, _, _ in timed} == set(parity_store.STATEMENTS)
    for label, statement, params, expected in timed:
        assert len(writer.execute(statement, params).fetchall()) == expected, label
        read = partial(writer.execute, statement, params)
        _each_call(label, lambda read=read: read().fetchall())  # type: ignore[misc]
    _each_call("mirror position", lambda: writer.execute(ci.POSITION).fetchone())
    _each_call("mirror repository", lambda: writer.execute(mirror_runs.REPOSITORY, (REPO, "dfxswiss")).fetchone())
    _each_call("trusted workflows", lambda: dispatch.trusted_in(writer, *pull))
    _check_moves(writer, repo, now)

    shown = parity_store.Repo(repo, ORG, REPO, REPO, WG)
    cases = [
        (n, parity.Case(kind, heads[n % len(heads)], now, result, parity.NO_INTENT))
        for n in range(1, parity_store.LISTED + 1)
        for kind in parity.KINDS
        for result in parity.RESULTS
    ]
    unread = list(range(1, parity_store.LISTED + 1))

    def record() -> None:
        rows = parity_store.rows_of(shown, date(2026, 11, 20), now, cases, judged=1, unread=unread)
        with writer.transaction():
            append_audits(writer, rows)

    _each_call("a day's rows", record)
