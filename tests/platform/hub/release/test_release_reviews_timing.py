"""U-HUB-release (timing, ADR-1191): every single request of the review buttons of a release pull request and every
statement they run stays below the maximum on a real PostgreSQL (docs/platform/pull-request-records.md, "How a release
is recorded").

Volume: `REVIEWS` reviews, `EARLIER` of them ended ones of the measured pull request at earlier heads and the others
finished ones of other release pull requests; `GRANTS` merge grants of other persons; the person has a grant in
`PLACES` further workgroups, which share `TARGETS` deploy targets, all but the bound one retired (`start_in`); the
running review whose state the page reads has `SUBAGENTS` subagents and `OPERATIONS` operations, beside
`ELSEWHERE` operations of other tasks.

Measured, `CALLS` times each after `WARM`: `GET /v1/orgs/{org}/release-reviews` while both reviews run, and
`POST /v1/tasks` with `release_review`, alternating a start after a replaced review and one that itself replaces a
review whose session failed; and the statement by which the job `release.records` finds what it writes. The job
`release.review_close` closes the task of the replaced review, run here after each start as the hub's jobs run it: each
of its statements is held to the same bound. The time of a request is taken around the whole app (`Timer`) and at the
hub (`agent_hub.http.timing`), that of a statement at the hub; no percentile and no second round (ADR-1191 section 2).

The second test measures `GET /v1/me/release-reviews` at the same volume and that of `ACROSS`: the first answer with the
running review above on it, a page of each list, and the answer for a pull request that is no release; and every
statement of the job `release.totals` that counts the totals of every person of these organizations.
Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.notifications import signals as worker
from agent_hub.release import record_status, review_close, totals, trust
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import REPO, repo_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.support import BASE, HEAD, NUMBER
from tests.platform.hub.release.test_release_reviews import RELEASE, SECURITY, Page
from tests.platform.hub.urgency.test_timing import WORKER

CALLS, WARM = 60, 6
REVIEWS, EARLIER, GRANTS = 50_000, 2_000, 5_000
PLACES, TARGETS = 200, 10_000
SUBAGENTS, OPERATIONS, ELSEWHERE = 60, 5_000, 200_000
SEEDED = (
    "hub.release_review_run",
    "hub.merge_grant",
    "hub.wg",
    "hub.wg_access",
    "hub.deploy_target",
    "hub.session",
    "hub.session_transition",
    "hub.operation",
)
ROUTES = {"GET /v1/orgs/{org}/release-reviews", "POST /v1/tasks"}
JOB = "release.review_close"
OWNERS = ROUTES | {f"job {JOB}"}
PLACE = "('00000000-0000-7000-8000-' || lpad({}::text, 12, '0'))::uuid"
"""The ID of a further workgroup of the person, before the scene's one."""
OTHER_TASK = "overlay(overlay(md5({}::text) placing '7' from 13) placing '8' from 17)::uuid"
"""A task of the operations `ELSEWHERE`, a UUIDv7 as the contracts ask."""
VOLUME = f"""
INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha, from_sha,
  person_id, state, reason, findings, record_id, created_at, updated_at)
SELECT {V7}, %(org)s, %(wg)s, %(repo)s, CASE WHEN n <= %(earlier)s THEN %(number)s ELSE %(number)s + n %% 500 + 1 END,
  (ARRAY['release_review', 'security_review'])[1 + n %% 2], 'main', repeat('a', 40), lpad(to_hex(n), 40, '0'),
  repeat('a', 40), %(user)s, CASE WHEN n <= %(earlier)s THEN 'ended' WHEN n %% 4 < 2 THEN 'passed' ELSE 'failed' END,
  CASE WHEN n <= %(earlier)s THEN 'session_idle' END, CASE WHEN n > %(earlier)s THEN (n %% 4) / 2 END,
  CASE WHEN n > %(earlier)s THEN {V7} END, %(now)s - make_interval(mins => n), %(now)s
  FROM generate_series(1, %(reviews)s) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, %(org)s, %(wg)s, gen_random_uuid(), 'dfxswiss/agent', 'main', true, %(user)s, %(now)s
  FROM generate_series(1, %(grants)s) n;
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT {PLACE.format("n")}, %(org)s, false, 1 FROM generate_series(1, %(places)s) n;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT {PLACE.format("n")}, %(user)s, 'write', 1 FROM generate_series(1, %(places)s) n;
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, %(org)s, {PLACE.format("n")}, %(user)s, 'dfxswiss/agent', 'main', true, %(user)s, %(now)s
  FROM generate_series(1, %(places)s) n;
INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch, header_text,
  ct, sig, created_by, created_at, updated_by, updated_at, retired_by, retired_at)
SELECT {V7}, %(org)s, {PLACE.format("(1 + n %% %(places)s)")}, 'ssh-ed25519 ' || repeat('A', 68),
  decode(repeat('01', 32), 'hex'), decode(repeat('02', 32), 'hex'), '{{}}', 1, 1, '{{}}',
  decode(repeat('03', 200), 'hex'), decode(repeat('04', 64), 'hex'), %(user)s, %(now)s, %(user)s, %(now)s,
  CASE WHEN n > 1 THEN %(user)s::uuid END, CASE WHEN n > 1 THEN %(now)s::timestamptz END
  FROM generate_series(1, %(targets)s) n;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state, created_at)
SELECT {V7}, s.task_id, s.org_id, s.wg_id, s.owner_id, s.device_id, s.id, 1, 'idle', %(now)s
  FROM hub.session s CROSS JOIN generate_series(1, %(subagents)s) n WHERE s.id = %(session)s;
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, n, CASE WHEN n %% 2 = 0 THEN 'idle' ELSE 'working' END, %(now)s, %(now)s
  FROM hub.session s CROSS JOIN generate_series(1, 200) n WHERE s.parent_session_id = %(session)s;
INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,
  decided_at, finished_at)
SELECT {V7}, CASE WHEN n <= %(operations)s THEN s.task_id ELSE {OTHER_TASK.format("(n %% 2000)")} END,
  s.id, s.org_id, s.wg_id, s.device_id, s.owner_id, 'github.get_pull_request', 'succeeded',
  %(now)s - make_interval(secs => n), %(now)s, %(now)s - make_interval(secs => n)
  FROM hub.session s CROSS JOIN generate_series(1, %(operations)s + %(elsewhere)s) n WHERE s.id = %(session)s
"""
MINE = "/v1/me/release-reviews"
ACROSS_SECONDS = 0.1
"""The bound of the read across organizations, each request and statement: the page of every pull request asks."""
ORGS, KEPT, PULLS, EACH = 500, 60, 300, 10
SEEDED_ACROSS = ("hub.org_member", "hub.core_repo", "hub.core_branch", "hub.core_pull", "hub.task")
TOTALS_JOB = "release.totals"
ORG = "('00000000-0000-7000-9000-' || lpad({}::text, 12, '0'))::uuid"
ORG_WG = "('00000000-0000-7000-a000-' || lpad({}::text, 12, '0'))::uuid"
ACROSS = f"""
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT {ORG.format("o")}, CASE WHEN m = 0 THEN %(user)s::uuid ELSE {V7} END, 'user', 'member', 1
  FROM generate_series(1, %(orgs)s) o CROSS JOIN generate_series(0, 20) m;
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
SELECT {V7}, {ORG.format("o")}, CASE WHEN o <= %(kept)s THEN 'dfxswiss/agent' ELSE 'dfxswiss/other' END, now(), 'ok', 60
  FROM generate_series(1, %(orgs)s) o;
INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)
SELECT {V7}, r.org_id, r.id, b.name, now(), b.sha FROM hub.core_repo r
  CROSS JOIN (VALUES ('main', %(base)s), ('staging', %(head)s)) b(name, sha) WHERE r.org_id < {ORG.format("1000000")};
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, {ORG.format("o")}, r.id, %(number)s - n, 'Release: staging -> main', 'github-actions', false,
  CASE WHEN n = 0 AND o < 10 THEN 'open' ELSE 'closed' END, 'main', 'staging', %(head)s, now(), now(), 'release',
  true, false, true, now(), 'reconcile' FROM generate_series(1, %(kept)s) o
  JOIN hub.core_repo r ON r.org_id = {ORG.format("o")} CROSS JOIN generate_series(0, %(pulls)s - 1) n;
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT {ORG_WG.format("((o - 1) * %(each)s + p)")}, {ORG.format("o")}, false, 1
  FROM generate_series(1, %(kept)s) o CROSS JOIN generate_series(1, %(each)s) p;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT w.id, %(user)s, 'write', 1 FROM hub.wg w WHERE w.org_id < {ORG.format("1000000")};
INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)
SELECT {V7}, w.org_id, w.id, %(user)s, 'dfxswiss/agent', 'main', true, %(user)s, %(now)s
  FROM hub.wg w WHERE w.org_id < {ORG.format("1000000")};
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {OTHER_TASK.format("(2 * o + k)")}, {ORG.format("o")}, {ORG_WG.format("(o * %(each)s)")}, %(user)s, 'working',
  %(now)s, %(now)s, %(now)s FROM generate_series(1, %(kept)s) o CROSS JOIN generate_series(0, 1) k;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)
SELECT {V7}, t.id, t.org_id, t.wg_id, t.owner_id, s.device_id, 0, CASE WHEN n = 1 THEN 'working' ELSE 'stopped' END,
  %(now)s - make_interval(mins => n) FROM hub.task t CROSS JOIN hub.session s CROSS JOIN generate_series(1, 6) n
  WHERE t.org_id < {ORG.format("1000000")} AND s.id = %(session)s;
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, n, 'working', %(now)s, %(now)s FROM hub.session s CROSS JOIN generate_series(1, 50) n
  WHERE s.org_id < {ORG.format("1000000")};
INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha, from_sha,
  person_id, state, created_at, updated_at)
SELECT {OTHER_TASK.format("(2 * o + k)")}, {ORG.format("o")}, {ORG_WG.format("(o * %(each)s)")}, r.id, %(number)s,
  (ARRAY['release_review', 'security_review'])[1 + k], 'main', %(base)s, %(head)s, %(base)s, %(user)s, 'running',
  %(now)s, %(now)s FROM generate_series(1, %(kept)s) o JOIN hub.core_repo r ON r.org_id = {ORG.format("o")}
  CROSS JOIN generate_series(0, 1) k
"""
"""What the read across organizations meets beside `VOLUME`: the person is in `ORGS` further organizations of 21
members, `KEPT` of which keep the release among `PULLS` of the repository, in nine of them open, with two running
reviews and `EACH` workgroups with a grant of the person."""


def _volume(page: Page, owner: psycopg.Connection[Any], session: str) -> None:
    """The volume of the module docstring around the running review of `session`."""
    values = {
        "org": page.desk.org,
        "wg": page.desk.wg,
        "repo": repo_id(page.checkpoints),
        "number": NUMBER,
        "user": page.writer.id,
        "now": page.desk.hub.clock(),
        "session": session,
        "reviews": REVIEWS,
        "earlier": EARLIER,
        "grants": GRANTS,
        "places": PLACES,
        "targets": TARGETS,
        "subagents": SUBAGENTS,
        "operations": OPERATIONS,
        "elsewhere": ELSEWHERE,
    }
    # the finished reviews name release records that do not exist: no measured statement reads one
    owner.execute("ALTER TABLE hub.release_review_run DROP CONSTRAINT release_review_run_record_id_fkey")
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)


def _records_statement(page: Page, owner: psycopg.Connection[Any]) -> list[float]:
    """The statement of the job `release.records`, which finds the results to write among the same reviews."""
    params = {
        "types": list(record_status.CONTEXTS),
        "orgs": [str(page.desk.org)],
        "limit": record_status.LIMIT,
        "task": None,
    }
    passes: list[float] = []
    for _ in range(WARM + CALLS):
        begun = time.perf_counter()
        owner.execute(record_status._DUE, params).fetchall()
        passes.append(time.perf_counter() - begun)
    return passes[WARM:]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_every_request_of_the_review_buttons_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    page = Page.opened(checkpoints)
    hub, browser = page.desk.hub, page.writer.browser
    page.start(SECURITY)
    _task, session = page.start(RELEASE)
    _volume(page, owner, session)
    [(bound,)] = owner.execute("SELECT id FROM hub.deploy_target WHERE retired_at IS NULL").fetchall()
    trust.install(trust.Trust(bound, bytes(32), frozenset({"x"})))
    quiet(migrated_db, *SEEDED)

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    kept = timing.Timings()
    measured: dict[str, list[float]] = {"GET release-reviews": [], "POST tasks": [], "POST tasks (replacing)": []}
    for count in range(WARM + CALLS):
        if count == WARM:
            monkeypatch.setattr(timing, "TIMINGS", kept)
            gc.collect()
        assert page.states() == ("running", "running")
        if count >= WARM:
            measured["GET release-reviews"].append(timer.seen[-1])
    close = timing.owned("job", JOB, review_close.drain)
    with real_decisions(hub.app.state.hub):
        for count in range(WARM + CALLS):
            # the review before: half of the time already ended, half of the time with a failed session, to be replaced
            # (the job closes its task)
            replacing = count % 2 == 1
            if replacing:
                owner.execute(
                    "UPDATE hub.session s SET state = 'failed' FROM hub.release_review_run v"
                    " WHERE s.task_id = v.task_id AND v.state = 'running' AND v.type = %s AND s.depth = 0",
                    (RELEASE,),
                )
            else:
                owner.execute(
                    "UPDATE hub.release_review_run SET state = 'ended', reason = 'session_idle'"
                    " WHERE state = 'running' AND type = %s",
                    (RELEASE,),
                )
            hub.clock.advance(1)
            body = page.body(page.asked(RELEASE))
            ok(browser.post("/v1/tasks", json=body))
            if count >= WARM:
                measured["POST tasks (replacing)" if replacing else "POST tasks"].append(timer.seen[-1])
            worker.wait()  # the work after the answer and the job run outside the measure of a request
            assert close(hub.app.state.hub) == int(replacing)
    assert page.desk.rows("SELECT count(*) FROM hub.release_review_run WHERE closing") == [(0,)]
    measured["statement of release.records"] = _records_statement(page, owner)

    snapshot = kept.snapshot()
    statements = [item for item in snapshot.statements if item.owner in OWNERS | {WORKER}]
    assert {item.owner for item in statements} >= OWNERS
    for name, durations in measured.items():
        longest, p99, median = figures(durations)
        print(f"{name}: {len(durations)} requests, slowest {longest:.1f} ms, p99 {p99:.1f}, median {median:.1f}")
    for item in sorted(statements, key=lambda found: -found.largest)[:8]:
        print(f"statement {item.largest * 1000:.2f} ms x{item.count} ({item.owner}): {item.shape.text[:120]}")
    assert snapshot.failures == 0
    over = {name: [value for value in found if value >= BOUND_SECONDS] for name, found in measured.items()}
    assert not any(over.values()), over
    routes = {f"{item.method} {item.route}": item.largest for item in snapshot.routes}
    assert all(routes[name] < BOUND_SECONDS for name in ROUTES), routes
    slow = [item for item in statements if item.largest >= BOUND_SECONDS]
    assert not slow, slow


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_read_across_organizations_stays_below_its_bound(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    page = Page.opened(checkpoints)
    hub, browser = page.desk.hub, page.writer.browser
    page.start(SECURITY)
    _task, session = page.start(RELEASE)
    _volume(page, owner, session)
    values = {"user": page.writer.id, "session": session, "now": hub.clock(), "number": NUMBER, "base": BASE}
    values |= {"head": HEAD, "orgs": ORGS, "kept": KEPT, "pulls": PULLS, "each": EACH}
    for statement in ACROSS.split(";"):
        owner.execute(statement, values)
    [(bound,)] = owner.execute("SELECT id FROM hub.deploy_target WHERE retired_at IS NULL").fetchall()
    trust.install(trust.Trust(bound, bytes(32), frozenset({"x"})))
    quiet(migrated_db, *SEEDED, *SEEDED_ACROSS, "hub.release_total_due")
    counting = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", counting)
    assert timing.owned("job", TOTALS_JOB, totals.drain)(hub.app.state.hub) > 0
    quiet(migrated_db, "hub.release_total", "hub.release_total_due")
    counted = [item for item in counting.snapshot().statements if item.owner == f"job {TOTALS_JOB}"]
    assert counted
    for item in sorted(counted, key=lambda found: -found.largest)[:4]:
        print(f"statement {item.largest * 1000:.2f} ms x{item.count} ({item.owner}): {item.shape.text[:120]}")
    late = [item for item in counted if item.largest >= BOUND_SECONDS]
    assert not late, late

    def ask(**query: Any) -> dict[str, Any]:
        return dict(ok(browser.get(MINE, params={"repo": REPO, "number": NUMBER, **query})))

    first = ask()
    assert (first["reviews_total"], first["places_total"]) == (KEPT + 1, PLACES + 1 + KEPT * EACH)
    states = [review["state"] for item in first["reviews"] for review in item["reviews"]]
    assert states == ["running"] * 20  # the work of a page is the largest it can be
    # the largest answer comes last: a measuring run enters the newest one (`scripts/measure_response_time.py`)
    asked: dict[str, dict[str, Any]] = {
        "no release": {"number": NUMBER + 1},
        "places": {"part": "places", "before": first["places_next_before"]},
        "reviews": {"part": "reviews", "before": first["reviews_next_before"]},
        "first": {},
    }
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    kept = timing.Timings()
    measured: dict[str, list[float]] = {name: [] for name in asked}
    for count in range(WARM + CALLS):
        if count == WARM:
            monkeypatch.setattr(timing, "TIMINGS", kept)
            gc.collect()
        for name, query in asked.items():
            ask(**query)
            if count >= WARM:
                measured[name].append(timer.seen[-1])

    snapshot = kept.snapshot()
    statements = [item for item in snapshot.statements if item.owner == f"GET {MINE}"]
    for name, durations in measured.items():
        longest, p99, median = figures(durations)
        print(f"{name}: {len(durations)} requests, slowest {longest:.1f} ms, p99 {p99:.1f}, median {median:.1f}")
    for item in sorted(statements, key=lambda found: -found.largest)[:8]:
        print(f"statement {item.largest * 1000:.2f} ms x{item.count}: {item.shape.text[:120]}")
    assert snapshot.failures == 0
    assert statements
    over = {name: [value for value in found if value >= ACROSS_SECONDS] for name, found in measured.items()}
    assert not any(over.values()), over
    slow = [item for item in statements if item.largest >= ACROSS_SECONDS]
    assert not slow, slow
