"""U-HUB-merging (timing, ADR-1660, ADR-1191): every route of merge grants, merge requests and the merge freeze answers
each call within the maximum in the hub's process, on a real PostgreSQL, over the core pull requests' own timing volume
(`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50 repositories with 1,000 pull requests each, about
303,000 task links) plus 1,000 pull requests of `dfxswiss/agent` linked to the measured task, 100,401 rows of
`hub.merge_request` (98,000 ended ones of other workgroups, 1,901 ended ones - refused, each with the 20 blockers a
request keeps at most, ADR-1822 - and 500 live ones of the measured workgroup) and
10,297 rows of `hub.merge_grant` (10,000 of other workgroups, 100 revoked and 197 open ones of the measured workgroup;
the grants of the two measured persons bring them to one below `grants.MAX_OPEN`); 500 live requests are the list's cap.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below the maximum (section 1); the 99th percentile
and the median are printed only as an aid for reports. The writes are measured on a fresh state each call, prepared
through the owner's connection outside the timer: a new request of an admin, who needs no grant, and one of a member
under a grant (the measured pull request's live request cancelled before), one in place of a queued request of the hub,
whose end is noted after the commit (`requests.note_ended`), its
repetition with the same key (unchanged), a cancel of a fresh queued request, the cancel of a fresh request that waits
in its base's merge queue (marked) and the cancel of a cancelled one (unchanged), the same open grant again, a new
grant (the timed grant revoked before), the revoke of a revoked grant (unchanged) and of a fresh one, a freeze
(thawed before) and the same freeze again (unchanged), and a new request and a cancel of an admin who has no write
access of their own."""

from __future__ import annotations

import itertools
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import basestate
from agent_hub.automerge import store as automerge_store
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.http import limits
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import basetake, executor, requests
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
  FROM generate_series(1, 197) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, merge_sha, created_at, updated_at, ended_at)
SELECT {V7}, {V7}, {V7}, 'dfxswiss/app', n, 'develop', repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'other-key-' || n, 'merged', repeat('c', 40), %(now)s, %(now)s, %(now)s FROM generate_series(1, 98000) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, reason, blockers, created_at, updated_at, ended_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/backend', n, 'develop', repeat('a', 40), 'user', %(admin)s, 'api', {V7}, 'v1',
  'ended-key-' || n, 'refused', 'assessment_failed',
  ARRAY['draft', 'review1', 'review2', 'checks', 'not_mergeable', 'changes_requested', 'pr_text', 'merge_criteria',
  'protected_path', 'merge_method', 'approvals', 'named_checks', 'quiet_time', 'guard', 'migrations', 'fork',
  'draft_hold', 'base_not_allowed', 'release_base', 'closed'],
  %(now)s, %(now)s, %(now)s FROM generate_series(1, 1901) n;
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
IN_PLACE = "POST /v1/workgroups/{wg}/merge-requests (new, in place of the hub's)"


def _without_access(owner: psycopg.Connection[Any], person: str, prepare_one: Callable[[], None]) -> Callable[[], None]:
    """The state of a call by an admin who has no write access of their own, the longest check of `grants.may_ask`."""

    def reset() -> None:
        owner.execute("UPDATE hub.wg_access SET access = 'read' WHERE user_id = %s", (person,))
        prepare_one()

    return reset


def _queue_hubs(
    owner: psycopg.Connection[Any], org: str, wg: str, now: datetime, make_room: Callable[[], None]
) -> None:
    """A request of the hub waits for the base in the measured pull request's place."""
    make_room()
    ident = uuid7()
    owner.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, reason, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s,"
        " 'develop', %s, 'hub', 'auto_merge', %s, 'queued', 'base_session', %s, %s)",
        (ident, org, wg, MEASURED, HEAD, f"hubs-{ident}", now, now),
    )


def _seed(owner: psycopg.Connection[Any], script: str, values: dict[str, Any]) -> None:
    """The statements of `script` (`SEED`, `VOLUME`), each with `values` where it names one."""
    for statement in script.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume, grant the admin and the writer and put the timer around the app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, wg, now = str(scene_.org), str(scene_.wg), hub.clock()
    _seed(owner, SEED, {"org": org, "user": scene_.reader.id, "now": now})
    task, _session = scene(checkpoints)
    _seed(owner, VOLUME, {"org": org, "wg": wg, "task": task, "admin": scene_.admin.id, "now": now})
    admin, reader = scene_.admin.browser, scene_.reader.browser
    grants_path = f"/v1/workgroups/{wg}/merge-grants"
    requests_path = f"/v1/workgroups/{wg}/merge-requests"
    freeze_path = f"/v1/orgs/{org}/merge-freeze"
    own = ok(admin.post(grants_path, json={"person_id": scene_.admin.id, "repo": "DFXswiss/agent", "base": "develop"}))
    ok(admin.post(grants_path, json={"person_id": scene_.writer.id, "repo": "DFXswiss/agent", "base": "develop"}))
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

    def queue_one(enqueued: bool = False) -> None:
        end_live(CANCELLED)
        ident = uuid7()
        at = hub.clock() if enqueued else None
        owner.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
            " origin, grant_id, idempotency_key, state, created_at, updated_at, enqueued_at, looked_at) VALUES (%s, %s,"
            " %s, 'dfxswiss/agent', %s, 'develop', %s, 'user', %s, 'api', %s, %s, 'queued', %s, %s, %s, %s)",
            (
                ident,
                org,
                wg,
                CANCELLED,
                HEAD,
                scene_.admin.id,
                own["id"],
                f"queued-{ident}",
                hub.clock(),
                hub.clock(),
                at,
                at,
            ),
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

    def thaw(frozen: bool = False) -> None:
        owner.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
            (org, frozen, scene_.admin.id, hub.clock()),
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
        "POST /v1/workgroups/{wg}/merge-requests (new, under a grant)": ticked(
            lambda: ok(
                scene_.writer.browser.post(
                    requests_path,
                    json={**repeated, "number": MEASURED, "idempotency_key": next(keys)},
                )
            )
        ),
        IN_PLACE: ticked(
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
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel (enqueued)": ticked(
            lambda: ok(admin.post(f"{requests_path}/{fresh[-1]}/cancel", json={}))
        ),
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel (repeated)": ticked(
            lambda: ok(admin.post(f"{requests_path}/{ended}/cancel", json={}))
        ),
        "GET /v1/workgroups/{wg}/merge-grants": ticked(lambda: ok(reader.get(grants_path))),
        # the call that writes comes last for each route, so the route's row (`scripts/measure_response_time.py`) is
        # never the unchanged path
        "POST /v1/workgroups/{wg}/merge-grants (unchanged)": ticked(lambda: ok(admin.post(grants_path, json=timed))),
        "POST /v1/workgroups/{wg}/merge-grants (new)": ticked(lambda: ok(admin.post(grants_path, json=timed))),
        "POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke (repeated)": ticked(
            lambda: ok(admin.post(f"{grants_path}/{revoked}/revoke", json={}))
        ),
        "POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke": ticked(
            lambda: ok(admin.post(f"{grants_path}/{fresh[-1]}/revoke", json={}))
        ),
        "GET /v1/orgs/{org}/merge-freeze": ticked(lambda: ok(reader.get(freeze_path))),
        "PUT /v1/orgs/{org}/merge-freeze": ticked(lambda: ok(admin.put(freeze_path, json={"frozen": True}))),
        "PUT /v1/orgs/{org}/merge-freeze (unchanged)": ticked(  # after the freeze above: the same state again
            lambda: ok(admin.put(freeze_path, json={"frozen": True}))
        ),
        # the thaw through the route, each call on a frozen organization, measured last: the newest successful answer
        # of the route changes the state, so its row (`scripts/measure_response_time.py`) is never the unchanged path
        "PUT /v1/orgs/{org}/merge-freeze (thaw)": ticked(lambda: ok(admin.put(freeze_path, json={"frozen": False}))),
        # an admin without write access of their own, last because the reset takes the access away
        "POST /v1/workgroups/{wg}/merge-requests (new, an admin without write access)": ticked(
            lambda: ok(
                admin.post(requests_path, json={**repeated, "number": MEASURED, "idempotency_key": next(keys)}),
            )
        ),
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel (an admin without write access)": ticked(
            lambda: ok(admin.post(f"{requests_path}/{fresh[-1]}/cancel", json={}))
        ),
    }
    bench.resets = {
        "POST /v1/workgroups/{wg}/merge-requests (new)": lambda: end_live(MEASURED),
        "POST /v1/workgroups/{wg}/merge-requests (new, under a grant)": lambda: end_live(MEASURED),
        IN_PLACE: lambda: _queue_hubs(owner, org, wg, hub.clock(), lambda: end_live(MEASURED)),
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel": queue_one,
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel (enqueued)": lambda: queue_one(enqueued=True),
        "POST /v1/workgroups/{wg}/merge-requests (new, an admin without write access)": _without_access(
            owner, scene_.admin.id, lambda: end_live(MEASURED)
        ),
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel (an admin without write access)": _without_access(
            owner, scene_.admin.id, queue_one
        ),
        "POST /v1/workgroups/{wg}/merge-grants (unchanged)": grant_one,
        "POST /v1/workgroups/{wg}/merge-grants (new)": revoke_timed,
        "POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke": grant_one,
        "PUT /v1/orgs/{org}/merge-freeze": thaw,
        "PUT /v1/orgs/{org}/merge-freeze (thaw)": lambda: thaw(frozen=True),
    }
    return bench


@pytest.mark.timing
def test_every_route_of_merge_requests_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    gave_way = owner.execute("SELECT count(*) FROM hub.merge_request WHERE reason = 'superseded'").fetchone()
    assert gave_way is not None
    assert gave_way[0] >= len(measured[IN_PLACE])  # each of these calls ended a request of the hub
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}


JOB_VOLUME = f"""
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, reason, created_at, updated_at, enqueued_at, looked_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/wallet-api', n, 'b-' || (n %% 50), repeat('a', 40), 'user', %(admin)s, 'api',
  {V7}, 'v1', 'queue-key-' || n, 'queued', 'enqueued', %(now)s, %(now)s, %(now)s, %(now)s
  FROM generate_series(1, 500) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, created_at, updated_at)
VALUES (%(measured)s, %(org)s, %(wg)s, 'dfxswiss/agent', 500, 'develop', repeat('b', 40), 'user', %(admin)s, 'api',
  %(measured)s, 'v1', 'measured-key', 'queued', %(now)s, %(now)s);
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, lease_until, claim_id, created_at, updated_at)
VALUES (%(running)s, %(org)s, %(wg)s, 'dfxswiss/agent', 501, 'b-running', repeat('b', 40), 'user', %(admin)s, 'api',
  %(running)s, 'v1', 'running-key', 'running', %(now)s, %(running)s, %(now)s, %(now)s);
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, reason, lease_until, claim_id, created_at, updated_at)
VALUES (%(expired)s, %(org)s, %(wg)s, 'dfxswiss/agent', 502, 'b-expired', repeat('b', 40), 'user', %(admin)s, 'api',
  %(expired)s, 'v1', 'expired-key', 'running', NULL, %(now)s - interval '1 minute', %(expired)s, %(now)s, %(now)s),
  (%(waiting)s, %(org)s, %(wg)s, 'dfxswiss/agent', 503, 'b-waiting', repeat('b', 40), 'user', %(admin)s, 'api',
  %(waiting)s, 'v1', 'waiting-key', 'running', 'merge_unconfirmed', %(now)s - interval '1 minute', %(waiting)s,
  %(now)s, %(now)s);
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at, merge_sha)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base,
  '{{"open": true, "heavy_rows_v2": "success", "rules_files": "none"}}'::jsonb, true, %(now)s, %(now)s,
  md5(p.number::text) || repeat('0', 8)
  FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.org_id = %(org)s
  AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, r.id, CASE WHEN n <= 60 THEN repeat('b', 40) ELSE md5(n::text) || repeat('0', 8) END,
  'check_run', 'check-' || n, 'completed', 'success', n, %(now)s
  FROM hub.core_repo r, generate_series(1, 20000) n WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, 'review',
  CASE WHEN h.old THEN md5(p.number::text) || repeat('0', 8) ELSE p.head_sha END, {V7}, {V7}, %(now)s, k, 1,
  ARRAY['model-x'], CASE WHEN h.old THEN 3 ELSE 0 END, 0, 0
  FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id, generate_series(1, 2) k,
  (VALUES (false), (true)) h (old)
  WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
UPDATE hub.core_repo SET github_id = 4242, coordinated = true WHERE org_id = %(org)s AND full_name = 'dfxswiss/agent';
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login, head_ref,
  head_sha, base_ref, base_sha, label_ids, labels, created_at, closed_at, merged_at, merge_sha, auto_merge,
  declared_switches, text_seq, text_digest, fact_digest, seq, as_of, written_at, source)
SELECT 4240000 + n, 'dfxswiss', 4242, n, 'closed', true, false, 1, 'dev-one', 'feature', repeat('b', 40), 'develop',
  repeat('a', 40), '{{}}', '{{}}', %(now)s, %(now)s, %(now)s, md5(n::text) || repeat('0', 8), false, '{{}}', 1,
  decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, %(now)s, %(now)s, 'delivery'
  FROM generate_series(1, 1000) n;
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at, updated_at,
  state, read_at, facts)
SELECT {V7}, %(org)s, %(wg)s, 'example-org/other', n, repeat('b', 40),
  (SELECT task_id FROM hub.core_pull_task WHERE org_id = %(org)s LIMIT 1), %(now)s, %(now)s, %(now)s,
  CASE WHEN n %% 2 = 0 THEN 'merged' ELSE 'open' END, %(now)s,
  jsonb_build_object('head_sha', repeat('b', 40), 'merge_commit', CASE WHEN n %% 2 = 0 THEN repeat('e', 40) END)
  FROM generate_series(1, 1000) n;
INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, read_at)
SELECT {V7}, %(org)s, r.id, 'develop', %(now)s, repeat('d', 40), %(now)s FROM hub.core_repo r
  WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
UPDATE hub.core_pull_facts k SET source_read_at = %(now)s::timestamptz - interval '1 hour',
  facts = k.facts || jsonb_build_object('base_state', CASE WHEN k.number %% 5 = 1 THEN '{{"unread": true}}'::jsonb
  ELSE jsonb_build_object('tip', repeat(CASE WHEN k.number %% 5 = 2 THEN 'e' ELSE 'd' END, 40),
  'merge_base', repeat('e', 40), 'common', jsonb_build_array('src/a.py'), 'total', 1,
  'paths', jsonb_build_array('src/a.py'), 'parents', jsonb_build_array(repeat('e', 40)), 'verified', true) END)
  FROM hub.core_repo r WHERE r.id = k.repo_id AND r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip, merge_base, common,
  own, round, state, taken_at, held_until, sent_at)
SELECT {V7}, %(org)s, p.id, {V7}, 'dfxswiss/agent', p.number, 'develop', p.head_sha, repeat('d', 40), repeat('e', 40),
  ARRAY['src/a.py'], ARRAY['src/a.py'], 1, 'sent', %(now)s::timestamptz - interval '1 hour',
  %(now)s::timestamptz - interval '30 minutes', %(now)s::timestamptz - interval '1 hour'
  FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.org_id = %(org)s
  AND r.full_name = 'dfxswiss/agent' AND p.number <= 400 AND p.number %% 5 = 4;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, policy_version,
  idempotency_key, state, reason, created_at, updated_at, looked_at, base_since, waits_for)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', n, 'develop', repeat('b', 40), 'hub', 'auto_merge', 'v1',
  'base-wait-' || n, 'queued', (ARRAY['base_session', 'base_unread', 'facts_pending', 'writer_unavailable',
  'base_taking'])[n %% 5 + 1], %(now)s::timestamptz - interval '1 hour', %(now)s, %(now)s,
  CASE WHEN n %% 5 < 4 THEN %(now)s::timestamptz - interval '1 hour' END,
  (SELECT t.id FROM hub.base_take t WHERE t.org_id = %(org)s AND t.number = n)
  FROM generate_series(1, 400) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, policy_version,
  idempotency_key, state, reason, attempts, created_at, updated_at, looked_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', n, 'develop', repeat('b', 40), 'hub', 'auto_merge', 'v1',
  'unclear-' || n, 'queued', 'unclear', 1, %(now)s, %(now)s::timestamptz - interval '2 hours', %(now)s
  FROM generate_series(401, 450) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, policy_version,
  idempotency_key, state, merge_sha, created_at, updated_at, ended_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', n, 'develop', repeat('a', 40), 'hub', 'auto_merge', 'v1',
  'merged-key-' || n, 'merged', repeat('c', 40), %(now)s, %(now)s,
  %(now)s::timestamptz - interval '2 hours' - n * interval '1 minute' FROM generate_series(2001, 4000) n;
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)
SELECT {V7}, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, k.owner_id, 'github.push',
  CASE WHEN n = 1 THEN 'executing' ELSE 'succeeded' END, %(now)s
  FROM hub.task k JOIN LATERAL (SELECT * FROM hub.session x WHERE x.task_id = k.id ORDER BY x.id LIMIT 1) s ON true,
  generate_series(1, 2000) n
  WHERE k.id = (SELECT c.task_id FROM hub.core_pull_task c JOIN hub.core_repo r ON r.id = c.repo_id
  WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent' AND c.number = 500);
INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,
  conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source, owner, event)
SELECT 90000000 + n, 4242, CASE WHEN n <= 200 THEN repeat(CASE WHEN n %% 2 = 0 THEN 'a' ELSE 'b' END, 40)
  ELSE md5((n / 20)::text) || repeat('0', 8) END, 1, '.github/workflows/w' || n / 2 %% 20 || '.yaml', n, 'completed',
  'success', '{{}}', %(now)s, sha256('x'), 1, %(now)s, %(now)s, 'delivery', 'dfxswiss', 'pull_request'
  FROM generate_series(1, 50000) n;
INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,
  fact_digest, seq, as_of, written_at, source, owner)
SELECT 90000000 + n, 4242, CASE WHEN n <= 400 THEN repeat(CASE WHEN n %% 2 = 0 THEN 'a' ELSE 'b' END, 40)
  ELSE md5((n / 50)::text) || repeat('0', 8) END, 'check-' || n / 2, n, 777, 'invented-ci', 'completed', 'success',
  sha256('x'), 1, %(now)s, %(now)s, 'delivery', 'dfxswiss' FROM generate_series(1, 100000) n;
INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of, written_at, source, owner)
SELECT 90000000 + n, 4242, CASE WHEN n <= 200 THEN repeat(CASE WHEN n %% 2 = 0 THEN 'a' ELSE 'b' END, 40)
  ELSE md5((n / 20)::text) || repeat('0', 8) END, 'status-' || n / 2, 'success', 'invented-ci[bot]', 1, %(now)s,
  %(now)s, 'delivery', 'dfxswiss' FROM generate_series(1, 50000) n;
ANALYZE hub.gh_workflow_run;
ANALYZE hub.gh_check_run;
ANALYZE hub.gh_status;
ANALYZE hub.merge_request;
ANALYZE hub.core_branch;
ANALYZE hub.base_take;
ANALYZE hub.operation;
ANALYZE hub.core_pull_facts;
ANALYZE hub.core_check;
ANALYZE hub.pull_record;
ANALYZE hub.gh_pull;
ANALYZE hub.pull_record_pull
"""
"""The job's own volume on top of `VOLUME`: 500 requests waiting in 50 merge queues of `dfxswiss/wallet-api`, the
request the assessor's read is measured on, two running requests whose lease ran out a minute ago - an ordinary one and
one that waits after a refusal that may hide a merge -, which `executor._EXPIRED` changes on each measured call (Review
2 of #4418 at fb803c50, finding 2: before, its only running request had a lease of exactly the hub's now, which the
strict `<` leaves alone, so the measured update changed no row), the hub's facts of the 1,000 pull requests of
`dfxswiss/agent`, 20,000 check runs (60 of the measured head) and the review records of runs 1 and 2 of each of those
pull requests at its head and at an older head, which the statements of the switch `finding_classes` count at the head
(#2383); the mirror's rows of GitHub's deliveries of those 1,000 pull requests, merged, and 1,000 pull requests outside
the core repositories the hub reads (`hub.pull_record_pull`), half of them merged, which a refusal that may hide a merge
reads (`executor._MERGED_KNOWN`, `executor._OUTSIDE_MERGED_KNOWN`). For the waits for the base 400 requests of
`dfxswiss/agent` whose wait ran out, 80 of each kind `basetake.OVERDUE` ends - a session that works on the head, a state
that does not read, one older than the base, a call not sent and one whose answer was lost -, 50 that may hide a merge
and 2,000 merged ones of the same base, and 2,000 operations of the task that works on the pull requests, one of them
still writing. The mirror's 50,000 workflow runs, 100,000 check runs and 50,000 statuses of the repository, 200, 400 and
200 of them of the two heads `basetake._MISSING` compares, every check on both."""
WAITS_SEEDED = {basetake.OCCUPIED: 80, basetake.UNKNOWN: 160, basetake.NOT_SENT: 80, basetake.LOST: 80}
"""The waits for the base of `JOB_VOLUME` by the reason they end with."""
MEASURED_REQUEST = "01a28a0c-0000-7000-8000-0000000005aa"
RUNNING_REQUEST = "01a28f29-0000-7000-8000-0000000005ab"
"""A running request (its claim ID is its own ID): the executor's refusal with every blocker is measured on it
(ADR-1822)."""
EXPIRED_REQUEST = "01a28f29-0000-7000-8000-0000000005ac"
WAITING_REQUEST = "01a28f29-0000-7000-8000-0000000005ad"
"""Two running requests whose lease ran out, an ordinary one and one waiting with `merge_unconfirmed` (`_EXPIRED`)."""
BLOCKERS = ["draft", "review1", "review2", "checks", "not_mergeable", "changes_requested", "pr_text", "merge_criteria",
            "protected_path", "merge_method", "approvals", "named_checks", "quiet_time", "guard", "migrations", "fork",
            "draft_hold", "base_not_allowed", "release_base", "closed"]  # fmt: skip
"""The most blockers a request keeps (`requests.BLOCKERS_MAX`)."""
JOB_CALLS = 50


def _decided_reads(pool: Any, owner: psycopg.Connection[Any], org: UUID, admin: Any) -> dict[str, list[float]]:
    """ADR-2363: while the switches `records_decide` and `e93_agent_db_authority` are on, the assessor takes the stored
    decision of the measured request's pull request (`decide.decided`): the decision's read by the pull request's key,
    which joins the organization's freeze and its revision by its key, measured frozen and thawed, `JOB_CALLS` calls
    each; the read without a freeze row and the write by the key, `decide._WRITE_GUARDED`, are measured in
    `test_decide_timing.py` of the evaluation."""
    with pool.connection() as connection:
        found = connection.execute(merge_engine._ROW, (MEASURED_REQUEST,)).fetchone()
    assert found is not None
    key = (found[14], found[15])
    reads = (("_ROW_RECORDED", decide._ROW_RECORDED), ("_ROW_RECORDED_BLOCKERS", decide._ROW_RECORDED_BLOCKERS))
    measured: dict[str, list[float]] = {}
    for frozen in (True, False):
        owner.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, now())"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
            (org, frozen, admin),
        )
        for name, statement in reads:
            durations: list[float] = []
            with pool.connection() as connection:
                pulled = connection.execute(statement, key).fetchone()
                assert pulled is not None
                # the freeze, then its revision, the repository's revision (#2383) and the release (ADR-1153)
                assert pulled[-4] is frozen
                for _ in range(JOB_CALLS):
                    started = time.perf_counter()
                    connection.execute(statement, key).fetchone()
                    durations.append(time.perf_counter() - started)
            label = f"evaluation.decide.{name} (decided, frozen {frozen})"
            measured[label] = durations
            print("ms max/p99/median", label, [round(value, 1) for value in figures(durations)])
    return measured


def _overdue_one(connection: psycopg.Connection[Any], ran_out: datetime) -> UUID:
    """The oldest request whose wait for the base ran out, which `basetake.OVERDUE_NOW` finds as well."""
    found = connection.execute(basetake.OVERDUE, {"orgs": [], "since": ran_out, "limit": 1}).fetchone()
    assert found is not None
    keys = {"orgs": [], "since": ran_out, "request": found[0]}
    assert connection.execute(basetake.OVERDUE_NOW, keys).fetchall() == [found]
    return UUID(str(found[0]))


def _repo_of(connection: psycopg.Connection[Any], org: UUID) -> UUID:
    """The row of `dfxswiss/agent`, whose mirror `JOB_VOLUME` fills."""
    found = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = 'dfxswiss/agent'", (org,)
    ).fetchone()
    assert found is not None
    return UUID(str(found[0]))


def _ended_one(connection: psycopg.Connection[Any], org: UUID) -> UUID:
    """A merged request of a listed repository, whose pull request `requests._ENDED_PULL` finds: a request that did not
    end, or one of another workgroup's repository, answers no row and measures only half of the statement."""
    ended = connection.execute(
        "SELECT id FROM hub.merge_request WHERE org_id = %s AND repo = 'dfxswiss/agent' AND number = 3000", (org,)
    ).fetchone()
    assert ended is not None
    found = connection.execute(requests._ENDED_PULL, (ended[0],)).fetchone()
    assert found is not None
    assert found[1] == 3000
    return UUID(str(ended[0]))


def _base_waits_found(connection: psycopg.Connection[Any], ran_out: datetime, keys: Any) -> None:
    """The measured waits for the base are there, each kind, and the state of the base found what it looks for."""
    assert connection.execute(basetake.ANY_WAIT).fetchone() == (True,)
    waits = connection.execute(basetake.OVERDUE, {"orgs": [], "since": ran_out, "limit": 1000}).fetchall()
    assert Counter(row[6] for row in waits) == WAITS_SEEDED
    state = connection.execute(basetake._STATE, keys).fetchone()
    assert state is not None
    assert basestate.known(state[4]) is not None, state  # the kept state
    assert state[7] is not None, state  # the newest merge into the base


@pytest.mark.timing
def test_every_statement_of_the_executors_job_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 6 for the job `merging.execute` (outside every request, held to the same bound): the expired
    leases, the bases of a pass, the next request of a base under its lock and the assessor's read (ADR-1688); and the
    statements auto-merge's hand-over adds to the device report `POST /v1/device/pr-watch` (ADR-1660 section 3): the
    executor's request of an attempt, alone and for every link of a report, the two stops, the lock timeout's two
    statements, the freeze and the live
    requests on the report's pull requests, both once per report and organization (`Link.handed` is read with
    the link's state, the repository and base of the link's pull request with its kept facts, no statement of their
    own), each of `JOB_CALLS` calls below the maximum on the volume of `VOLUME` and `JOB_VOLUME`; and the assessor's
    read of the stored decision with the freeze (`_decided_reads`, ADR-2363)."""
    prepare(checkpoints, owner, monkeypatch)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene_.org), "wg": str(scene_.wg), "admin": scene_.admin.id, "now": hub.clock()}
    values["measured"] = MEASURED_REQUEST
    values["running"] = RUNNING_REQUEST
    values["expired"] = EXPIRED_REQUEST
    values["waiting"] = WAITING_REQUEST
    for statement in JOB_VOLUME.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    filled = ("hub.core_pull_facts", "hub.core_check", "hub.gh_pull", "hub.pull_record_pull")
    mirror = ("hub.gh_workflow_run", "hub.gh_check_run", "hub.gh_status")
    quiet(migrated_db, *SEEDED, *filled, *mirror, "hub.core_branch", "hub.base_take", "hub.operation")
    now = hub.clock()
    ran_out = now - timedelta(seconds=basetake.HELD_SECONDS)
    recheck = now - timedelta(seconds=executor.RECHECK_SECONDS)
    org = UUID(str(scene_.org))
    stop = {"wg": scene_.wg, "key": "auto-" + str(uuid7()), "now": now}
    statements: dict[str, tuple[str, Any]] = {
        "executor._EXPIRED": (executor._EXPIRED, {"now": now}),
        # the bases of every organization (a writer without an organization limit) and of the writer's ready one
        "executor._BASES": (
            executor._BASES,
            {"limit": executor.BASES_PER_PASS, "recheck": recheck, "orgs": None},
        ),
        "executor._BASES (ready organization)": (
            executor._BASES,
            {"limit": executor.BASES_PER_PASS, "recheck": recheck, "orgs": [str(org)]},
        ),
        # the bases of the requests that wait for the hub's facts (`executor._settle_waiting`); the same over a backlog
        # of 300,000 queued requests in `test_waiting_timing.py`
        "executor._WAITING_BASES": (
            executor._WAITING_BASES,
            {"limit": executor.BASES_PER_PASS, "recheck": recheck},
        ),
        "executor._OLDEST (queued)": (
            executor._OLDEST,
            {"org": org, "repo": "dfxswiss/front-api", "base": "develop", "recheck": recheck},
        ),
        "executor._OLDEST (merge queue)": (
            executor._OLDEST,
            {"org": org, "repo": "dfxswiss/wallet-api", "base": "b-7", "recheck": now},
        ),
        "executor._OLDEST_WAITING": (
            executor._OLDEST_WAITING,
            {"org": org, "repo": "dfxswiss/front-api", "base": "develop", "recheck": recheck},
        ),
        # the waits for the base (`executor._settle_overdue`): whether one is there and those that ran out, asked while
        # one waits; the state of the base, asked before a write and before a base merge
        "basetake.ANY_WAIT": (basetake.ANY_WAIT, None),
        "basetake.OVERDUE": (
            basetake.OVERDUE,
            {"orgs": [], "since": ran_out, "limit": executor.BASES_PER_PASS},
        ),
        # the same question for each one found, under the lock of its base
        "basetake.OVERDUE_NOW": (
            basetake.OVERDUE_NOW,
            {"orgs": [], "since": ran_out, "request": _overdue_one(owner, ran_out)},
        ),
        "basetake._STATE": (
            basetake._STATE,
            {
                "request": MEASURED_REQUEST,
                "org": org,
                "repo": "dfxswiss/agent",
                "number": 500,
                "app": list(basestate.APP),
            },
        ),
        # who goes first on a base: the holder of its place, and without one an older request over its whole queue
        "basetake._HOLDER": (
            basetake._HOLDER,
            {
                "org": org,
                "repo": "dfxswiss/front-api",
                "base": "develop",
                "now": now,
                "created": now + timedelta(days=1),
                "request": MEASURED_REQUEST,
                "app": list(basestate.APP),
            },
        ),
        # the checks of the head before the hub's base merge beside those of the new one (`JOB_VOLUME`)
        "basetake._MISSING": (
            basetake._MISSING,
            basetake.missing_keys(_repo_of(owner, org), "a" * 40, "b" * 40),
        ),
        # the merge of a person's own account in place of a request a cancel stopped while it waits for the hub's facts
        # (`requests._end_stopped`), the end of the person's request GitHub refused that waits for those facts before
        # the person's next own merge (`requests._end_refused`, `requests.gives_way`) and the mark of the new request
        # (`requests._HIDES`), each of a live request of `VOLUME` or `JOB_VOLUME`, rolled back each call
        "requests._STOPPED_END": (requests._STOPPED_END, (now, now, org, "dfxswiss/front-api", 7)),
        "requests._REFUSED_WAITING": (requests._REFUSED_WAITING, (org, "dfxswiss/front-api", 7)),
        "requests._GIVES_WAY": (requests._GIVES_WAY, (MEASURED_REQUEST,)),
        "requests._REFUSED_NOW": (requests._REFUSED_NOW, ("act_refused", "act_refused", now, now, MEASURED_REQUEST)),
        "requests._HIDES": (requests._HIDES, (now, MEASURED_REQUEST)),
        # after each claimed request, each cancel and each request that gave way (`requests.note_ended`): one that ended
        # and one that did not
        "requests._ENDED_PULL": (requests._ENDED_PULL, (_ended_one(owner, org),)),
        "requests._ENDED_PULL (still queued)": (requests._ENDED_PULL, (MEASURED_REQUEST,)),
        "mergepolicy.engine._ROW": (merge_engine._ROW, (MEASURED_REQUEST,)),
        # the same read with the review columns, while the switch `records_decide` is on
        "mergepolicy.engine._ROW_RECORDED": (merge_engine._ROW_RECORDED, (MEASURED_REQUEST,)),
        # with the pull request's open merge blockers, while the switch `finding_classes` is on (ADR-2294), alone and
        # beside the review columns
        "mergepolicy.engine._ROW_BLOCKERS": (merge_engine._ROW_BLOCKERS, (MEASURED_REQUEST,)),
        "mergepolicy.engine._ROW_RECORDED_BLOCKERS": (merge_engine._ROW_RECORDED_BLOCKERS, (MEASURED_REQUEST,)),
        # the merge blockers of the pinned head, read right before each write (ADR-1153, amendment of 2026-12-27)
        "executor._BLOCKERS_AT_HEAD": (
            executor._BLOCKERS_AT_HEAD,
            {"org": org, "repo": "dfxswiss/agent", "number": 500, "head": "b" * 40},
        ),
        # whether the request was assessed to merge before its Review 2, and whether a release or the setting still says
        # so, read right before every send of such a write (ADR-1153, `executor._follow_gone`)
        "executor._FOLLOWS": (executor._FOLLOWS, (MEASURED_REQUEST,)),
        "executor._FOLLOW_NOW": (executor._FOLLOW_NOW, {"org": org, "repo": "dfxswiss/agent", "number": 500}),
        # the kept fact whether the pinned head changes a workflow file against the pinned base, read right before each
        # write, never before a dequeue (`executor.scoped`, ADR-1759 section 3), of a pull request of the core and of
        # one outside it
        "executor._WORKFLOWS_AT_HEAD": (
            executor._WORKFLOWS_AT_HEAD,
            {"org": org, "repo": "dfxswiss/agent", "number": 500, "head": "b" * 40, "base": "develop"},
        ),
        "executor._WORKFLOWS_OUTSIDE": (
            executor._WORKFLOWS_OUTSIDE,
            {"org": org, "repo": "example-org/other", "number": 500, "head": "b" * 40, "base": "develop"},
        ),
        # a refusal that may hide a merge reads the hub's facts of its pull request, of a pull request of the core and
        # of one outside it (`executor._unconfirmed_waits`, `executor._confirmed`; Review 1 of #4332 at 36cf67d7)
        "executor._MERGED_KNOWN": (
            executor._MERGED_KNOWN,
            {"org": org, "repo": "dfxswiss/agent", "number": 500, "head": "b" * 40},
        ),
        "executor._OUTSIDE_MERGED_KNOWN": (
            executor._OUTSIDE_MERGED_KNOWN,
            {"org": org, "repo": "example-org/other", "number": 500, "head": "b" * 40},
        ),
        # the claim of a request, here the first one of a request nothing changed (`executor._running`, `_UNTOUCHED`),
        # rolled back each call
        "executor._CLAIMED": (executor._CLAIMED, (now, MEASURED_REQUEST, now, now, MEASURED_REQUEST)),
        # whether the reader's row names a later head than the request's (`executor._head_moved`), and the time of a
        # write, kept right before its send (`executor._proof`), rolled back each call
        "executor._LATER_HEAD": (
            executor._LATER_HEAD,
            {"id": MEASURED_REQUEST, "later": timedelta(seconds=executor.LATER_SECONDS)},
        ),
        "executor._WRITTEN": (
            f"{executor._WRITTEN} RETURNING id",
            (now, RUNNING_REQUEST, RUNNING_REQUEST),
        ),
        # once per pass while a request waits: whether one still waits for the hub's facts (`executor._settle_overdue`)
        "executor._ANY_WAITING": (executor._ANY_WAITING, None),
        # when the wait after a refusal that may hide a merge began, and the return to that wait, which keeps it
        # (`executor._waited_out`, `executor._wait_unconfirmed`; Review 2 of #4332 at ac68ad7f), rolled back each call
        "executor._WAIT_BEGAN": (executor._WAIT_BEGAN, (RUNNING_REQUEST,)),
        "executor._wait_unconfirmed": (
            executor._UPDATE.format(sets=executor.WAIT_SETS),
            (executor.MERGE_UNCONFIRMED, now, now, now, RUNNING_REQUEST, RUNNING_REQUEST),
        ),
        # the begin of the wait of a running request whose merge the hub's facts prove (`executor._unsettled_end`,
        # `PROVEN`; Review 1 of #4428), rolled back each call
        "executor._unsettled_end (proven)": (
            executor._UPDATE.format(sets=executor.PROVEN_SETS),
            (executor.MERGE_UNCONFIRMED, now, RUNNING_REQUEST, RUNNING_REQUEST),
        ),
        # the refusal of a running request with every blocker it may keep (ADR-1822), rolled back after each call
        "executor._end (refused, 20 blockers)": (
            executor._UPDATE.format(sets=executor.END_SETS),
            ("refused", "assessment_failed", BLOCKERS, now, now, RUNNING_REQUEST, RUNNING_REQUEST),
        ),
        # the device report's read of auto-merge's hand-over (ADR-1660 section 3): the executor's request of an
        # attempt by its key
        "automerge.store._EXECUTED": (automerge_store._EXECUTED, (scene_.wg, "auto-" + str(uuid7()))),
        # the same for every link of a report of `ITEMS_MAX` links at once (`prefetch`)
        "automerge.store._EXECUTED_MANY": (
            automerge_store._EXECUTED_MANY,
            {
                "wgs": [scene_.wg] * 100,
                "epochs": [1] * 100,
                "tags": [f"{index:02d}" + "M" * 41 for index in range(100)],
            },
        ),
        # the report's stops of a handed attempt (`_stopped`) and the hand-over's lock timeout (`_hand_over`)
        "automerge.store._STOP_QUEUED": (automerge_store._STOP_QUEUED, stop),
        "automerge.store._STOP_LIVE": (automerge_store._STOP_LIVE, stop),
        "automerge.store._hand_over (current_setting)": ("SELECT current_setting('lock_timeout')", None),
        "automerge.store._hand_over (lock_timeout)": (
            "SELECT set_config('lock_timeout', %s, true)",
            (automerge_store.HAND_OVER_LOCK_TIMEOUT,),
        ),
        # once per report and organization: the freeze (`_frozen`) and the live requests on the report's pull requests
        # (`_held`), here the 100 pull requests of a report of `ITEMS_MAX` links, 50 of them held
        "automerge.store._frozen (merging.freeze.frozen)": (
            "SELECT frozen FROM hub.merge_freeze WHERE org_id = %s",
            (org,),
        ),
        "automerge.store._HELD": (
            automerge_store._HELD,
            {  # 451 to 500 held by `JOB_VOLUME`; the owner's requests of the same heads by `merge_request_owner_head`
                "org": org,
                "repos": ["dfxswiss/wallet-api"] * 100,
                "numbers": list(range(451, 551)),
                "heads": ["a" * 40] * 100,
                "lasting": sorted(automerge_store.HEAD_REFUSALS),
            },
        ),
    }
    measured: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        for name, (sql, params) in statements.items():
            durations = []
            for _ in range(JOB_CALLS):
                with connection.transaction(force_rollback=True):
                    started = time.perf_counter()
                    connection.execute(sql, params).fetchall()
                    durations.append(time.perf_counter() - started)
            measured[name] = durations
            print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    measured.update(_decided_reads(hub.pool, owner, org, scene_.admin.id))
    with hub.pool.connection() as connection:  # the measured read found the request it is measured on
        assert connection.execute(merge_engine._ROW, (MEASURED_REQUEST,)).fetchone() is not None
        # the reader's row (open in `VOLUME`) was found with the mirror's commit, outside the core the merged row
        core = connection.execute(executor._MERGED_KNOWN, statements["executor._MERGED_KNOWN"][1]).fetchone()
        assert core is not None
        assert core[1] is not None, core
        outside = connection.execute(executor._OUTSIDE_MERGED_KNOWN, statements["executor._OUTSIDE_MERGED_KNOWN"][1])
        assert outside.fetchone() == (True, "e" * 40)
        # the measured expiry changed both expired claims, each as `_EXPIRED` changes it (Review 2 of #4418, finding 2)
        with connection.transaction(force_rollback=True):
            expired = connection.execute(executor._EXPIRED, {"now": now}).fetchall()
            assert connection.execute(executor._ANY_WAITING).fetchone() == (True,)  # the one it put back
        changed = {str(row[executor.ID]): (row[executor.REASON], row[executor.ATTEMPTS]) for row in expired}
        assert changed.get(EXPIRED_REQUEST) == ("lease_expired", 1), changed
        assert changed.get(WAITING_REQUEST) == (executor.MERGE_UNCONFIRMED, 0), changed
        assert RUNNING_REQUEST not in changed  # its lease is the hub's now: not run out
        _base_waits_found(connection, ran_out, statements["basetake._STATE"][1])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
