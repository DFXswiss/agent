"""U-HUB-merging (timing, ADR-1191): the tree of the merge conditions answers each call within the maximum in the hub's
process, on a real PostgreSQL, and every statement it runs stays below the maximum.

Volume: 20,000 pull requests of the repository, each linked to a task, with facts and a stored decision; 200,000 check
runs, among them 20,000 successful runs of each of the measured head's running checks; 60 checks of the measured head,
ten of them running; 20,000 merge requests of the repository, 200 of them of the measured pull request; both review
records of the head with 50 merge blockers each, and 20,000 links of the workgroup with extra conditions, 20 of them of
the measured pull request; and another pull request with 4,000 links of closed tasks without conditions, half of them
known by their watch row alone, the worst case of `COORDINATOR_HOLD`. The coordinator leads the measured pull request as
the last of 20 kept ones of its task.

The calls are measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack, the statements one by one on a connection of the hub's pool; the printed 99th percentile and median are an aid
for reports only.

The timed test runs only in a measuring run of the response times (ADR-3753). That the usual time of a running check is
read by the index made for it is judged in every test run by
`test_the_usual_time_of_a_running_check_is_read_by_its_own_index`, on a few hundred check runs and without a clock."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from agent_hub.mergepolicy import tree
from agent_hub.merging import conditions, requests
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.automerge.test_opt_out_timing import TAG
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, pull, repo_id
from tests.platform.hub.merging.test_merge_conditions import (
    NUMBER,
    decided,
    facts,
    leads,
    path,
    review,
    rules,
    started,
)
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

ROUTE = "GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions"
VOLUME = f"""
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, %(repo)s, 1000 + n, 'Invented change', 'dev-one', false, 'open', 'develop', 'feature-' || n,
  md5(n::text) || repeat('0', 8), %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile'
  FROM generate_series(1, 20000) n;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT {V7}, %(org)s, %(repo)s, 1000 + n, %(task)s, 'title', %(now)s FROM generate_series(1, 20000) n;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT repo_id, number, org_id, head_sha, 'develop', '{{"heavy_rows_v2": "success"}}'::jsonb, true, %(now)s, %(now)s
  FROM hub.core_pull
  WHERE number > 1000;
INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers, rule_version,
  assessed_at, rules, shown_rules, shown_facts_built_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.head_sha, 'wait', d.blockers, d.rule_version, d.assessed_at,
  d.rules, d.shown_rules, d.shown_facts_built_at
  FROM hub.core_pull p JOIN hub.core_pull_decision d ON d.number = %(number)s WHERE p.number > 1000;
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at,
  started_at, completed_at)
SELECT {V7}, %(org)s, %(repo)s, md5(n::text) || repeat('0', 8), 'check_run', 'CI', 'check-' || c, 'completed',
  'success', n * 100 + c, %(now)s, %(now)s - n * interval '1 minute' - interval '5 minutes',
  %(now)s - n * interval '1 minute'
  FROM generate_series(1, 20000) n CROSS JOIN generate_series(1, 10) c;
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at,
  started_at, completed_at)
SELECT {V7}, %(org)s, %(repo)s, %(head)s, 'check_run', 'CI', 'check-' || c,
  CASE WHEN c <= 10 THEN 'in_progress' ELSE 'completed' END, CASE WHEN c <= 10 THEN NULL ELSE 'success' END,
  c, %(now)s, %(now)s - interval '4 minutes', CASE WHEN c <= 10 THEN NULL ELSE %(now)s::timestamptz END
  FROM generate_series(1, 60) c;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, policy_version,
  idempotency_key, state, created_at, updated_at, ended_at, reason)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', CASE WHEN n <= 200 THEN %(number)s ELSE 1000 + n END, 'develop',
  %(head)s, 'hub', 'auto_merge', 'v1', 'seeded-key-' || n, 'refused', %(now)s, %(now)s, %(now)s, 'assessment_failed'
  FROM generate_series(1, 20000) n;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT %(wg)s, 1, {TAG.format(i="n")}, %(task)s, {V7}, %(now)s FROM generate_series(1, 20000) n;
INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, repo_id, number)
SELECT %(wg)s, 1, {TAG.format(i="n")}, 'on', '{{"github_approvals": 1, "quiet_minutes": 10}}'::jsonb, %(user)s, %(now)s,
  %(repo)s, CASE WHEN n <= 20 THEN %(number)s ELSE 1000 + n END FROM generate_series(1, 20000) n;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, closed_at, created_at, state_at, last_activity_at)
SELECT md5('closed-' || n)::uuid, %(org)s, %(wg)s, %(user)s, 'closed', 'completed', %(now)s, %(now)s, %(now)s, %(now)s
  FROM generate_series(1, 2000) n;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT %(wg)s, 1, {TAG.format(i="(30000 + n)")}, md5('closed-' || n)::uuid, {V7}, %(now)s
  FROM generate_series(1, 2000) n;
INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, repo_id, number)
SELECT %(wg)s, 1, {TAG.format(i="(30000 + n)")}, 'inherit', '{{}}'::jsonb, %(user)s, %(now)s, %(repo)s, %(held)s
  FROM generate_series(1, 2000) n;
INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)
SELECT md5('involved-' || n)::uuid, %(wg)s, 1, {TAG.format(i="(30000 + n)")}, md5('closed-' || n)::uuid, {V7},
  'created', repeat('A', 379), %(now)s, %(now)s FROM generate_series(1, 2000) n;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT md5('involved-' || n)::uuid, %(org)s, %(repo)s, %(held)s, md5('closed-' || n)::uuid, {V7}, 'created',
  'operation', %(now)s FROM generate_series(1, 2000) n;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT %(wg)s, 1, {TAG.format(i="(40000 + n)")}, CASE WHEN n <= 20 THEN %(task)s ELSE md5('closed-' || (n - 20))::uuid
  END, {V7}, %(now)s FROM generate_series(1, 2020) n;
INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)
SELECT %(wg)s, 1, {TAG.format(i="(40000 + n)")}, 'inherit',
  CASE WHEN n <= 20 THEN '{{"github_approvals": 1}}'::jsonb ELSE '{{}}'::jsonb END, %(user)s, %(now)s
  FROM generate_series(1, 2020) n;
INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)
SELECT %(wg)s, 1, {TAG.format(i="(40000 + n)")}, 'clean', %(now)s, %(now)s, %(repo)s,
  CASE WHEN n <= 20 THEN %(number)s ELSE %(held)s END FROM generate_series(1, 2020) n
"""
HELD = 999
"""A pull request with 4,000 links, each of a closed task and without conditions of its own: half of them are known by
their watch row alone (`merging.requests.settings_of`), as 20 links of the measured pull request are."""
SEEDED = (
    "hub.core_pull",
    "hub.core_pull_task",
    "hub.core_pull_facts",
    "hub.core_pull_decision",
    "hub.core_check",
    "hub.merge_request",
    "hub.pr_link",
    "hub.pr_link_auto_merge",
    "hub.pr_link_watch",
    "hub.pr_involvement",
    "hub.task",
    "hub.task_mode",
)
STATEMENT_CALLS = 200
REPOSITORY = (
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%(repo)s, %(org)s, 'dfxswiss/agent', now())"
)
RUNS_OF_OTHER_HEADS = f"""
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at,
  started_at, completed_at)
SELECT {V7}, %(org)s, %(repo)s, md5(n::text) || repeat('0', 8), 'check_run', 'CI', 'check-' || c, 'completed',
  'success', n * 100 + c, now(), now() - n * interval '1 minute' - interval '5 minutes',
  now() - n * interval '1 minute' FROM generate_series(1, 40) n CROSS JOIN generate_series(1, 10) c
"""
"""Ten checks of 40 other heads, each run of five minutes."""
RUNNING_CHECK = f"""
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, github_id, read_at, started_at)
VALUES ({V7}, %(org)s, %(repo)s, %(head)s, 'check_run', 'CI', 'check-1', 'in_progress', 1, now(), now())
"""


def test_the_usual_time_of_a_running_check_is_read_by_its_own_index(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`conditions.CHECKS` answers a running check with the median of its last successful runs and finds them by
    `core_check_usual`, the index of exactly these runs, never by the checks of every head. The plan must enter the
    index by the repository, the workflow and the name: a read that walks the whole index names it too."""
    values = {"org": uuid7(), "repo": uuid7(), "head": HEAD}
    for statement in (REPOSITORY, RUNS_OF_OTHER_HEADS, RUNNING_CHECK):
        owner.execute(statement, values)
    owner.execute("ANALYZE hub.core_check")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
        [check] = writer.execute(conditions.CHECKS, (values["repo"], [HEAD])).fetchall()
        rows = writer.execute(f"EXPLAIN {conditions.CHECKS}", (values["repo"], [HEAD])).fetchall()
    plan = " ".join(str(row[0]) for row in rows)
    assert (check[1], check[3], float(check[8])) == ("check-1", "in_progress", 300.0)
    assert "core_check_usual" in plan, plan
    assert "Index Cond: ((repo_id = c.repo_id) AND (workflow = c.workflow) AND (name = c.name))" in plan, plan
    assert "Seq Scan" not in plan, plan


@pytest.mark.timing
def test_the_tree_and_each_of_its_statements_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    task = pull(checkpoints, NUMBER)
    facts(checkpoints, not_started=[["report", False]])
    decided(checkpoints, rules(checks=("fail", "pending"), merge_blockers=("fail", None)), blockers=("checks",))
    # the view of facts the hub reads again, with the one from before
    shown = tree.refreshed(tree.view(rules(checks=("fail", "pending"), merge_blockers=("fail", None)), "develop"))
    desk.execute(
        "UPDATE hub.core_pull_decision SET shown_rules = %s, shown_facts_built_at = facts_built_at", Jsonb(shown)
    )
    for run in (1, 2):
        review(checkpoints, run, ("regression",) * 50)
    started(checkpoints, "done")
    leads(checkpoints, task, older=20)
    repo, now = repo_id(checkpoints), hub.clock()
    values = {"org": desk.org, "wg": desk.wg, "repo": repo, "task": task, "head": HEAD, "number": NUMBER, "now": now}
    values |= {"user": checkpoints.scene.writer.id, "held": HELD}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)
    # the measured view names more excused checks than the checks of a commit that do not succeed
    excused = [["check_run", 10**10 + n, "completed", "failure", "not_applicable", "check_ignored"] for n in range(256)]
    outcomes = {**rules(checks=("fail", "pending"), merge_blockers=("fail", None)), "approvals": 1}
    desk.execute(
        "UPDATE hub.core_pull_decision SET shown_rules = %s WHERE repo_id = %s AND number = %s",
        Jsonb(
            tree.reviewed(
                tree.refreshed(tree.view(outcomes, "develop", excused)), ("defects", "defects"), format_time(now)
            )
        ),
        repo,
        NUMBER,
    )
    quiet(migrated_db, *SEEDED)

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)

    def call() -> None:
        hub.clock.advance(timedelta(seconds=1).total_seconds())  # no two signed requests carry the same time
        response = checkpoints.scene.reader.browser.get(path(checkpoints))
        assert response.status_code == 200, response.text
        assert len(response.json()["points"]) == 10
        assert "driver_waits_review_running" in response.text

    bench.routes = {ROUTE: call}
    measured = {ROUTE: bench.measure(ROUTE)}
    keys = {"wg": desk.wg, "org": desk.org, "repo": "dfxswiss/agent", "repo_id": repo, "number": NUMBER}
    keys["base"] = "develop"
    statements: dict[str, tuple[str, Any]] = {
        "PULL": (conditions.PULL, keys),
        "CHECKS": (conditions.CHECKS, (repo, [HEAD])),
        "REVIEWS": (conditions.REVIEWS, (repo, NUMBER, HEAD)),
        "WORKGROUP": (conditions.WORKGROUP, {**keys, "created": now}),
        "REQUESTS": (conditions.REQUESTS, keys),
        "COORDINATOR_HOLD": (requests.COORDINATOR_HOLD, keys),
        "COORDINATOR_HOLD, no link counts": (requests.COORDINATOR_HOLD, {**keys, "number": HELD}),
    }
    with hub.pool.connection() as connection:
        # nothing answers early: every closed task and every link without conditions is read
        held = connection.execute(requests.COORDINATOR_HOLD, {**keys, "number": HELD}).fetchone()
        assert held is not None
        assert (held[0], held[2]) == (False, False)
        for name, (statement, params) in statements.items():
            durations = []
            for _ in range(STATEMENT_CALLS):
                begun = time.perf_counter()
                assert connection.execute(statement, params).fetchall()
                durations.append(time.perf_counter() - begun)
            measured[name] = durations
        plan = connection.execute(f"EXPLAIN {conditions.CHECKS}", (repo, [HEAD])).fetchall()
        assert "core_check_usual" in " ".join(str(row[0]) for row in plan)
    for name, found in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(found)])
    over = {name: max(found) for name, found in measured.items() if max(found) >= BOUND_SECONDS}
    assert not over, over
