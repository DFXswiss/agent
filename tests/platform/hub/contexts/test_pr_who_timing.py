"""PR-LIST-OPEN (owner order of 2026-12-12): the responsible task and person of a pull request within the maximum at the
hub (`GET /v1/me/pr-involvement`, ADR-930's one read with `assignee_id` and `opened`), with the volume of the largest
organization. A module of its own: its seeding is heavy, and a worker of the parallel CI run that holds it never also
schedules the latency bounds of `test_pr_who.py` behind it. Marked `timing`: it runs only in a measuring run
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, rounds_within
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.contexts.test_pr_who import (  # the fixtures by name, as pytest finds them in this module
    BODY,
    BOUND_S,
    ROUTE,
    ask,
    at,
    created,
    fresh_budget,  # noqa: F401
    hidden_workgroup,
    ops,  # noqa: F401
    titled,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import seeding

WARMUP, RUNS = 5, 40
SEEDED = ("hub.task", "hub.pr_link", "hub.pr_involvement")
"""The tables the test's seed fills, quieted before the first timed read (`tests/platform/hub/quiet.py`,
CONTRIBUTING)."""


@pytest.mark.timing
def test_the_responsible_lookup_answers_within_the_maximum_at_the_95th_percentile(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    migrated_db: HubDatabase,
) -> None:
    """p95 over `RUNS` reads after `WARMUP`: 6000 links and 6000 involvement rows of other pull requests over 1000 other
    tasks, the pull request itself made by one task and touched by five more (with their title events), every epoch of
    the caller's workgroups named; a round slowed by the other workers of the parallel CI run is measured again
    (`rounds_within`), the budget unchanged."""
    scene, desk = ops.scene, ops.desk
    task, _main, _review = created(checkpoints, ops)
    for _ in range(5):
        other, session = ops.session()
        titled(ops, other, 2)
        assert involve(ops, session, done(ops, session, "github.push"), "pushed") == (200, {"replayed": False})
    others = [scene.new_task() for _ in range(1000)]
    # the test's own bulk rows, off the hub's timed pool (tests/platform/hub/seeding.py)
    with seeding(desk.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " SELECT %s, 1, substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A', (%s::uuid[])[1 + i %% 1000], %s,"
            " now() - make_interval(secs => i) FROM generate_series(1, 6000) i",
            (scene.wg, others, new_id()),
        )
        connection.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " SELECT gen_random_uuid(), %s, 1, substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A',"
            " (%s::uuid[])[1 + i %% 1000], %s, 'pushed', %s, now(), now() FROM generate_series(1, 6000) i",
            (scene.wg, others, new_id(), BODY),
        )
    with seeding(desk.hub.pool) as connection:
        connection.execute("ANALYZE hub.pr_link")
        connection.execute("ANALYZE hub.pr_involvement")
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    places = [at(scene.wg)] + [at(scene.wg, epoch=epoch) for epoch in range(2, 20)]
    places += [at(hidden_workgroup(ops)) for _ in range(10)]

    def read() -> None:
        response = scene.reader.browser.get(ROUTE, params=[("at", place) for place in places], extensions=NOT_CONTRACT)
        assert response.status_code == 200

    status, found = ask(scene.reader.browser, *places)
    assert status == 200
    assert found["tasks"][0]["task_id"] == task
    assert len(found["tasks"]) == 6
    assert all(item["opened"] for item in found["tasks"])
    took = rounds_within(read, BOUND_S * 1000, warmup=WARMUP, runs=RUNS)
    assert took[-1] <= BOUND_S * 1000, f"p95 per round {took} ms"
