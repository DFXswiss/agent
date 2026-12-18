"""U-HUB-merging (timing, ADR-1684, ADR-1191): both routes of release approvals answer each call within 100 ms in the
hub's process, on a real PostgreSQL, and so does every statement they run, over the core pull requests' own timing
volume (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50 repositories with 1,000 pull requests each,
about 303,000 task links) plus 1,000 pull requests of `dfxswiss/agent` into `main` linked to the measured task,
10,199 release grants (10,000 of other workgroups, 199 of the measured one), 20,199 approval passkeys (20,000 of other
people, 199 of the measured workgroup's approvers) and 101,699 release approvals: 100,000 of other organizations,
1,000 of other pull requests of the measured organization, 500 of older heads of the measured pull request and 198 of
its current head - about twice the cap of the list (`release_approvals.SHOWN`), so the list is cut and the count reads
them all - and the repeated one.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below 100 ms (section 1); the statements by the
hub's own recording (`agent_hub.http.timing`), each one below 100 ms as well. The 99th percentile and the median are
printed only as an aid for reports. A new approval is measured on a fresh head each call: the reader's head of the
measured pull request moves through the owner's connection before the call, and the passkey signs the new text,
both outside the timer; the repetition approves the same head with the same passkey again (unchanged)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.merging import release_approvals
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, SEEDED_PULLS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.merging.approvals_support import Passkey
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, V7
from tests.platform.hub.quiet import quiet

HEAD = "b" * 40
MEASURED, REPEATED = 500, 499
"""The pull request whose head moves for every new approval, and the one whose approval the repetition sends again."""
APPROVERS = 198
"""The approvers of the measured head, each with a release grant: with the admin's own grant two below
`grants.MAX_OPEN`, and about twice the list's cap."""
VOLUME = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
VALUES ({V7}, %(org)s, 'dfxswiss/agent', %(now)s, 'ok', 60);
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Invented change', 'dev-one', false, 'open', 'main', 'feature', repeat('b', 40),
  %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile'
  FROM hub.core_repo r, generate_series(1, 1000) n WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT {V7}, %(org)s, r.id, n, %(task)s, 'title', %(now)s
  FROM hub.core_repo r, generate_series(1, 1000) n WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
CREATE TEMP TABLE approver AS
SELECT n, {V7} AS person, decode(lpad(to_hex(n), 32, '0'), 'hex') AS credential FROM generate_series(1, {APPROVERS}) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, {V7}, {V7}, {V7}, 'dfxswiss/agent', 'main', true, {V7}, %(now)s FROM generate_series(1, 10000) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, %(org)s, %(wg)s, a.person, 'dfxswiss/agent', 'main', true, %(admin)s, %(now)s FROM approver a;
INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, created_at)
SELECT decode('ee' || lpad(to_hex(n), 38, '0'), 'hex'), {V7}, '\\x04'::bytea || decode(repeat('11', 64), 'hex'), %(now)s
  FROM generate_series(1, 20000) n;
INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, created_at)
SELECT a.credential, a.person, '\\x04'::bytea || decode(repeat('22', 64), 'hex'), %(now)s FROM approver a;
INSERT INTO hub.release_approval (id, org_id, wg_id, repo, number, base, head_sha, credential_id, approved_by,
  signature, created_at)
SELECT {V7}, {V7}, {V7}, 'dfxswiss/agent', n, 'main', repeat('a', 40), decode(lpad(to_hex(n), 8, '0'), 'hex'), {V7},
  repeat('s', 900), %(now)s FROM generate_series(1, 100000) n;
INSERT INTO hub.release_approval (id, org_id, wg_id, repo, number, base, head_sha, credential_id, approved_by,
  signature, created_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', 1 + mod(n, 400), 'main', repeat('b', 40),
  decode(lpad(to_hex(n), 8, '0'), 'hex'), {V7}, repeat('s', 900), %(now)s FROM generate_series(1, 1000) n;
INSERT INTO hub.release_approval (id, org_id, wg_id, repo, number, base, head_sha, credential_id, approved_by,
  signature, created_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', {MEASURED}, 'main', lpad(to_hex(n), 40, 'c'),
  decode(lpad(to_hex(n), 8, '0'), 'hex'), {V7}, repeat('s', 900), %(now)s FROM generate_series(1, 500) n;
INSERT INTO hub.release_approval (id, org_id, wg_id, repo, number, base, head_sha, credential_id, approved_by,
  signature, created_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', {MEASURED}, 'main', repeat('b', 40), a.credential, a.person,
  repeat('s', 900), %(now)s FROM approver a;
ANALYZE hub.release_approval;
ANALYZE hub.approval_passkey;
ANALYZE hub.merge_grant;
ANALYZE hub.core_pull;
ANALYZE hub.core_pull_task
"""
SEEDED = (*SEEDED_PULLS, "hub.merge_grant", "hub.approval_passkey", "hub.release_approval")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
GET = "GET /v1/workgroups/{wg}/release-approvals"
NEW = "POST /v1/workgroups/{wg}/release-approvals (new)"
SAME = "POST /v1/workgroups/{wg}/release-approvals (unchanged)"
ROUTES = {GET: GET, NEW: "POST /v1/workgroups/{wg}/release-approvals", SAME: "POST /v1/workgroups/{wg}/release-approvals"}
"""Each measured call and the owner its statements are recorded under (`timing.Owner.name`)."""


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume, give the admin a release grant and a passkey, and put the timer around the app."""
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
    path = f"/v1/workgroups/{wg}/release-approvals"
    grant = {"person_id": scene_.admin.id, "repo": "dfxswiss/agent", "base": "main", "release": True}
    ok(admin.post(f"/v1/workgroups/{wg}/merge-grants", json=grant))
    key = Passkey(checkpoints, scene_.admin.id)
    repeated = key.body(REPEATED)
    ok(admin.post(path, json=repeated))  # the approval the repetition answers unchanged
    heads = (f"{n:040x}" for n in itertools.count(1))
    head = [HEAD]

    def move_head() -> None:
        head[0] = next(heads)
        owner.execute(
            "UPDATE hub.core_pull SET head_sha = %s WHERE number = %s AND repo_id = (SELECT id FROM hub.core_repo"
            " WHERE org_id = %s AND full_name = 'dfxswiss/agent')",
            (head[0], MEASURED, org),
        )

    def ticked(call: Callable[[], Any]) -> Callable[[], Any]:
        """The call one second later on the hub's clock, so no two signed requests carry the same time."""

        def run() -> Any:
            hub.clock.advance(1)
            return call()

        return run

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer, task=task)
    bench.routes = {
        GET: ticked(lambda: ok(reader.get(path, params={"repo": "dfxswiss/agent", "number": str(MEASURED)}))),
        NEW: ticked(lambda: ok(admin.post(path, json=key.body(MEASURED, head=head[0])))),
        SAME: ticked(lambda: ok(admin.post(path, json=repeated))),
    }
    bench.resets = {NEW: move_head}
    return bench


@pytest.mark.timing
def test_both_routes_of_release_approvals_and_their_statements_stay_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    listed = ok(
        checkpoints.scene.reader.browser.get(
            f"/v1/workgroups/{checkpoints.scene.wg}/release-approvals",
            params={"repo": "dfxswiss/agent", "number": str(MEASURED)},
        )
    )
    assert (len(listed["approvals"]), listed["cut"]) == (release_approvals.SHOWN, True)
    measured: dict[str, list[float]] = {}
    slowest: dict[str, tuple[float, str]] = {}
    for name in bench.routes:
        fresh = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", fresh)
        measured[name] = bench.measure(name)
        statements = [found for found in fresh.snapshot().statements if found.owner == ROUTES[name]]
        assert statements, name
        top = max(statements, key=lambda found: found.largest)
        slowest[name] = (top.largest, top.shape.text)
        assert all(found.largest < BOUND_SECONDS for found in statements), name
        own = [found for found in statements if "hub.release_approval" in found.shape.text]
        assert own, name
        for found in own:
            print("statement ms max", name, round(found.largest * 1000, 2), found.shape.text)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        print("slowest statement ms", name, round(slowest[name][0] * 1000, 2), slowest[name][1])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
