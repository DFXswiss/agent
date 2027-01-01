"""U-HUB-prflow shadow (timing, ADR-1191): every statement of the job `prflow.shadow` stays within the maximum on each
single call, on a real PostgreSQL, at a volume above the core repositories' real one.

The job runs outside every request, but each of its statements runs in a transaction of its own and holds rows a
request may need, so each one is bounded like a request's (ADR-1191 section 3). Seeded: `ENDED_OLD` closed pull
requests outside the window (E-66 keeps them; the candidates' read must not walk them) and `ENDED_NEW` closed within
it, both numbered below the `OPEN` open ones, and `PER_PULL` recorded intents of `HEADS` heads for each open pull
request. The plans of the two candidate reads must use the partial indexes `core_pull_open_number` and
`core_pull_ended`, and `CHANGES` changes of each open pull request in the reader's feed, whose reopened and draft rows
the view's open cycle and the shown transition read through `core_pull_change_cycle`, and `HEAD_CHANGES` head changes,
the heads the view left, read through `core_pull_change_head`. Every open one has `LINKS` links to closed tasks,
so the read whether a task leads it (`prflow.unled`) walks them all through `core_pull_task_pull`. Measured: both
candidate statements, the view, what was recorded, the shown transition, the insert of a pass's intents and the reads
of the start of the light checks (`prflow.start`), with a clean Review 1 on every open pull request, its records and its
starts (`_records`) - every call, never an average. The test marked `timing` measures; the test of every run holds
the same answers and plans at the volumes `PLANNED` without a clock.
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum
from agent_hub.prflow import events, start, store
from agent_hub.prflow.plan import Intent, intent_key
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.quiet import quiet

SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_facts",
    "hub.core_pull_intent",
    "hub.core_pull_change",
    "hub.core_check",
    "hub.task",
    "hub.core_pull_task",
)
"""The tables `_seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
RECORDED = ("hub.pull_record", "hub.core_review", "hub.core_pull_intent_run")
"""The tables `_records` fills besides them."""
BOUND = maximum.DEFAULT_SECONDS
CALLS = 20
OPEN = 3_000
ENDED_OLD = 20_000
ENDED_NEW = 50
PER_PULL = 40
HEADS = 4
CLOSED = ENDED_OLD + ENDED_NEW
"""The closed pull requests take the numbers below the open ones, as a repository's history does: a read of the open
candidates in the order of the unique key would step through all of them first."""
ORG = UUID("01930000-0000-7000-8000-000000000002")
CHANGES = 100
"""The changes of each open pull request in the reader's feed (`hub.core_pull_change`), every 20th a reopen."""
HEAD_CHANGES = 300
"""The head changes of each open pull request besides them, the heads it left (`View.left`): more than the
`LEFT_LIMIT` the read may take, so the bound of the statement is measured."""
CHECKS = 30
"""The check runs of each open head (`hub.core_check`): six skipped of the canceller, two of a light workflow and the
rest of a heavy suite, read through the table's unique key of the repository and head."""

LINKS = 5
"""The links of each open pull request, each to another closed task that created it: none leads it, and the read has
to look at every one."""
TASKS = 1_000
"""The closed tasks these links share: the trigger of a link takes a lock per task, and one statement links them all."""
PLANNED = {"OPEN": 300, "ENDED_OLD": 2_000, "CLOSED": 2_000 + ENDED_NEW, "TASKS": 200}
"""The volumes of the test of every run, each of the constant of its name: more than a page of open pull requests, and
enough rows that the planner reads by the same indexes. Each pull request keeps its `CHANGES` and `HEAD_CHANGES`."""


def _seed(owner: psycopg.Connection[Any], clock: FixedClock) -> UUID:
    repo = UUID(str(uuid7()))
    now = clock()
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        (repo, ORG),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', true,"
        " CASE WHEN n > %s THEN 'open' ELSE 'closed' END, 'develop', 'feature', lpad(to_hex(n), 40, '0'), %s, %s,"
        " CASE WHEN n > %s THEN NULL WHEN n > %s THEN %s::timestamptz ELSE %s::timestamptz END,"
        " 'draft', true, false, false, %s, 'reconcile' FROM generate_series(1, %s::integer) AS n",
        (
            ORG,
            repo,
            CLOSED,
            now,
            now,
            CLOSED,
            ENDED_OLD,
            now - timedelta(minutes=5),
            now - timedelta(days=30),
            now,
            CLOSED + OPEN,
        ),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'develop',"
        ' \'{"fork": false, "heavy_rows_v2": "success"}\', true, %s, %s'
        " FROM generate_series(%s::integer, %s::integer) AS n",
        (repo, ORG, now, now, CLOSED + 1, CLOSED + OPEN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, n, lpad(to_hex(n * 10 + h), 40, '0'), 'status',"
        " encode(sha256((n || ':' || h || ':' || k)::bytea), 'hex'), 'shadow', '{\"description\": \"x\"}',"
        " %s::timestamptz - (h * interval '1 hour') + (k * interval '1 second')"
        " FROM generate_series(%s::integer, %s::integer) AS n, generate_series(1, %s::integer) AS h,"
        " generate_series(1, %s::integer) AS k",
        (ORG, repo, now, CLOSED + 1, CLOSED + OPEN, HEADS, PER_PULL // HEADS),
    )
    # the change feed of each open pull request: mostly CI and comment changes, every 20th a reopen, the next a draft
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " SELECT gen_random_uuid(), %s, %s, n, %s::timestamptz - (k * interval '1 minute'),"
        " CASE WHEN k %% 20 = 0 THEN 'reopened' WHEN k %% 20 = 1 THEN 'draft' WHEN k %% 2 = 0 THEN 'ci'"
        "   ELSE 'comment' END,"
        " CASE WHEN k %% 20 = 0 THEN 'open' WHEN k %% 40 = 1 THEN 'true' WHEN k %% 20 = 1 THEN 'false' ELSE 'x' END,"
        " 'reconcile'"
        " FROM generate_series(%s::integer, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, repo, now, CLOSED + 1, CLOSED + OPEN, CHANGES),
    )
    # and the heads each open pull request left, newest last (`View.left`, read through `core_pull_change_head`)
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT gen_random_uuid(), %s, %s, n, %s::timestamptz - (k * interval '1 minute') + interval '1 second',"
        " 'head', lpad(to_hex(n * 1000 + k), 40, '0'), lpad(to_hex(n * 1000 + k - 1), 40, '0'), 'reconcile'"
        " FROM generate_series(%s::integer, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, repo, now, CLOSED + 1, CLOSED + OPEN, HEAD_CHANGES),
    )
    # the check runs of each open head (`store.read_pull` reads those not skipped): the canceller's skipped ones and
    # the runs of the light and the other workflows, as on a head of DFXswiss/agent
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT gen_random_uuid(), %s, %s, lpad(to_hex(n), 40, '0'), 'check_run',"
        " CASE WHEN k <= 6 THEN 'ci cancel' WHEN k <= 8 THEN 'platform-static' ELSE 'platform-runner' END,"
        " 'run ' || k, 'completed', CASE WHEN k <= 6 THEN 'skipped' ELSE 'success' END, n * 100 + k, %s"
        " FROM generate_series(%s::integer, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, repo, now, CLOSED + 1, CLOSED + OPEN, CHECKS),
    )
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, closed_at, created_at, state_at,"
        " last_activity_at) SELECT md5('task:' || n)::uuid, %s, %s, %s, 'closed', 'completed', %s, %s, %s, %s"
        " FROM generate_series(0, %s::integer) AS n",
        (ORG, ORG, ORG, now, now, now, now, TASKS - 1),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT gen_random_uuid(), %s, %s, n, md5('task:' || (n * %s::integer + k) %% %s::integer)::uuid,"
        " gen_random_uuid(), 'created', 'operation', %s"
        " FROM generate_series(%s::integer, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, repo, LINKS, TASKS, now, CLOSED + 1, CLOSED + OPEN, LINKS),
    )
    owner.execute(
        "ANALYZE hub.core_pull, hub.core_pull_facts, hub.core_pull_intent, hub.core_repo, hub.core_pull_change,"
        " hub.core_check, hub.task, hub.core_pull_task"
    )
    return repo


def _records(owner: psycopg.Connection[Any], repo: UUID, clock: FixedClock) -> None:
    """A clean Review 1 record with its review row for `HEADS` heads of each open pull request, the current one among
    them, and for the current head a marked start the hub claimed and carried out."""
    now = clock()
    each = (CLOSED + 1, CLOSED + OPEN)
    head = "lpad(to_hex(CASE WHEN h = 1 THEN n ELSE n * 10 + h END), 40, '0')"
    heads = "generate_series(%s::integer, %s::integer) AS n, generate_series(1, %s::integer) AS h"
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) SELECT md5(n || ':' || h)::uuid, %s, gen_random_uuid(), %s, n,"
        f" 'review', {head}, gen_random_uuid(), gen_random_uuid(), %s, 1, 1, ARRAY['model-one'], 0, 0, 0 FROM {heads}",
        (ORG, repo, now, *each, HEADS),
    )
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects,"
        " model_read, author, at, read_at) SELECT gen_random_uuid(), %s, %s, n, md5(n || ':' || h)::uuid, 1,"
        f" {head}, 'no_defect', 0, true, 'dev-one', %s, %s FROM {heads}",
        (ORG, repo, now, now, *each, HEADS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, n, lpad(to_hex(n), 40, '0'), 'ci_dispatch',"
        " encode(sha256(('start:' || n)::bytea), 'hex'), 'live',"
        " jsonb_build_object('records', 'true', 'cycle', %s::text), %s"
        " FROM generate_series(%s::integer, %s::integer) AS n",
        (ORG, repo, str(CHANGES // 20), now, *each),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), i.org_id, i.key, o, %s FROM hub.core_pull_intent i,"
        " unnest(ARRAY['claimed', 'done']) AS o WHERE i.repo_id = %s AND i.kind = 'ci_dispatch'",
        (now, repo),
    )
    owner.execute(
        "ANALYZE hub.pull_record, hub.core_review, hub.core_pull, hub.core_pull_intent, hub.core_pull_intent_run"
    )


@pytest.fixture
def planned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene and the call of the test of every run (ADR-3753): the volumes `PLANNED`, each statement once and no
    clock."""
    module = sys.modules[__name__]
    for name, value in PLANNED.items():
        monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(module, "_each_call", _once)
    monkeypatch.setattr(module, "quiet", _vacuumed)


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def _enters(plan: list[Any], index: str, *conditions: str) -> None:
    """Every scan of `index` in the rows of `plan` enters it by `conditions`: the line below the scan is its
    `Index Cond` and holds each of them, so a walk of the whole index that only names it fails."""
    lines = [str(row[0]) for row in plan]
    keys = [lines[number + 1] for number, line in enumerate(lines[:-1]) if re.search(rf"\b{index}\b", line)]
    assert keys != [], "\n".join(lines)
    for key in keys:
        assert key.strip().startswith("Index Cond: "), "\n".join(lines)
        assert [condition for condition in conditions if condition not in key] == [], "\n".join(lines)


def _once(_label: str, call: Callable[[], object]) -> None:
    call()


def _each_call(label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the job's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"


def _statements(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    """Every statement of the job on the seeded volume, its answers and its plans checked, each run by `_each_call`."""
    repo = _seed(owner, clock)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    now = clock()
    opened, ended = store.candidates(writer, 200, now)
    assert (len(opened), len(ended)) == (200, ENDED_NEW)
    assert opened[0] == (repo, CLOSED + 1)
    plan = writer.execute("EXPLAIN " + store._OPEN, (store.FIRST[0], store.FIRST[1], 200)).fetchall()
    _enters(plan, "core_pull_open_number", "(ROW(repo_id, number) > ")
    ended_plan = writer.execute("EXPLAIN " + store._ENDED, (now - store.ENDED_WINDOW, 200)).fetchall()
    _enters(ended_plan, "core_pull_ended", "(closed_at > ")
    _each_call("candidates", lambda: store.candidates(writer, 200, now))
    _each_call("candidates after", lambda: store.candidates(writer, 200, now, opened[-1]))
    middle = CLOSED + OPEN // 2
    pull = store.read_pull(writer, repo, middle)
    assert pull is not None
    assert pull.unled
    assert pull.view.previous_head is not None
    assert pull.view.cycle == CHANGES // 20
    assert len(pull.view.left) == events.LEFT_LIMIT
    assert pull.view.previous_head == pull.view.left[-1] == f"{middle * 1000 + 1:040x}"
    explain = writer.execute("EXPLAIN " + store._PULL, (events.LEFT_LIMIT, repo, middle)).fetchall()
    one = ("(repo_id = p.repo_id)", "(number = p.number)")
    _enters(explain, "core_pull_change_cycle", *one, "(kind = 'reopened'")
    _enters(explain, "core_pull_change_head", *one)
    runs = "core_check_repo_id_head_sha_kind_workflow_name_key"  # the head's runs, never a scan
    _enters(explain, runs, "(repo_id = p.repo_id)", "(head_sha = p.head_sha)")
    _enters(explain, "core_pull_task_pull", *one)  # the links of the one pull request
    _each_call("read_pull", lambda: store.read_pull(writer, repo, middle))
    _each_call("read_done", lambda: store.read_done(writer, pull))
    # the shown transition: no draft change after the instant, so the read walks every draft change of the pull request
    shown = (repo, middle, now - timedelta(days=30), "never")
    assert writer.execute(store._SHOWN, shown).fetchone() == (False,)
    shown_plan = writer.execute("EXPLAIN " + store._SHOWN, shown).fetchall()
    _enters(shown_plan, "core_pull_change_cycle", "(repo_id = ", "(number = ", "(kind = 'draft'")
    _each_call("shown", lambda: writer.execute(store._SHOWN, shown).fetchone())
    counter = iter(range(10_000))

    def record() -> None:
        attempt = str(next(counter))
        key = intent_key(pull.view.repo, middle, pull.view.head_sha, "status", attempt)
        with writer.transaction():
            store.record_new(writer, pull, [Intent("status", key, pull.view.head_sha, {"description": attempt})], now)

    _each_call("record", record)
    _start_calls(writer, owner, clock, migrated_db, pull)


def _start_calls(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    migrated_db: HubDatabase,
    pull: store.Pull,
) -> None:
    """The reads of the start of the light checks (`prflow.start`): every open pull request has a clean Review 1, first
    without a start and then with one (`_records`)."""
    repo, middle = pull.repo_id, pull.view.number
    # no review yet: every open pull request is asked whether a measuring run wrote it
    _each_call("unstarted without a review", lambda: store.unstarted(writer, 200))
    owner.execute(
        "UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect' WHERE repo_id = %s"
        " AND state = 'open'",
        (repo,),
    )
    owner.execute("ANALYZE hub.core_pull")
    quiet(migrated_db, *SEEDED)
    assert len(store.unstarted(writer, 200)) == 200
    _each_call("unstarted", lambda: store.unstarted(writer, 200))
    _records(owner, repo, clock)
    quiet(migrated_db, *SEEDED, *RECORDED)
    found = start.kept(writer, pull)
    assert found is not None
    assert found.review1 == "clean"
    _each_call("kept", lambda: start.kept(writer, pull))
    started = (str(pull.view.cycle), repo, middle, pull.view.head_sha)
    row = writer.execute(start._STARTED, started).fetchone()
    assert row is not None
    assert row[1:] == (True, False)
    _each_call("started", lambda: writer.execute(start._STARTED, started).fetchone())
    _enters(writer.execute("EXPLAIN " + start._MEASURED, started).fetchall(), "core_pull_change_head", "(number = ")
    _each_call("started of a measuring run", lambda: writer.execute(start._MEASURED, started).fetchone())


@pytest.mark.usefixtures("planned")
def test_every_statement_of_the_shadow_job_answers_rightly_and_its_planned_reads_enter_their_index(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    _statements(writer, owner, clock, migrated_db)


@pytest.mark.timing
def test_every_statement_of_the_shadow_job_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    _statements(writer, owner, clock, migrated_db)
