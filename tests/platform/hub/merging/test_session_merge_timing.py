"""U-HUB-merging (timing, ADR-1905, ADR-1191): the registration of a session's `github.merge` (`POST
/v1/device/operations`, check H3d with `merge_requests.for_task` and its pin) answers each call within the maximum in
the hub's process, on a real PostgreSQL, over a volume: 1,000 pull requests of `dfxswiss/agent` linked to the session's
task, 50,000 rows of `hub.merge_request` of other workgroups and 20,000 pinned answers of `hub.merge_operation`.

Measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI stack
(`Timer`): every call of each path below the maximum (section 1) - a new merge request (each call another pull request),
one in place of a queued request of the hub, whose end is noted after the commit (`merge_requests.note_ended`), a
refused one (a repository the hub keeps for no organization), and the repetition of a registration (the pinned
answer). The median and the 99th percentile are printed only as an aid."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.merging.support import HEAD, grant
from tests.platform.hub.merging.test_session_merge import RELEASE, target
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS = 40
VOLUME = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
VALUES ({V7}, %(org)s, 'dfxswiss/agent', %(now)s, 'ok', 60);
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Invented change', 'dev-one', false, 'open', 'develop', 'feature', repeat('b', 40),
  %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile'
  FROM hub.core_repo r, generate_series(1, 1000) n WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT {V7}, %(org)s, r.id, n, %(task)s, 'title', %(now)s
  FROM hub.core_repo r, generate_series(1, 1000) n WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, r.id, mod(n, 1000) + 1, %(task)s, {V7}, (ARRAY['read', 'commented', 'reviewed'])[mod(n, 3) + 1],
  'operation', %(now)s
  FROM hub.core_repo r, generate_series(1, 20000) n WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, merge_sha, created_at, updated_at, ended_at)
SELECT {V7}, {V7}, {V7}, 'dfxswiss/app', n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'other-key-' || n, 'merged', repeat('c', 40), %(now)s, %(now)s, %(now)s FROM generate_series(1, 50000) n;
INSERT INTO hub.merge_operation (operation_id, wg_id, task_id, actor_id, repo, number, head_sha, epoch, tag, answer, at)
SELECT {V7}, {V7}, {V7}, {V7}, 'dfxswiss/app', n, repeat('a', 40), 1, repeat('A', 43), '{{"error": "not_found"}}',
  %(now)s FROM generate_series(1, 20000) n;
ANALYZE hub.merge_request;
ANALYZE hub.merge_operation;
ANALYZE hub.core_pull;
ANALYZE hub.core_pull_task
"""


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@pytest.mark.timing
def test_the_registration_of_a_session_s_merge_stays_below_the_maximum(
    checkpoints: Checkpoints,
    ops: Ops,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    task, session = ops.session()
    values = {"org": str(scene_.org), "task": task, "now": hub.clock()}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    assert grant(checkpoints, scene_.writer.id)[0] == 200
    quiet(migrated_db, "hub.merge_request", "hub.merge_operation", "hub.core_pull", "hub.core_pull_task")
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    numbers = itertools.count(1)
    repeated = ops.request(
        session, "github.merge", merge_release=RELEASE, merge_target=target(number=999, head="b" * 40)
    )
    assert ops.register(repeated).status_code == 200

    def new(number: int | None = None) -> Any:
        hub.clock.advance(1)
        named = target(number=number or next(numbers), head=HEAD)
        return ops.register(ops.request(session, "github.merge", merge_release=RELEASE, merge_target=named))

    def in_place() -> Any:
        ident, number = uuid7(), next(numbers)
        owner.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
            " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s, 'develop', %s,"
            " 'hub', 'auto_merge', %s, 'queued', %s, %s)",
            (ident, scene_.org, scene_.wg, number, HEAD, f"hubs-{ident}", hub.clock(), hub.clock()),
        )
        response = new(number)
        left = owner.execute("SELECT reason FROM hub.merge_request WHERE id = %s", (ident,)).fetchone()
        assert left == ("superseded",)
        return response

    def refused() -> Any:
        hub.clock.advance(1)
        return ops.register(
            ops.request(session, "github.merge", merge_release=RELEASE, merge_target=target(repo="DFXswiss/app"))
        )

    def repetition() -> Any:
        return ops.register(repeated)

    calls: dict[str, Callable[[], Any]] = {
        "new": new,
        "in place of the hub's": in_place,
        "refused": refused,
        "repetition": repetition,
    }
    for name, call in calls.items():
        call()  # warm
        found = []
        for _ in range(CALLS):
            before = len(timer.seen)
            response = call()
            assert response.status_code == 200, response.text
            found.extend(timer.seen[before:])
        worst, p99, median = figures(found)
        print(f"{name}: max {worst:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms")
        assert max(found) < BOUND_SECONDS, (name, worst)
