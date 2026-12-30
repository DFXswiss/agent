"""U-HUB-prflow ci_status (timing, ADR-1191): every statement of the job `prflow.ci_status` stays within the maximum on
each single call, on a real PostgreSQL, at a volume above the core repositories' real one.

Seeded: `PULLS` open pull requests with their kept facts, a stored entry, `STARTS` recorded starts each with a claim and
an outcome, `RUNS` runs of the mirror, two review records on every head and two tasks, one in the mode `coordinator`
that keeps the state of `OTHERS` more pull requests and as many hand-backs; `CLOSED` closed ones alike but
for the tasks, one a minute, of each ten one with an entry that still waits for a run, one that ended without any, one
that ended without that of one workflow and one whose last write failed; `KEPT` entries of heads left behind, of which
`LEFT` still say that they run. The newest start of every second open one is the last of more refusals by the rate limit
than its budget, that of the others was never sent, so both looks of `Start.last` are read. Every open one has `CHANGES`
changes in the reader's feed, `REOPENED` of them reopenings, and its starts are of that open cycle. The starts of one
pull request lie `SPREAD` before those of the one before, and all are of one branch.
The runs of the first page of heads have their stored delivery with a body of `BODY` bytes.

Measured, each call and never an average: a page of the heads (`_HEADS`) from the start and from the middle, who leads a
page (`_LEADS`), the heads left behind (`_LEFT`), the last heads of the pull requests that ended whose entry waits or
whose write failed (`_ENDED`) and those whose entry ended without a run (`_FOLLOWED`), the runs of a page of heads
(`_RUNS`), what the titles of a page of runs name (`_TITLES`) and the starts of other heads that may have made each of
them (`_STRAYS`), and the store of a posted and of a failed entry (`_POSTED`, `_FAILED`). The test marked `timing`
measures; the test of every run holds the same answers and plans at the volumes `PLANNED` without a clock."""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import machine
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum
from agent_hub.mergepolicy import inputs
from agent_hub.prflow import checkrun, cistatus, store
from agent_hub.prflow.plan import LIMITED_TRIES
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
CALLS = 20
PULLS = 3_000
CLOSED = 30_000
STARTS = 3
RUNS = 4
KEPT = 50_000
LEFT = 500
OTHERS = 25
"""More pull requests than any task had open at once on 2026-12-26 (21, read from the audit)."""
CHANGES = 100
"""The changes of each open pull request in the reader's feed (`hub.core_pull_change`), every 20th a reopening, as in
`test_shadow_timing.py`."""
REOPENED = CHANGES // 20
PLANNED = {"PULLS": 600, "CLOSED": 3_000, "KEPT": 4_500, "CHANGES": 40, "REOPENED": 2}
"""The volumes of the test of every run, each of the constant of its name: more than two pages of open pull requests, of
closed ones more than the day the job looks back, and enough rows that the planner reads by the same indexes."""
SPREAD = timedelta(seconds=18)
"""Three starts every 18 s are 600 an hour, and with the repeated ones about 1,400 for the newest 200."""
BODY = 20_000
ORG = UUID("01930000-0000-7000-8000-000000000005")
FULL_NAME = "invented-org/invented-volume"
SHA = "lpad(to_hex(n), 40, '0')"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_change",
    "hub.core_pull_facts",
    "hub.core_pull_intent",
    "hub.core_pull_intent_run",
    "hub.core_head_light",
    "hub.core_pull_task",
    "hub.task",
    "hub.task_mode",
    "hub.pull_record",
    "hub.core_review",
    "hub.gh_repo",
    "hub.gh_workflow_run",
    "hub.github_delivery_raw",
)


def _seed(owner: psycopg.Connection[Any], clock: FixedClock) -> UUID:
    now = clock()
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        (repo, ORG, FULL_NAME),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', true,"
        " CASE WHEN n > %s THEN 'closed' ELSE 'open' END, 'develop', 'feature', " + SHA + ", %s, %s,"
        " CASE WHEN n > %s THEN %s::timestamptz - (n - %s) * interval '1 minute' END, 'draft', true, false, false, %s,"
        " 'reconcile' FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, PULLS, now, now, PULLS, now, PULLS, now, PULLS + CLOSED),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, n, %s, " + SHA + ", 'develop',"
        ' \'{"fork": false, "heavy_rows_v2": "success"}\', true, %s, %s'
        " FROM generate_series(1, %s::integer) AS n",
        (repo, ORG, now, now, PULLS),
    )
    # the change feed of each open one: mostly CI and comment changes, every 20th a reopening, the next a draft
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " SELECT gen_random_uuid(), %s, %s, n, %s::timestamptz - (k * interval '1 minute'),"
        " CASE WHEN k %% 20 = 0 THEN 'reopened' WHEN k %% 20 = 1 THEN 'draft' WHEN k %% 2 = 0 THEN 'ci'"
        "   ELSE 'comment' END,"
        " CASE WHEN k %% 20 = 0 THEN 'open' WHEN k %% 40 = 1 THEN 'true' WHEN k %% 20 = 1 THEN 'false' ELSE 'x' END,"
        " 'reconcile' FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, repo, now, PULLS, CHANGES),
    )
    # the starts of the head and one of another head of each pull request
    detail = json.dumps({"records": "true", "cycle": str(REOPENED)})
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, n, lpad(to_hex(CASE WHEN k = 1 THEN n + 1000000 ELSE n END), 40, '0'),"
        " 'ci_dispatch', encode(sha256((n || '-' || k)::bytea), 'hex'), 'live', %s::jsonb, %s - n * %s"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, repo, detail, now, SPREAD, PULLS + CLOSED, STARTS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256((n || '-' || k)::bytea), 'hex'), outcome, %s - n * %s"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k,"
        " unnest(ARRAY['claimed', 'done']) AS outcome",
        (ORG, now, SPREAD, PULLS + CLOSED, STARTS),
    )
    owner.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (70, 'invented-org', 70, 'invented-org', %s, false,"
        " false, false, 'develop', %s, 1, %s, %s, 'delivery')",
        (FULL_NAME, b"\x00" * 32, now, now),
    )
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,"
        " conclusion, linked_numbers, created_at, event, owner, fact_digest, seq, as_of, written_at, source,"
        " head_branch)"
        " SELECT n * 10 + k, 70, " + SHA + ", 1, '.github/workflows/' || CASE WHEN k = 1 THEN 'ci' ELSE 'heavy-' || k"
        " END || '.yml', n * 10 + k, 'completed', 'failure', '{}', %s, 'workflow_dispatch', 'invented-org',"
        " sha256(n::text::bytea), n, %s, %s, 'delivery', 'feature'"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (now, now, now, PULLS + CLOSED, RUNS),
    )
    # the delivery that wrote the runs of each of the first heads, its title far behind as in a real one
    owner.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, headers, body, size, digest,"
        " received_at) SELECT n, 'volume-' || n, gen_random_uuid(), 'workflow_run', '{}', b.body,"
        " octet_length(b.body), sha256(b.body), %s FROM generate_series(1, %s::integer) AS n, LATERAL (SELECT"
        ' convert_to(\'{"filler": "\' || repeat(md5(n::text), %s) || \'", "display_title": "check for \' || '
        + SHA
        + " ||"
        " '\"}', 'UTF8') AS body) b",
        (now, cistatus.PAGE, BODY // 32),
    )
    # a review record of each run on every head, with its review row (`records.store.decide_review`)
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) SELECT " + V7 + ", p.org_id, %s, p.repo_id, p.number, 'review',"
        " p.head_sha, %s, %s, %s, k, 1, ARRAY['model-a'], 0, 0, 0"
        " FROM hub.core_pull p CROSS JOIN generate_series(1, 2) AS k",
        (uuid7(), uuid7(), uuid7(), now),
    )
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author,"
        " at, read_at) SELECT " + V7 + ", x.org_id, x.repo_id, x.number, x.id, x.run, x.head_sha, 'no_defect', 0,"
        " 'dev-one', x.at, x.at FROM hub.pull_record x"
    )
    owner.execute(
        "INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, state, description, target_url,"
        " run_id, posted_at) SELECT %s, " + SHA + ", %s, n, '{ci.yml}', CASE WHEN n > %s THEN 'pending' ELSE 'success'"
        " END, 'runs', 'https://github.com/invented-org/invented-volume/actions/runs/1', n * 10 + 1, %s"
        " FROM generate_series(1, %s::integer) AS n",
        (repo, ORG, KEPT - LEFT, now, KEPT),
    )
    owner.execute(
        "UPDATE hub.core_head_light SET state = 'pending', run_id = NULL WHERE number > %s AND number <= %s"
        " AND number %% 10 = 0",
        (PULLS, PULLS + CLOSED),
    )
    # and as many each that ended without any run, and without the run of one workflow
    owner.execute(
        "UPDATE hub.core_head_light SET state = 'error', run_id = CASE WHEN number %% 10 = 1 THEN run_id END,"
        " description = CASE WHEN number %% 10 = 1 THEN %s ELSE %s END WHERE number > %s AND number <= %s"
        " AND number %% 10 IN (1, 2)",
        (f"{cistatus.MISSING}ci.yml", cistatus.UNRUN, PULLS, PULLS + CLOSED),
    )
    # and as many whose last write failed
    owner.execute(
        "UPDATE hub.core_head_light SET state = 'failure', tries = 1, failure = 'held:unreachable'"
        " WHERE number > %s AND number <= %s AND number %% 10 = 3",
        (PULLS, PULLS + CLOSED),
    )
    # the newest starts of the open ones: more than the rate limit's budget on the even ones, one never sent on the odd
    newest = "'c' || n || '-' || k"
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, n, " + SHA + ", 'ci_dispatch',"
        f" encode(sha256(({newest})::bytea), 'hex'), 'live', %s::jsonb, %s - n * %s"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k WHERE n %% 2 = 0 OR k = 1",
        (ORG, repo, detail, now + timedelta(seconds=1), SPREAD, PULLS, LIMITED_TRIES + 1),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        f" SELECT gen_random_uuid(), %s, encode(sha256(({newest})::bytea), 'hex'), outcome, %s - n * %s"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k,"
        " unnest(ARRAY['claimed', 'refused:limited_github_403']) AS outcome WHERE n %% 2 = 0",
        (ORG, now + timedelta(seconds=1), SPREAD, PULLS, LIMITED_TRIES + 1),
    )
    # a task in the mode on each open pull request, whose driver state keeps `OTHERS` more pull requests beside it, and
    # a second task that only opened it
    task = "('01930000-0000-7000-900' || k || '-' || lpad(to_hex(n), 12, '0'))::uuid"
    pulls = " FROM generate_series(1, %s::integer) AS n, generate_series(1, 2) AS k"
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        f" SELECT {task}, %s, %s, %s, 'idle', %s, %s, %s" + pulls,
        (ORG, uuid7(), uuid7(), now, now, now, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        f" SELECT gen_random_uuid(), %s, %s, n, {task}, gen_random_uuid(), 'created', 'operation', %s" + pulls,
        (ORG, repo, now, PULLS),
    )
    state = machine.State(step=machine.OBSERVE, repo=FULL_NAME, since=now, wait_reason=machine.WORK_RUNNING).json(now)
    others = {f"{FULL_NAME}#{PULLS + CLOSED + n}": {**state, "number": PULLS + CLOSED + n} for n in range(OTHERS)}
    # and as many it handed back, each named by its place alone (`coordinator.store.handed_back`)
    others |= {f"{coordinator.HANDED}1:{n}": {**state, "repo": None, "number": None} for n in range(OTHERS)}
    owner.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
        f" SELECT {task}, 'coordinator', 1, 'on', %s, 'web', %s, jsonb_build_object('others', %s::jsonb ||"
        " jsonb_build_object(%s || '#' || n, %s::jsonb || jsonb_build_object('number', n, 'head', " + SHA + ")))"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, 1) AS k",
        (uuid7(), now, json.dumps(others), FULL_NAME, json.dumps(state), PULLS),
    )
    return repo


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
    slowest = 0.0
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        slowest = max(slowest, took)
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
    print(f"slowest {slowest * 1000:6.1f} ms  {label}")


def _heads_behind(
    writer: psycopg.Connection[Any], fetched: Callable[[str, dict[str, Any]], list[Any]], now: datetime
) -> None:
    """`_LEFT` from the start and from its second page, `_ENDED` and `_FOLLOWED` each over the whole day at once."""
    since = now - cistatus.FOLLOW
    left = {"since": since, "at": since, "limit": cistatus.PAGE}
    left |= {"repo": store.FIRST[0], "number": store.FIRST[1], "head": ""}
    page = fetched(cistatus._LEFT, left)
    assert len(page) == cistatus.PAGE
    _enters(writer.execute("EXPLAIN " + cistatus._LEFT, left).fetchall(), "core_head_light_running", "(posted_at > ")
    second = {**left, "at": page[-1][14], "repo": page[-1][1], "head": page[-1][4]}
    assert fetched(cistatus._LEFT, second)[0][4] > page[-1][4]
    _each_call("heads left behind, first page", lambda: fetched(cistatus._LEFT, left))
    _each_call("heads left behind, second page", lambda: fetched(cistatus._LEFT, second))

    ended = {**left, "until": now - cistatus.NO_RUN, "limit": 1_000}  # beyond the page, so the whole day is read
    ended |= {"missing": cistatus.MISSING}
    kinds = {cistatus._ENDED: {("pending", 0), ("failure", 1)}, cistatus._FOLLOWED: {("error", 0)}}
    for label, statement in (("wait", cistatus._ENDED), ("ended without a run", cistatus._FOLLOWED)):
        rows = fetched(statement, ended)
        assert 280 <= len(rows) <= 288
        assert {(row[8], row[12]) for row in rows} == kinds[statement]
        _each_call(f"last heads that {label}", partial(fetched, statement, ended))


def _runs_in_doubt(
    fetched: Callable[[str, dict[str, Any]], list[Any]], repo: UUID, heads: list[str], now: datetime
) -> None:
    """A page of runs whose title decides and one whose title says nothing, all made in the busiest minutes."""
    count = cistatus.TRACED
    ids = list(range(1, count + 1))
    asked: dict[str, Any] = {"ids": ids, "seqs": ids, "bytes": cistatus.TITLE_BYTES}
    titles = fetched(cistatus._TITLES, asked)
    assert {row[0]: row[1].startswith(b'"display_title": "check for ') for row in titles} == dict.fromkeys(ids, True)
    _each_call("titles of a page of runs", lambda: fetched(cistatus._TITLES, asked))
    asked |= {"repos": [repo] * count, "heads": heads[:count], "before": cistatus.MOVED + store.LIVE_WINDOW}
    asked |= {"moved": cistatus.MOVED, "skew": cistatus.SKEW, "made": [now - timedelta(minutes=5)] * count}
    for label, branch in (("its branch", "feature"), ("no branch", None)):
        asked["branches"] = [branch] * count
        assert {row[0] for row in fetched(cistatus._STRAYS, asked)} == set(ids)
        _each_call(
            f"starts that may have made a page of runs, {label}", partial(fetched, cistatus._STRAYS, dict(asked))
        )


def _statements(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    """Every statement of the job on the seeded volume, each run by `_each_call`; checked are the answers of the reads
    and the plans of the change feed in `_HEADS` and of the first page of `_LEFT`."""
    repo = _seed(owner, clock)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    now, timed = clock(), set()

    def fetched(statement: str, params: dict[str, Any]) -> list[Any]:
        timed.add(statement)
        return writer.execute(statement, params).fetchall()

    first = {"policy": inputs.KEY, "repo": store.FIRST[0], "number": store.FIRST[1], "limit": cistatus.PAGE}
    first |= {"tries": LIMITED_TRIES}
    middle = {**first, "repo": repo, "number": PULLS // 2}
    for label, params in (("first page", first), ("middle page", middle)):
        rows = fetched(cistatus._HEADS, params)
        assert len(rows) == cistatus.PAGE
        assert all(row[17] is not None and row[20] == "success" for row in rows)
        reads = writer.execute("EXPLAIN " + cistatus._HEADS, params).fetchall()
        _enters(reads, "core_pull_change_cycle", "(repo_id = p.repo_id)", "(number = p.number)", "(kind = 'reopened'")
        # all of the open cycle, by the count of the reopenings; the refused starts of the even ones are counted, those
        # never sent looked up
        assert all((row[26], row[27]) == (True, row[2] % 2 == 0) for row in rows)
        _each_call(f"heads, {label}", lambda params=params: fetched(cistatus._HEADS, params))  # type: ignore[misc]

    leads = {"repos": [repo] * cistatus.PAGE, "numbers": list(range(1, cistatus.PAGE + 1))}
    rows = fetched(cistatus._LEADS, leads)
    assert len(rows) == cistatus.PAGE
    assert all(row[3:8] == (True, "on", f"{row[1]:040x}", machine.OBSERVE, machine.WORK_RUNNING) for row in rows)
    _each_call("who leads a page", lambda: fetched(cistatus._LEADS, leads))

    _heads_behind(writer, fetched, now)

    heads = [f"{number:040x}" for number in range(1, cistatus.PAGE + 1)]
    runs = {
        "repos": [70] * len(heads),
        "heads": heads,
        "owners": ["invented-org"] * len(heads),
        "files": [".github/workflows/ci.yml"],
    }
    assert len(fetched(cistatus._RUNS, runs)) == cistatus.PAGE
    _each_call("runs of a page", lambda: fetched(cistatus._RUNS, runs))
    _runs_in_doubt(fetched, repo, heads, now)

    counter = iter(range(1, 10_000))

    def posted() -> None:
        timed.add(cistatus._POSTED)
        with writer.transaction():
            sha = f"{next(counter):040x}"
            url = "https://github.com/invented-org/invented-volume/actions/runs/2"
            said = ("pending", "runs", url, 2, now, cistatus.CHECK_RUN, 9_000_000_002, 0, None, None)
            writer.execute(cistatus._POSTED, (repo, sha, ORG, 7, ["ci.yml"], *said))

    def failed() -> None:
        timed.add(cistatus._FAILED)
        with writer.transaction():
            sha, again = f"{next(counter):040x}", now + timedelta(seconds=30)
            tried = (1, again, "held:unreachable", list(checkrun.GONE))
            writer.execute(cistatus._FAILED, (repo, sha, ORG, 7, ["ci.yml"], *tried))

    _each_call("a posted entry", posted)
    _each_call("a failed entry", failed)
    assert timed == set(cistatus.STATEMENTS)


@pytest.mark.usefixtures("planned")
def test_the_reads_of_the_job_answer_rightly_and_the_feed_and_the_heads_left_behind_are_read_by_index(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    """Every read by its answer; by its plan only the change feed in `_HEADS` and the first page of `_LEFT`. The two
    stores (`_POSTED`, `_FAILED`) only run without an error."""
    _statements(writer, owner, clock, migrated_db)


@pytest.mark.timing
def test_every_statement_of_the_job_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    _statements(writer, owner, clock, migrated_db)
