"""U-HUB-prflow live (timing, ADR-1191): every statement of the steps 3 to 5 of ADR-1661 stays within the maximum on
each single call, on a real PostgreSQL, at a volume above the core repositories' real one.

The jobs run outside every request, but each of their statements runs in a transaction that holds rows a request may
need, so each one is bounded like a request's (ADR-1191 section 3). Seeded: `PULLS` open pull requests with the hub's
facts of their heads and `LINKS` task links each; `OLD` live intents recorded before the window (E-66 keeps them; the
pending read must not walk them), `RUN` of the window that already ran and `PENDING` that did not, all on the heads of
the pull requests; every intent that ran has its claim and its outcome in `hub.core_pull_intent_run`. Measured, every
call and never an average: the pending read (its plan uses the index `core_pull_intent_recorded`), the claim check
`live._RAN`, a claim and an outcome (`live._RUN`), the pending read of `prflow.dispatch` (`dispatch._PENDING`, on the
partial index `core_pull_intent_start`) and its read of the trusted light workflows (`dispatch._TRUSTED`),
the pending read of `prflow.live` again beside those marked starts, which it walks past,
the newest status of a head (`live.NEWEST`), the hub's own re-run of a head (`live.RERAN`, `RUN` of them) and the
coordinator's states of a pull request (`live.ORDERED`, alone and with `live.LOCKED`, `TASKS` tasks with the mode), the
hub's own Ready of a pull request before a time (`facts.HUB_READY`, `READIES` of them), the earlier
starts that may have reached GitHub (`live.TRIED`, `RUN` of them on one head, with `store._DONE` of that head) and the
newest start of that head (`live.STARTS`), the second starts of lost light runs (`live.RESTARTED`, `RUN` of one head,
last of all and beside `HISTORY` more intents with their runs and `FEED` more changes),
the draft changes of a pull request since a Ready (`facts.DRAFT_CHANGES`, `CHANGES` of them among `OLD` changes),
the node ID (`live.NODE`) and the base's chain of pushes among `BRANCHES` listed branches (`live.LINEAR`) with the write
of that chain (`agent_hub.pulls.handoff.LINEAR`) and what orders the reads of a branch (`_branch_order`), the view the
revalidation reads (`store.read_pull`), what was
recorded with the runs (`store._DONE`), the assessor's facts (`facts._FACTS`, and `facts._FACTS_RECORDED` of the
switch `records_decide`) and the workgroup of the merge handoff
(`handoff._WORKGROUP`, of a pull request whose oldest link alone is one auto-merge would take, behind `CLOSED` ones).

The test marked `timing` measures; the test of every run holds the same answers and plans at the volumes `PLANNED`
without a clock.
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from statistics import median
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum
from agent_hub.prflow import dispatch, facts, handoff, live, store
from agent_hub.prflow.plan import LIMITED_TRIES, TIME_LIMIT
from agent_hub.pulls import handoff as pulls_handoff
from agent_hub.pulls import moves as pulls_moves
from agent_hub.pulls import store as pulls_store
from agent_hub.pulls.graphql import Branch
from tests.platform.hub.automerge.test_opt_out_timing import TAG
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
CALLS = 20
PULLS = 3_000
LINKS = 3
OLD = 100_000
RUN = 2_000
PENDING = 300
BRANCHES = 2_000
READIES = 200
CHANGES = 2_000
TASKS = 5_000
CLOSED = 2_000
DRIVERS = 20
HISTORY = 400_000
"""More intents beside those of `_seed` for `live.RESTARTED`, about 500,000 in all: some 85 for each of the about 5,800
numbers DFXswiss/agent had given by 2027-01-02. The row count of production itself was not read."""
FEED = 1_000_000
"""More changes of the pull requests beside those of `_seed`, as many as `test_parity_timing.py` seeds (`CHANGED`)."""
REOPENED = 20
PLANNED = {
    "HISTORY": 5_000,
    "FEED": 10_000,
    "PULLS": 300,
    "OLD": 10_000,
    "RUN": 400,
    "READIES": 50,
    "CHANGES": 200,
    "TASKS": 500,
    "CLOSED": 200,
}
"""The volumes of the test of every run, each of the constant of its name: enough rows that the planner reads by the
same indexes. The pending intents stay `PENDING`, more than two pages of them."""
BRANCH = "release/1000"
ORG = UUID("01930000-0000-7000-8000-000000000005")
SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_facts",
    "hub.core_pull_task",
    "hub.core_pull_intent",
    "hub.core_pull_intent_run",
    "hub.core_branch",
    "hub.core_base_move",
    "hub.core_pull_change",
    "hub.pr_link",
    "hub.pr_involvement",
    "hub.task",
    "hub.task_mode",
)


def _seed(owner: psycopg.Connection[Any], clock: FixedClock) -> UUID:
    now = clock()
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        (repo, ORG),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature',"
        " lpad(to_hex(n), 40, '0'), %s, %s, 'draft', true, false, false, %s, 'reconcile'"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, now, now, now, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'develop',"
        ' \'{"fork": false, "heavy_rows_v2": "success"}\', true, %s, %s'
        " FROM generate_series(1, %s::integer) AS n",
        (repo, ORG, now, now, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT gen_random_uuid(), %s, %s, n, gen_random_uuid(), gen_random_uuid(), 'commented', 'operation',"
        " %s::timestamptz - (k * interval '1 minute')"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, %s::integer) AS k",
        (ORG, repo, now, PULLS, LINKS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, 1 + n %% %s, lpad(to_hex(1 + n %% %s), 40, '0'), 'status',"
        " encode(sha256(('i' || n)::bytea), 'hex'), 'live', '{\"description\": \"x\"}',"
        " CASE WHEN n <= %s THEN %s::timestamptz ELSE %s::timestamptz END"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, PULLS, PULLS, OLD, now - timedelta(days=3), now - timedelta(minutes=10), OLD + RUN + PENDING),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256(('i' || n)::bytea), 'hex'), outcome, %s"
        " FROM generate_series(1, %s::integer) AS n, unnest(ARRAY['claimed', 'done']) AS outcome",
        (ORG, now, OLD + RUN),
    )
    owner.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci, ci_counts, read_at,"
        " pushed_sha, linear_since) SELECT gen_random_uuid(), %s, %s, 'release/' || n, %s, lpad(to_hex(n), 40, '0'),"
        " 'none', '{}', %s, lpad(to_hex(n), 40, '0'), %s FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, now, now, now, BRANCHES),
    )
    owner.execute(
        "INSERT INTO hub.core_base_move (repo_id, name, org_id, moved, moved_at)"
        " SELECT %s, 'release/' || n, %s, n, %s FROM generate_series(1, %s::integer) AS n",
        (repo, ORG, now, BRANCHES),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT gen_random_uuid(), %s, %s, CASE WHEN n <= 2 * %s THEN %s ELSE 1 + n %% %s END,"
        " %s::timestamptz - n * interval '1 second', CASE WHEN n %% 2 = 0 THEN 'draft' ELSE 'ci' END,"
        " CASE WHEN n %% 4 = 0 THEN 'true' ELSE 'false' END, CASE WHEN n %% 4 = 0 THEN 'false' ELSE 'true' END, 'read'"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, CHANGES, PULLS // 2, PULLS, now, OLD),
    )
    _tasks(owner, repo, now)
    _links(owner, repo, now)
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
    durations = []
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
        durations.append(took * 1000)
    print(f"ms max/median {label}: {max(durations):.1f} / {median(durations):.1f}")


def _pending(writer: psycopg.Connection[Any], params: tuple[object, ...]) -> object:
    """`live._PENDING` with the parameters of one page."""
    return writer.execute(live._PENDING, params).fetchall()


def _trusted(writer: psycopg.Connection[Any], repo: UUID) -> object:
    """`dispatch._TRUSTED` of the seeded pull request 1, which has facts."""
    found = writer.execute(dispatch._TRUSTED, ("merge_policy", "light_workflows", 1, repo)).fetchone()
    assert found is not None
    return found


def _tasks(owner: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """`TASKS` tasks with the working mode `coordinator`, each of an open pull request, `DRIVERS` of them of one."""
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT md5('t' || n)::uuid, %s, %s, %s, 'idle', %s, %s, %s FROM generate_series(1, %s::integer) AS n",
        (ORG, ORG, ORG, now, now, now, TASKS),
    )
    owner.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
        " SELECT md5('t' || n)::uuid, 'coordinator', 1, 'on', %s, 'web', %s,"
        " jsonb_build_object('head', lpad(to_hex(n), 40, '0'), 'reran', '[]'::jsonb)"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, now, TASKS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, CASE WHEN n <= %s THEN %s ELSE 1 + n %% %s END, md5('t' || n)::uuid,"
        " 'title', %s FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, DRIVERS, PULLS // 4, PULLS, now, TASKS),
    )


def _links(owner: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """`CLOSED` links of one pull request, each owned by a closed task and with an involvement of its own, and behind
    them the oldest link, whose task is open; beside them as many links of the other pull requests."""
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, closed_at, created_at, state_at,"
        " last_activity_at) SELECT md5('c' || n)::uuid, %s, %s, %s, 'closed', 'completed', %s, %s, %s, %s"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, ORG, ORG, now, now, now, now, CLOSED),
    )
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        f" SELECT %s, 1, {TAG.format(i='n')}, CASE WHEN n < %s THEN md5('c' || n)::uuid"
        " ELSE md5('t' || (n - %s + 1))::uuid END, gen_random_uuid(), %s FROM generate_series(1, %s::integer) AS n",
        (ORG, CLOSED, CLOSED, now, 2 * CLOSED),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT md5('v' || tag)::uuid, wg_id, epoch, tag, task_id, session_id, 'created', repeat('A', 379), %s, %s"
        " FROM hub.pr_link WHERE wg_id = %s",
        (now, now, ORG),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        f" SELECT md5('v' || {TAG.format(i='n')})::uuid, %s, %s, CASE WHEN n <= %s THEN %s ELSE 1 + n %% 1000 END,"
        " CASE WHEN n < %s THEN md5('c' || n)::uuid ELSE md5('t' || (n - %s + 1))::uuid END, gen_random_uuid(),"
        " 'created', 'operation', %s::timestamptz - n * interval '1 second' FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, CLOSED, PULLS // 2, CLOSED, CLOSED, now - timedelta(hours=1), 2 * CLOSED),
    )


def _own_reruns(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """The hub's own re-runs of a head, each claimed and done, more than a head ever gets (`plan.RERUN_TRIES`), and the
    coordinator's states of a pull request, read and held until the claim commits."""
    number = PULLS // 4
    head = f"{number:040x}"
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, %s, %s, 'ci_rerun', encode(sha256(('q' || n)::bytea), 'hex'), 'live',"
        " '{}', %s FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, number, head, now - timedelta(minutes=5), RUN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256(('q' || n)::bytea), 'hex'), outcome, %s"
        " FROM generate_series(1, %s::integer) AS n, unnest(ARRAY['claimed', 'done']) AS outcome",
        (ORG, now, RUN),
    )
    owner.execute("ANALYZE hub.core_pull_intent, hub.core_pull_intent_run")
    assert live.reran_at(writer, repo, number, head) == now
    _each_call("own re-runs", lambda: live.reran_at(writer, repo, number, head))
    linked = writer.execute(live.ORDERED, (repo, number)).fetchall()
    assert len(linked) >= DRIVERS
    _each_call("coordinator states", lambda: writer.execute(live.ORDERED, (repo, number)).fetchall())

    def held() -> None:
        with writer.transaction():
            assert len(writer.execute(live.ORDERED + live.LOCKED, (repo, number)).fetchall()) == len(linked)

    _each_call("coordinator states held", held)


def _unclear_starts(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """The head's earlier starts of both kinds that may have arrived (`live.TRIED`), `RUN` of them on one head, more
    than a head ever gets (`plan.AGAIN_TRIES` in a row), and what the planner reads of them all (`store._DONE`)."""
    number = PULLS // 3
    head = f"{number:040x}"
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, %s, %s, (%s::text[])[1 + n %% 2],"
        " encode(sha256(('u' || n)::bytea), 'hex'), 'live',"
        ' \'{"cycle": "0"}\', %s FROM generate_series(1, %s::integer) AS n',
        (ORG, repo, number, head, sorted(live.START_KINDS), now - timedelta(minutes=5), RUN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256(('u' || n)::bytea), 'hex'), outcome, %s"
        " FROM generate_series(1, %s::integer) AS n, unnest(ARRAY['claimed', 'refused:again_timeout']) AS outcome",
        (ORG, now - timedelta(minutes=5), RUN),
    )
    owner.execute("ANALYZE hub.core_pull_intent, hub.core_pull_intent_run")
    params = (repo, number, head, ORG, sorted(live.START_KINDS), "0")
    assert len(writer.execute(live.TRIED, params).fetchall()) == RUN
    assert writer.execute(live.TRIED, (*params[:5], "1")).fetchall() == []  # another open cycle
    _each_call("earlier unclear attempts", lambda: writer.execute(live.TRIED, params).fetchall())
    # what the coordinator reads of a head without a run: every start of it counts, no question `ci_lost` was asked
    assert live.starts_of(writer, repo, number, head) == (False, now - timedelta(minutes=5))
    _each_call("newest start", lambda: live.starts_of(writer, repo, number, head))
    pull = store.read_pull(writer, repo, number)
    assert pull is not None
    assert store.read_done(writer, pull, now, live=True).lost
    _each_call("read_done of unclear attempts", lambda: store.read_done(writer, pull, now, live=True))


def _second_starts(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    repo: UUID,
    now: datetime,
    migrated_db: HubDatabase,
) -> None:
    """The second starts of lost light runs of a head (`live.RESTARTED`), `RUN` of them, each claimed and done, more
    than a head ever gets (`plan.RESTARTS`), in the open cycle after `REOPENED` reopenings. The three tables it reads
    hold a whole history then: `HISTORY` more intents, each with its claim and its outcome, and `FEED` more changes of
    the pull requests. The last step of the test, so no other statement is measured beside these rows."""
    number = PULLS // 5
    head, at = f"{number:040x}", now - timedelta(minutes=5)
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, 1 + n %% %s, lpad(to_hex(1 + n %% %s), 40, '0'), 'ci_recover',"
        " encode(sha256(('y' || n)::bytea), 'hex'), 'live', '{\"cycle\": \"0\", \"records\": \"true\"}', %s"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, PULLS, PULLS, now - timedelta(days=3), HISTORY),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256(('y' || n)::bytea), 'hex'), outcome, %s"
        " FROM generate_series(1, %s::integer) AS n, unnest(ARRAY['claimed', 'done']) AS outcome",
        (ORG, now - timedelta(days=3), HISTORY),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT gen_random_uuid(), %s, %s, 1 + n %% %s, %s::timestamptz - n * interval '1 second',"
        " CASE WHEN n %% 20 = 0 THEN 'draft' ELSE 'ci' END, 'false', 'true', 'read'"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, PULLS, now - timedelta(days=1), FEED),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " SELECT gen_random_uuid(), %s, %s, %s, %s::timestamptz - n * interval '1 minute', 'reopened', 'open',"
        " 'reconcile' FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, number, now - timedelta(hours=1), REOPENED),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, %s, %s, 'ci_recover', encode(sha256(('z' || n)::bytea), 'hex'), 'live',"
        " jsonb_build_object('cycle', %s::text, 'records', 'true', 'reason', 'time_limit'), %s"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, number, head, str(REOPENED), at, RUN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256(('z' || n)::bytea), 'hex'), outcome, %s"
        " FROM generate_series(1, %s::integer) AS n, unnest(ARRAY['claimed', 'done']) AS outcome",
        (ORG, at, RUN),
    )
    quiet(migrated_db, "hub.core_pull_intent", "hub.core_pull_intent_run", "hub.core_pull_change")
    assert live.restarted(writer, repo, number, head) == (at, RUN)
    place = {"repo": repo, "number": number, "head": head, "reason": TIME_LIMIT, "tries": LIMITED_TRIES}
    plan = writer.execute("EXPLAIN " + live.RESTARTED, place).fetchall()
    _enters(plan, "core_pull_intent_pull", "(repo_id = ", "(number = ", "(head_sha = ")
    _each_call("newest second start", lambda: live.restarted(writer, repo, number, head))


def _draft_changes(writer: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """The draft and ready changes of a pull request since a Ready (`facts.DRAFT_CHANGES`), of a pull request with
    `CHANGES` such changes beside as many other ones (`_seed`): since the newest, and since before all of them."""
    middle = PULLS // 2
    for label, since in (("the newest", now - timedelta(seconds=10)), ("all", now - timedelta(days=1))):
        params = (repo, middle, since - facts.CLOCK_SKEW, since)
        assert len(writer.execute(facts.DRAFT_CHANGES, params).fetchall()) == 2
        read = partial(writer.execute, facts.DRAFT_CHANGES, params)
        _each_call(f"draft changes since a Ready ({label})", lambda read=read: read().fetchall())  # type: ignore[misc]


def _hub_readies(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """The hub's own Ready before a time (`facts.HUB_READY`), of a pull request with one on each of `READIES` heads,
    each claimed and done, beside every other intent of the pull request."""
    middle, at = PULLS // 2, now - timedelta(minutes=1)
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, %s, lpad(to_hex(n), 40, 'e'), 'ready',"
        " encode(sha256(('r' || n)::bytea), 'hex'), 'hub', '{\"actor\": 4242}', %s"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, middle, at, READIES),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256(('r' || n)::bytea), 'hex'), outcome, %s"
        " FROM generate_series(1, %s::integer) AS n, unnest(ARRAY['claimed', 'done']) AS outcome",
        (ORG, at, READIES),
    )
    params = (repo, middle, ORG, now - store.LIVE_WINDOW, now)
    assert writer.execute(facts.HUB_READY, params).fetchone() == ({"actor": 4242},)
    _each_call("the hub's own Ready", lambda: writer.execute(facts.HUB_READY, params).fetchone())


def _named(writer: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """The facts the assessor reads, and what a write names from kept data: the node ID and the base's chain of pushes,
    with that chain's own write."""
    middle = PULLS // 2
    assert writer.execute(facts._FACTS, (repo, middle)).fetchone() is not None
    _each_call("facts", lambda: writer.execute(facts._FACTS, (repo, middle)).fetchone())
    # the same statement with the review columns, read while the switch `records_decide` is on
    assert writer.execute(facts._FACTS_RECORDED, (repo, middle)).fetchone() is not None
    _each_call("facts with records", lambda: writer.execute(facts._FACTS_RECORDED, (repo, middle)).fetchone())
    newest = (repo, middle, f"{middle:040x}", ORG)
    assert writer.execute(live.NEWEST, newest).fetchone() is not None
    _each_call("newest status", lambda: writer.execute(live.NEWEST, newest).fetchone())
    since = {**dict(zip(("repo", "number", "head", "org"), newest, strict=True)), "since": now - live.LIVE_WINDOW}
    _each_call("successor of an outdated status", lambda: writer.execute(live._SUCCESSOR, since).fetchone())
    _each_call("node ID", lambda: writer.execute(live.NODE, (repo, middle)).fetchone())
    assert writer.execute(live.LINEAR, (repo, BRANCH)).fetchone() is not None
    _each_call("base history", lambda: writer.execute(live.LINEAR, (repo, BRANCH)).fetchone())
    heads = iter(range(10_000))

    def pushed() -> None:
        after = f"{next(heads):040x}"
        chain = {"after": after, "before": None, "plain": True, "now": now, "repo": repo, "name": BRANCH}
        writer.execute(pulls_handoff.LINEAR, chain)

    _each_call("chain of pushes", pushed)
    _branch_order(writer, repo, now)

    pull = store.read_pull(writer, repo, middle)
    assert pull is not None
    # the only link auto-merge would take is the oldest, behind `CLOSED` newer ones of closed tasks: the worst case
    assert handoff.workgroup(writer, pull) == ORG
    _each_call("workgroup", lambda: handoff.workgroup(writer, pull))


def _branch_order(writer: psycopg.Connection[Any], repo: UUID, now: datetime) -> None:
    """What orders the reads of a listed branch among `BRANCHES` (follow-up of #5025): a push that leaves the chain as
    it is and writes its count alone, the number of a move, the newest one noted before a read and the branches that
    moved since (`pulls.moves`), and the read of the row under its lock that refuses an older answer
    (`pulls.store.write_branch`)."""
    kept = pulls_store.Repo(repo, ORG, "invented-org/invented-volume", None, None, None, "ok", 60, None, (BRANCH,))
    again = {"after": "a" * 40, "before": None, "plain": True, "now": now, "repo": repo, "name": BRANCH}
    chain = "SELECT pushed_sha, linear_since, delivered_pushes FROM hub.core_branch WHERE repo_id = %s AND name = %s"
    writer.execute(pulls_handoff.LINEAR, again)
    counted = writer.execute(chain, (repo, BRANCH)).fetchone()
    _from_the_first("the same push again", lambda: writer.execute(pulls_handoff.LINEAR, again))
    known = writer.execute(chain, (repo, BRANCH)).fetchone()
    assert counted is not None
    assert known is not None
    assert known[:2] == counted[:2]
    assert known[2] > counted[2]
    names = [f"release/{n}" for n in range(1, BRANCHES + 1)]
    # the first call of each is the one measured: none before it may warm the statement (Review 2 of #5265)
    mark = _from_the_first("the newest move", lambda: pulls_moves.newest(writer, repo))
    assert mark == BRANCHES
    _from_the_first("the number of a move", lambda: pulls_moves.move(writer, repo, ORG, BRANCH, now))
    moved = _from_the_first("the branches that moved since", lambda: pulls_moves.since(writer, repo, names, mark))
    assert moved == {BRANCH}
    answer = Branch(BRANCH, "b" * 40, None, ())

    def refused() -> None:
        assert pulls_store.write_branch(writer, kept, answer, now, late=True).older

    _from_the_first("an older answer refused under the row's lock", refused)


def _from_the_first[T](label: str, call: Callable[[], T]) -> T:
    """`_each_call`, whose first call is measured and printed as well (Review 2 of #5195); what that one answered. In
    the test of every run `_each_call` judges no time, and neither does this (`planned`)."""
    started = time.perf_counter()
    found = call()
    took = time.perf_counter() - started
    print(f"ms first {label}: {took * 1000:.1f}")
    assert _each_call is _once or took <= BOUND, f"{label} first call took {took * 1000:.1f} ms (ADR-1191)"
    _each_call(label, call)
    return found


def _claims(writer: psycopg.Connection[Any], now: datetime) -> None:
    """The check whether an intent was claimed, and the claim of one with its outcome, each in its own transaction."""
    ran = writer.execute("SELECT encode(sha256(('i' || %s::text)::bytea), 'hex')", (OLD + 1,)).fetchone()
    assert ran is not None
    assert writer.execute(live._RAN, (ORG, ran[0])).fetchone() is not None
    _each_call("claim check", lambda: writer.execute(live._RAN, (ORG, ran[0])).fetchone())

    counter = iter(range(10_000))

    def claim_and_record() -> None:
        key = f"{next(counter):064x}"
        with writer.transaction():
            writer.execute(live._RUN, (uuid7(), ORG, key, live.CLAIMED, now))
        with writer.transaction():
            writer.execute(live._RUN, (uuid7(), ORG, key, "done", now))

    _each_call("claim and outcome", claim_and_record)


def _statements(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    """Every statement on the seeded volume, its answers and its plans checked, each run by `_each_call`."""
    repo = _seed(owner, clock)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    now = clock()
    start = now - live.LIVE_WINDOW
    params = (start, start, UUID(int=0), list(live.ORDER[-1]), live.LIVE_LIMIT)
    first = writer.execute(live._PENDING, params).fetchall()
    assert len(first) == live.LIVE_LIMIT
    plan = writer.execute("EXPLAIN " + live._PENDING, params).fetchall()
    _enters(plan, "core_pull_intent_recorded", "(recorded_at > ")
    _each_call("pending read", lambda: writer.execute(live._PENDING, params).fetchall())
    # the next page of a pass after a full page of deferred intents (`live.PAGES`)
    page = (start, first[-1][7], first[-1][8], list(live.ORDER[-1]), live.LIVE_LIMIT)
    following = writer.execute(live._PENDING, page).fetchall()
    assert len(following) == live.LIVE_LIMIT
    assert following[0][7:9] > first[-1][7:9]
    # the kinds a pass reads first, of which none is pending: the read walks the whole window
    urgent = (start, start, UUID(int=0), list(live.ORDER[0]), live.LIVE_LIMIT)
    assert writer.execute(live._PENDING, urgent).fetchall() == []
    _each_call("pending read of the first kinds", lambda: writer.execute(live._PENDING, urgent).fetchall())
    _each_call("pending page", lambda: writer.execute(live._PENDING, page).fetchall())

    _claims(writer, now)

    middle = PULLS // 2
    pull = store.read_pull(writer, repo, middle)
    assert pull is not None
    _each_call("read_pull", lambda: store.read_pull(writer, repo, middle))
    done = store.read_done(writer, pull, now)
    assert len(done.keys) >= OLD // PULLS
    _each_call("read_done", lambda: store.read_done(writer, pull, now))
    _each_call("read_done while live", lambda: store.read_done(writer, pull, now, live=True))

    _named(writer, repo, now)

    # the pending read of `prflow.dispatch` (the starts the hub carries out while the records decide): its page is found
    # on the partial index `core_pull_intent_start` alone, beside every other live intent of the window
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, 1 + n %% %s, lpad(to_hex(1 + n %% %s), 40, '0'), 'ci_dispatch',"
        " encode(sha256(('s' || n)::bytea), 'hex'), 'live', '{\"records\": \"true\", \"cycle\": \"0\"}',"
        " CASE WHEN n <= %s THEN %s::timestamptz ELSE %s::timestamptz END"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, PULLS, PULLS, RUN, now - timedelta(days=3), now - timedelta(minutes=10), RUN + PENDING),
    )
    quiet(migrated_db, "hub.core_pull_intent")
    starts = (start, start, UUID(int=0), dispatch.LIMIT)
    assert len(writer.execute(dispatch._PENDING, starts).fetchall()) == dispatch.LIMIT
    plan = writer.execute("EXPLAIN " + dispatch._PENDING, starts).fetchall()
    _enters(plan, "core_pull_intent_start", "(recorded_at > ")
    _each_call("dispatch pending read", lambda: writer.execute(dispatch._PENDING, starts).fetchall())
    for measured in (_own_reruns, _hub_readies, _unclear_starts):
        measured(writer, owner, repo, now)
    _draft_changes(writer, repo, now)
    # the trusted light workflows of the head of the pull request 1, by the primary key of `hub.core_pull_facts`
    _each_call("dispatch trusted light workflows", lambda: _trusted(writer, repo))
    # the pending read of `prflow.live` again, now that it walks past the marked starts it leaves to `prflow.dispatch`
    for label, read in (("pending read beside the marked starts", params), ("pending page beside them", page)):
        _each_call(label, partial(_pending, writer, read))
    _second_starts(writer, owner, repo, now, migrated_db)


@pytest.mark.usefixtures("planned")
def test_every_statement_of_the_live_job_answers_rightly_and_both_pending_reads_enter_their_index(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    _statements(writer, owner, clock, migrated_db)


@pytest.mark.timing
@pytest.mark.timeout(1200)  # the seed of about 2.5 million rows and its vacuum, not the measured calls, take the time
def test_every_statement_of_the_live_job_and_its_assessor_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    _statements(writer, owner, clock, migrated_db)
