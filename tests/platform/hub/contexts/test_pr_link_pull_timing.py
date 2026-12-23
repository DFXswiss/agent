"""The new hub work of PR-LINK-PULLS (ADR-1316 D-2) within 100 ms (KONZEPT E-87, ADR-1191 section 6), at the volume of
`test_pr_stale_people_timing` - 1000 tasks, 620 open links and 6000 that ended - with every link named in the clear
(`hub.pr_link_pull`) and half of the tasks closed:

- the settling statement of the job `pulls.linked` in its own transaction, begin to the end of its commit: a pass that
  settles `SETTLE_MAX` links, and the steady state with nothing to settle;
- the statement of the due pull requests of the read (`linked.due`);
- `POST /v1/workgroups/{wg}/pr-links/pulls` with `linked.NAMES_MAX` (50) items, each a stored name and its audit row;
- `GET /v1/device/core-repos` with 1000 repositories the installation reaches.

Every call of a round must stay within the bound; a round slowed by other work is measured again, at most three
rounds. Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import itertools
import statistics
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_hub.crypto import context
from agent_hub.db.pool import transaction
from agent_hub.pulls import linked
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints
from tests.platform.hub.quiet import quiet

TASKS, OPEN, ENDED = 1000, 620, 6000
REPOS = 20
WARMUP, RUNS, ROUNDS = 5, 40, 3
BUDGET_MS = 100.0
TAG = "substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A'"
"""The tag of the `i`-th link of `seed` (of the form of `hub.pr_link_pull.tag`)."""
SEEDED = ("hub.task", "hub.pr_link", "hub.pr_link_watch", "hub.pr_link_pull")


def seed(checkpoints: Checkpoints) -> str:
    """`TASKS` tasks - copies of one real task row -, every second closed; `OPEN` open links and `ENDED` links with an
    outcome over them; every link named (`REPOS` repositories outside the core list) and read open. The task a session
    opened."""
    scene, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    model = checkpoints.outbox.session()[0]
    desk.execute(
        "INSERT INTO hub.task SELECT (jsonb_populate_record(NULL::hub.task, to_jsonb(t) || jsonb_build_object("
        "'id', gen_random_uuid(), 'number', NULL, 'request_operation_id', NULL,"
        " 'rank', t.rank || lpad(i::text, 4, '0') || 'z'))).* FROM hub.task t, generate_series(1, %s) i"
        " WHERE t.id = %s",
        TASKS - 1,
        model,
    )
    tasks = [str(row[0]) for row in desk.rows("SELECT id FROM hub.task WHERE wg_id = %s ORDER BY id", scene.wg)]
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = ANY(%s::uuid[])", tasks[1::2])
    now = hub.clock()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at, outcome, outcome_at,"
        f" outcome_seen_at) SELECT %s, 1, {TAG}, (%s::uuid[])[1 + i %% %s], %s, %s - make_interval(secs => i),"
        " CASE WHEN i > %s THEN 'merged' END, CASE WHEN i > %s THEN %s END, CASE WHEN i > %s THEN %s END"
        " FROM generate_series(1, %s) i",
        scene.wg,
        tasks,
        len(tasks),
        scene.writer.id,
        now,
        OPEN,
        OPEN,
        now,
        OPEN,
        now,
        OPEN + ENDED,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at, state, github_at,"
        f" read_at, tried_at) SELECT %s, 1, {TAG}, %s, 'example-org/repo-' || (i %% %s), i, 'device', %s,"
        " 'open', %s, %s, %s FROM generate_series(1, %s) i",
        scene.wg,
        scene.org,
        REPOS,
        now,
        now,
        now,
        now,
        OPEN + ENDED,
    )
    for table in SEEDED:
        desk.execute(f"ANALYZE {table}")
    return model


def measured(call: Callable[[], object], before: Callable[[], object] | None = None) -> list[float]:
    """The milliseconds of `RUNS` calls after `WARMUP`, sorted, of the first round whose slowest call is within the
    bound (at most `ROUNDS`); `before` runs untimed before each call."""
    timings: list[float] = []
    for _ in range(ROUNDS):
        for _ in range(WARMUP):
            if before is not None:
                before()
            call()
        timings = []
        for _ in range(RUNS):
            if before is not None:
                before()
            start = time.perf_counter()
            call()
            timings.append((time.perf_counter() - start) * 1000)
        if max(timings) <= BUDGET_MS:
            break
    return sorted(timings)


def report(name: str, took: list[float]) -> None:
    p95 = took[-(-len(took) * 95 // 100) - 1]
    print(f"{name}: p50 {statistics.median(took):.1f} ms, p95 {p95:.1f} ms, max {took[-1]:.1f} ms")


@pytest.fixture
def seeded(checkpoints: Checkpoints, migrated_db: HubDatabase) -> str:
    with statement_budget.fixture_setup("seeded"):
        task = seed(checkpoints)
    quiet(migrated_db, *SEEDED)
    return task


@pytest.mark.timing
def test_the_jobs_statements_within_100_ms(checkpoints: Checkpoints, seeded: str) -> None:
    hub, desk, scene = checkpoints.outbox.hub, checkpoints.outbox.desk, checkpoints.scene
    later = timedelta(seconds=linked.RECHECK_OPEN_S + 1)

    def due() -> None:
        with transaction(hub.pool) as connection:
            assert len(linked.due(connection, str(scene.org), hub.clock() + later)) == linked.REPOS_PER_PASS

    took = measured(due)
    report("due pull requests", took)
    assert took[-1] <= BUDGET_MS
    # the open links' pull requests read merged: the settling writes them (the test's own SQL, untimed)
    desk.execute("UPDATE hub.pr_link_pull SET state = 'merged' WHERE number <= %s", OPEN)
    settled: list[int] = []

    def settle() -> None:
        with transaction(hub.pool) as connection:
            settled.append(len(linked.settle(connection, hub.clock())))

    def unsettle() -> None:
        # the links a settling wrote, back to no watch row (the test's own SQL, untimed)
        desk.execute("DELETE FROM hub.pr_link_watch WHERE wg_id = %s", scene.wg)

    took = measured(settle, unsettle)
    assert set(settled) == {linked.SETTLE_MAX}
    report("settling 200 links", took)
    assert took[-1] <= BUDGET_MS
    unsettle()
    while settled[-1]:
        settle()
    took = measured(settle)
    assert set(settled[-RUNS:]) == {0}
    report("settling, nothing to settle", took)
    assert took[-1] <= BUDGET_MS


@pytest.mark.timing
def test_the_routes_within_100_ms(checkpoints: Checkpoints, seeded: str) -> None:
    scene = checkpoints.scene
    numbers = itertools.count(1)
    # links of the request's own form, made through the route of a person's link
    task = seeded
    tags = [context.pr_link_tag(context.pr_link_key(WK), "o/r", number) for number in range(1, linked.NAMES_MAX + 1)]
    for tag in tags:
        body = {"epoch": 1, "tag": tag, "sealed": "S" * 378 + "Q", "task_id": task}
        response = scene.writer.browser.post(f"/v1/workgroups/{scene.wg}/pr-links", json=body, extensions=NOT_CONTRACT)
        assert response.status_code == 201, response.text
    path = f"/v1/workgroups/{scene.wg}/pr-links/pulls"

    def name() -> None:
        # each call names the 50 links anew (another number: a member's name replaces a member's)
        number = next(numbers)
        items = [{"epoch": 1, "tag": tag, "repo": "o/r", "number": number} for tag in tags]
        response = scene.writer.browser.post(path, json={"items": items}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text

    took = measured(name)
    report("POST pr-links/pulls (50 items)", took)
    assert took[-1] <= BUDGET_MS
    # the installation's 1000 repositories as the synchronizer keeps them (`hub.installation_reach`)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)",
        scene.org,
        sorted(f"example-org/repo-{index}" for index in range(1000)),
        checkpoints.outbox.hub.clock(),
    )
    state = checkpoints.outbox.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(scene.org)))
    try:
        client = checkpoints.client()

        def listed() -> None:
            response = client.get("/v1/device/core-repos", extensions=NOT_CONTRACT)
            assert response.status_code == 200, response.text
            assert len(response.json()["repositories"]) == 1000

        took = measured(listed)
        report("GET device/core-repos (1000)", took)
        assert took[-1] <= BUDGET_MS
    finally:
        state.hub = original
