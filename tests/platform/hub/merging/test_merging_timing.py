"""U-HUB-merging (timing, ADR-1660, ADR-1191): every route of merge grants, merge requests and the merge freeze answers
each call within 100 ms in the hub's process, on a real PostgreSQL, over the core pull requests' own timing volume
(`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50 repositories with 1,000 pull requests each, about
303,000 task links) plus 1,000 pull requests of `dfxswiss/agent` linked to the measured task, 100,401 rows of
`hub.merge_request` (98,000 ended ones of other workgroups, 1,901 ended and 500 live ones of the measured workgroup) and
10,298 rows of `hub.merge_grant` (10,000 of other workgroups, 100 revoked and 198 open ones of the measured workgroup,
two below `grants.MAX_OPEN` with the measured person's own grant); 500 live requests are the list's cap.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below 100 ms (section 1); the 99th percentile and the
median are printed only as an aid for reports. The writes are measured on a fresh state each call, prepared through the
owner's connection outside the timer: a new request (the measured pull request's live request cancelled before), its
repetition with the same key (unchanged), a cancel of a fresh queued request and the cancel of a cancelled one
(unchanged), a new grant (the timed grant revoked before), the same open grant again, the revoke of a fresh grant and
the revoke of a revoked one (unchanged), a freeze (thawed before) and the same freeze again (unchanged)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, SEEDED_PULLS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, V7
from tests.platform.hub.quiet import quiet

HEAD = "b" * 40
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
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, {V7}, {V7}, {V7}, 'dfxswiss/app', 'develop', false, {V7}, %(now)s FROM generate_series(1, 10000) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at, revoked_by, revoked_at)
SELECT {V7}, %(org)s, %(wg)s, {V7}, 'dfxswiss/docs', 'develop', false, %(admin)s, %(now)s, %(admin)s, %(now)s
  FROM generate_series(1, 100) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, %(org)s, %(wg)s, {V7}, 'dfxswiss/docs', 'b-' || n, false, %(admin)s, %(now)s
  FROM generate_series(1, 198) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, merge_sha, created_at, updated_at, ended_at)
SELECT {V7}, {V7}, {V7}, 'dfxswiss/app', n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'other-key-' || n, 'merged', repeat('c', 40), %(now)s, %(now)s, %(now)s FROM generate_series(1, 98000) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, reason, created_at, updated_at, ended_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/backend', n, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7}, 'v1',
  'ended-key-' || n, 'refused', 'stale_head', %(now)s, %(now)s, %(now)s FROM generate_series(1, 1901) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, created_at, updated_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/front-api', n, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7},
  'v1', 'live-key-' || n, 'queued', %(now)s, %(now)s FROM generate_series(1, 500) n;
ANALYZE hub.merge_request;
ANALYZE hub.merge_grant;
ANALYZE hub.core_pull;
ANALYZE hub.core_pull_task
"""
SEEDED = (*SEEDED_PULLS, "hub.merge_request", "hub.merge_grant")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
MEASURED, CANCELLED = 500, 501
"""The pull request a new request names on every call, and the one whose fresh queued request each cancel ends."""


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume, make the admin a merge manager, grant the admin and put the timer around the app (module
    docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, wg, now = str(scene_.org), str(scene_.wg), hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": org, "user": scene_.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    task, _session = scene(checkpoints)
    values = {"org": org, "wg": wg, "task": task, "admin": scene_.admin.id, "now": now}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    admin, reader = scene_.admin.browser, scene_.reader.browser
    grants_path = f"/v1/workgroups/{wg}/merge-grants"
    requests_path = f"/v1/workgroups/{wg}/merge-requests"
    freeze_path = f"/v1/orgs/{org}/merge-freeze"
    # only a merge manager sets grants and freezes (owner decision of 2026-12-18): the admin is appointed first
    ok(admin.post(f"/v1/orgs/{org}/merge-managers", json={"person_id": scene_.admin.id}))
    own = ok(admin.post(grants_path, json={"person_id": scene_.admin.id, "repo": "DFXswiss/agent", "base": "develop"}))
    timed = {"person_id": scene_.writer.id, "repo": "dfxswiss/app", "base": "develop"}
    keys = (f"timed-key-{n}" for n in itertools.count())
    repeated = {
        "repo": "dfxswiss/agent",
        "number": 499,
        "base": "develop",
        "head_sha": HEAD,
        "idempotency_key": "same-key",
    }
    fresh: list[str] = []

    def end_live(number: int) -> None:
        owner.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', ended_at = %s, updated_at = %s"
            " WHERE repo = 'dfxswiss/agent' AND number = %s AND state IN ('queued', 'running')",
            (hub.clock(), hub.clock(), number),
        )

    def queue_one() -> None:
        end_live(CANCELLED)
        ident = uuid7()
        owner.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
            " origin, grant_id, idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent',"
            " %s, 'develop', %s, 'user', %s, 'api', %s, %s, 'queued', %s, %s)",
            (ident, org, wg, CANCELLED, HEAD, scene_.admin.id, own["id"], f"queued-{ident}", hub.clock(), hub.clock()),
        )
        fresh.append(ident)

    def revoke_timed() -> None:
        owner.execute(
            "UPDATE hub.merge_grant SET revoked_by = %s, revoked_at = %s WHERE wg_id = %s AND person_id = %s"
            " AND revoked_at IS NULL",
            (scene_.admin.id, hub.clock(), wg, scene_.writer.id),
        )

    def grant_one() -> None:
        revoke_timed()
        ident = uuid7()
        owner.execute(
            "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)"
            " VALUES (%s, %s, %s, %s, 'dfxswiss/app', 'develop', false, %s, %s)",
            (ident, org, wg, scene_.writer.id, scene_.admin.id, hub.clock()),
        )
        fresh.append(ident)

    def thaw() -> None:
        owner.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, false, %s, %s)"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = false",
            (org, scene_.admin.id, hub.clock()),
        )

    def ticked(call: Callable[[], Any]) -> Callable[[], Any]:
        """The call one second later on the hub's clock, so no two signed requests carry the same time."""

        def run() -> Any:
            hub.clock.advance(1)
            return call()

        return run

    ok(admin.post(requests_path, json=repeated))  # the request the repetition answers unchanged
    ended, revoked = uuid7(), uuid7()  # the cancelled request and the revoked grant their repetitions answer unchanged
    owner.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
        " grant_id, idempotency_key, state, reason, created_at, updated_at, ended_at) VALUES (%s, %s, %s,"
        " 'dfxswiss/agent', 502, 'develop', %s, 'user', %s, 'api', %s, 'ended-repeat', 'cancelled', 'cancelled',"
        " %s, %s, %s)",
        (ended, org, wg, HEAD, scene_.admin.id, own["id"], now, now, now),
    )
    owner.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at, revoked_by,"
        " revoked_at) VALUES (%s, %s, %s, %s, 'dfxswiss/docs', 'repeat', false, %s, %s, %s, %s)",
        (revoked, org, wg, scene_.writer.id, scene_.admin.id, now, scene_.admin.id, now),
    )
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer, task=task)
    bench.routes = {
        "GET /v1/workgroups/{wg}/merge-requests": ticked(lambda: ok(reader.get(requests_path))),
        "POST /v1/workgroups/{wg}/merge-requests (new)": ticked(
            lambda: ok(
                admin.post(
                    requests_path,
                    json={**repeated, "number": MEASURED, "idempotency_key": next(keys)},
                )
            )
        ),
        "POST /v1/workgroups/{wg}/merge-requests (repetition)": ticked(
            lambda: ok(admin.post(requests_path, json=repeated))
        ),
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel": ticked(
            lambda: ok(admin.post(f"{requests_path}/{fresh[-1]}/cancel", json={}))
        ),
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel (repeated)": ticked(
            lambda: ok(admin.post(f"{requests_path}/{ended}/cancel", json={}))
        ),
        "GET /v1/workgroups/{wg}/merge-grants": ticked(lambda: ok(reader.get(grants_path))),
        "POST /v1/workgroups/{wg}/merge-grants (new)": ticked(lambda: ok(admin.post(grants_path, json=timed))),
        "POST /v1/workgroups/{wg}/merge-grants (unchanged)": ticked(lambda: ok(admin.post(grants_path, json=timed))),
        "POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke": ticked(
            lambda: ok(admin.post(f"{grants_path}/{fresh[-1]}/revoke", json={}))
        ),
        "POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke (repeated)": ticked(
            lambda: ok(admin.post(f"{grants_path}/{revoked}/revoke", json={}))
        ),
        "GET /v1/orgs/{org}/merge-freeze": ticked(lambda: ok(reader.get(freeze_path))),
        "PUT /v1/orgs/{org}/merge-freeze": ticked(lambda: ok(admin.put(freeze_path, json={"frozen": True}))),
        "PUT /v1/orgs/{org}/merge-freeze (unchanged)": ticked(  # after the freeze above: the same state again
            lambda: ok(admin.put(freeze_path, json={"frozen": True}))
        ),
    }
    bench.resets = {
        "POST /v1/workgroups/{wg}/merge-requests (new)": lambda: end_live(MEASURED),
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel": queue_one,
        "POST /v1/workgroups/{wg}/merge-grants (new)": revoke_timed,
        "POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke": grant_one,
        "PUT /v1/orgs/{org}/merge-freeze": thaw,
    }
    return bench


@pytest.mark.timing
def test_every_route_of_merge_requests_stays_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
