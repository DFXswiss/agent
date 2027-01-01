"""U-HUB-automerge (timing, ADR-1660 section 4, ADR-1191 section 6): the two reads of the ended requests of handed
attempts, for a whole report (`store._EXECUTED_MANY`) and for one attempt (`store._EXECUTED`), measured on every single
call, the first cold one after the seed included, on a real PostgreSQL, over the volume of the hub decision's own timing
test (`test_hubdecide_timing.py`: 50 repositories with 1,000 open pull requests each and about 303,000 task links).

Every link of a finished pull request (about 76,000, far more than are ever handed at once) holds a handed attempt whose
request ended, every second one `stale_head` with the hub's own base merge beside it and the others refused by GitHub,
beside 100,000 merged requests and 150,000 base merges of the past. A report names at most `REPORT` links: all of them
ended `stale_head`, which costs three probes more for each, all refused by GitHub, which costs none, and both.

No test judges a time (ADR-3753): every figure goes to `tests/platform/hub/measured.py` as the row `WORK
store.executed`, which the list of the response times holds to the maximum, and a measuring run holds every hub
statement of the test to the maximum (`tests/platform/hub/statement_budget.py`). The plans read every table that grows
by an index."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import store
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.automerge.test_hubdecide_timing import FINISHED, MERGING, SEEDED
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED
from tests.platform.hub.quiet import quiet

WORK = "store.executed"
"""The row `WORK store.executed` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 100
REPORT = 100
"""The most links a device's report names (`contracts/api/device-pr-watch-post.request.json`)."""
HISTORY = 100_000
"""The hub's merged requests of the workgroup's past."""
ROUNDS = 3
"""The base merges of every open pull request's earlier heads."""
ENDS = f"""
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, merge_sha, created_at, updated_at, ended_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, 'dfxswiss/repo-' || (g %% 50 + 1), g, 'develop', repeat('a', 40), 'hub',
  'auto_merge', 'auto-' || gen_random_uuid()::text, 'merged', repeat('b', 40), %(earlier)s, %(earlier)s, %(earlier)s
FROM generate_series(1, {HISTORY}) g;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, reason, created_at, updated_at, ended_at)
SELECT gen_random_uuid(), %(org)s, l.wg_id, l.full_name, l.number, 'develop', repeat('a', 40), 'hub', 'auto_merge',
  'auto-' || l.attempt::text, 'refused', CASE WHEN l.n %% 2 = 0 THEN 'stale_head' ELSE 'github_refused' END,
  %(earlier)s, %(earlier)s, %(earlier)s
FROM (SELECT s.wg_id, s.attempt, r.full_name, ct.number, row_number() OVER (ORDER BY s.tag) AS n
  FROM hub.auto_merge_state s JOIN hub.pr_involvement i ON i.wg_id = s.wg_id AND i.epoch = s.epoch AND i.tag = s.tag
  JOIN hub.core_pull_task ct ON ct.id = i.id JOIN hub.core_repo r ON r.id = ct.repo_id
  WHERE s.wg_id = %(wg)s AND s.state = 'merging') l;
INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip, merge_base, common,
  round, state, taken_at, held_until, sent_at)
SELECT gen_random_uuid(), m.org_id, p.id, m.id, m.repo, m.number, m.base, m.head_sha,
  md5(m.id::text) || repeat('d', 8), repeat('e', 40), ARRAY['a.py'], 1, 'sent', %(earlier)s, %(now)s, %(earlier)s
FROM hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo
JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number WHERE m.reason = 'stale_head';
INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip, merge_base, common,
  round, state, taken_at, held_until, sent_at)
SELECT gen_random_uuid(), p.org_id, p.id, gen_random_uuid(), r.full_name, p.number, 'develop',
  lpad(to_hex(g), 40, '0'), repeat('d', 40), repeat('e', 40), ARRAY['a.py'], g, 'sent', %(earlier)s, %(now)s,
  %(earlier)s
FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id CROSS JOIN generate_series(1, {ROUNDS}) g
WHERE p.org_id = %(org)s
"""
"""The requests and the base merges of the module docstring."""
GROWING = ("auto_merge_state", "merge_request", "core_pull", "base_take")
"""The tables of both reads that grow; the repositories are few, and a plan may read them whole."""


def timed(call: Any) -> tuple[list[float], Any]:
    """The time of every call, the first one included, and the answer of that first one."""
    durations: list[float] = []
    answers: list[Any] = []
    for _ in range(CALLS):
        started = time.perf_counter()
        answer = call()
        durations.append(time.perf_counter() - started)
        answers.append(answer)
    return durations, answers[0]


def seeded(checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    now = hub.clock()
    values: dict[str, Any] = {"org": str(scene_.org), "wg": str(scene_.wg), "user": scene_.reader.id, "now": now}
    values["earlier"] = now - timedelta(hours=1)
    for statement in (*SEED.split(";"), *FINISHED.split(";"), *MERGING.split(";")):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *SEEDED, "hub.auto_merge_state")  # before the joins over them
    for statement in ENDS.split(";"):
        owner.execute(statement, values)
    quiet(migrated_db, "hub.merge_request", "hub.base_take")


def handed(owner: psycopg.Connection[Any], wg: str, reason: str) -> dict[store.Key, Any]:
    """`REPORT` links of `wg` whose handed attempt ended with `reason`, each with its attempt."""
    rows = owner.execute(
        "SELECT s.wg_id, s.epoch, s.tag, s.attempt FROM hub.auto_merge_state s JOIN hub.merge_request m"
        " ON m.wg_id = s.wg_id AND m.idempotency_key = 'auto-' || s.attempt::text WHERE s.wg_id = %s AND m.reason = %s"
        " ORDER BY s.tag LIMIT %s",
        (wg, reason, REPORT),
    ).fetchall()
    assert len(rows) == REPORT
    return {(str(row[0]), int(row[1]), str(row[2])): row[3] for row in rows}


def planned(owner: psycopg.Connection[Any], keys: tuple[store.Key, ...], attempt: Any) -> None:
    """Both reads find the request by the key of the hub's requests and the base merges of the head by theirs."""
    asked = {"wgs": [key[0] for key in keys], "epochs": [key[1] for key in keys], "tags": [key[2] for key in keys]}
    for statement, values in (
        (store._EXECUTED_MANY, asked),
        (store._EXECUTED, (keys[0][0], store._key_of(attempt))),
    ):
        plan = "\n".join(row[0] for row in owner.execute("EXPLAIN " + statement, values).fetchall())
        print(plan)
        assert "merge_request_key_hub" in plan, plan
        assert "base_take_once" in plan, plan
        for table in GROWING:
            assert f"Seq Scan on {table} " not in plan, plan


@pytest.mark.timing
def test_the_reads_of_ended_requests_are_measured_at_production_volume(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    wg = str(checkpoints.scene.wg)
    seeded(checkpoints, owner, migrated_db)
    moved, refused = handed(owner, wg, store.STALE_HEAD), handed(owner, wg, "github_refused")
    half = REPORT // 2
    reports = {
        "every head moved by the hub": tuple(moved),
        "every head refused by GitHub": tuple(refused),
        "half of each": (*tuple(moved)[:half], *tuple(refused)[:half]),
    }
    attempts = {**moved, **refused}
    measured: dict[str, list[float]] = {}
    with checkpoints.outbox.hub.pool.connection() as connection:
        for name, keys in reports.items():
            durations, found = timed(lambda keys=keys: store._executed_many(connection, keys))
            measured[f"a report of {REPORT} links, {name}"] = durations
            assert {key: row[4] for key, row in found.items()} == {key: key in moved for key in keys}
        for name, keys in (("moved by the hub", tuple(moved)), ("refused by GitHub", tuple(refused))):
            asked = (wg, store._key_of(attempts[keys[0]]))
            durations, row = timed(lambda asked=asked: connection.execute(store._EXECUTED, asked).fetchone())
            measured[f"one attempt whose head was {name}"] = durations
            assert row[3] is (keys[0] in moved)
    planned(owner, tuple(moved), attempts[next(iter(moved))])
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        for duration in durations:  # the row `WORK store.executed` takes the slowest; no test judges it
            figure(WORK, duration, name)
