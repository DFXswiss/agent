"""ADR-2939, ADR-1191: every database statement with which a build takes its pull request from the mirror
(`agent_hub.automerge.mirrored`) stays within the maximum on each single execution, on a real PostgreSQL with the stored
deliveries, pull requests, comments and reviews of a large organization.

The largest pull request read has 200 comments and 200 reviews, each with a text of the size of a review record; the
ledger has open gaps, refused deliveries and a long past, and the kept facts of a renewal lie among those of many. The
statements are timed by the hub's own figures (`agent_hub.http.timing`), which name the slowest single execution. A
module of its own: its seeding is heavy. Marked `timing`: it runs only in a measuring run, but for the plans of
`mirrored.OLDEST` and `mirrored.ARRIVING`, which every test run looks at."""

from __future__ import annotations

import gc
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.automerge import buildhours, hubfacts, mirrored, standing, unchanged
from agent_hub.deliveryledger import ledger
from agent_hub.ghmirror import losses
from agent_hub.http import timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS
from tests.platform.hub.automerge.test_hubfacts_requests import HEAD, NUMBER, STORED, stored
from tests.platform.hub.automerge.test_mirrored import HOOK, HUMAN, MERGE, PERSON, Scene, State, listed
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_mirror_session_read_timing import OWN, RAW, TABLES, TEXT, VOLUME
from tests.platform.hub.ghmirror.test_timing import _plan, _uses
from tests.platform.hub.quiet import quiet

__all__ = ["stored"]
OWNER = STORED.partition("/")[0]
CALLS, WARM = 40, 5
LAST = 1_000_000 + RAW
MERGED, BRANCHES = 20_000, 300
MERGES = f"""
WITH b AS (INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, pushed_sha, read_at, ci,
  ci_counts) SELECT gen_random_uuid(), r.org_id, r.id, 'branch-' || n, now(), repeat('b', 40), repeat('b', 40), now(),
  'none', '{{}}' FROM hub.core_repo r, generate_series(1, {BRANCHES}) n WHERE r.id = %(repo)s)
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, merge_sha, created_at, updated_at, ended_at) SELECT gen_random_uuid(), r.org_id, gen_random_uuid(),
  r.full_name, 1000 + n, 'develop', repeat('a', 40), 'hub', 'auto_merge', 'key-' || lpad(n::text, 8, '0'), 'merged',
  repeat('c', 40), r.reconciled_at - '1 day'::interval, r.reconciled_at, r.reconciled_at - '1 hour'::interval
  FROM hub.core_repo r, generate_series(1, %(many)s) n WHERE r.id = %(repo)s
"""
"""The requests of a repository that ended, and its listed branches (`standing.tips`)."""
CLOSED, REFUSED, CHECKS, FACTS = 100_000, 50_000, 300, 20_000
UNNAMED = 20_000
"""Refusals for the owner without a repository: production holds 3 505 from before the ledger kept it (2026-12-27);
those of the seed are older than the pull request, as they are for every later one."""
LARGE = 5_000
"""Pushes too large to store that the reader made good, which every build passes over."""
CHECKED = "d" * 40
MANY = 2_500
"""The rows of each kind of the head's checks: ten times what `ci.head_checks` reads of a commit, as `mirrored.OLDEST`
reads them all."""
HEAD_ROWS = f"""
INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,
  fact_digest, seq, as_of, written_at, source, owner) SELECT 50000000 + n, %(github)s,
  CASE WHEN n <= {MANY} THEN %(sha)s ELSE lpad(to_hex(n / 10), 40, '0') END, 'many-' || n, n, 777, 'invented-ci',
  'completed', 'success', sha256(n::text::bytea), 1, %(now)s, %(now)s, 'delivery', %(owner)s
  FROM generate_series(1, 200000) n;
INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of, written_at, source, owner)
  SELECT 50000000 + n, %(github)s, CASE WHEN n <= {MANY} THEN %(sha)s ELSE lpad(to_hex(n / 3), 40, '0') END,
  'many-' || n, 'success', 'hub[bot]', 1, %(now)s, %(now)s, 'delivery', %(owner)s FROM generate_series(1, 60000) n
"""
"""The check runs and statuses of the repository's commits, and of the head far more than any commit has. No test beside
them loads the head, for with them it is `too_many`."""
FLOWS, FLOWS_SMALL = 600_000, 12_000
FLOW_ROWS = f"""
INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,
  conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source, owner) SELECT 50000000 + n / 50,
  %(github)s, CASE WHEN n >= %(flows)s - {MANY} THEN %(sha)s ELSE lpad(to_hex(n / 300), 40, '0') END, n %% 50 + 1,
  '.github/workflows/ci.yml', 50000000 + n / 50, 'completed', 'success', '{{}}',
  %(now)s - (%(flows)s - n) * '1 second'::interval, sha256(n::text::bytea), 1, %(now)s, %(now)s, 'delivery', %(owner)s
  FROM generate_series(0, %(flows)s - 1) n
"""
"""The workflow runs of the repository in the order of their creation: 300 rows per commit, 50 attempts of each run, and
the head as the newest commit, so whoever walks them from the oldest on meets every other commit's first."""
DELIVERIES = 5_000
DELIVERED = f"""
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body, size,
  digest, received_at) SELECT 1000000 + n, 'past-' || n, gen_random_uuid(), 'check_run', 'completed', '{OWNER}',
  '{STORED}', '{{}}', 'x', 1, sha256(n::text::bytea), now() FROM generate_series(1, {DELIVERIES}) n
"""
"""Stored deliveries the projector has taken."""
LEDGER = f"""
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, repository_id,
  closed_at, closed_by) SELECT '{HOOK}', 'stored-' || n, 'pull_request_review', 500, 'failed', now(), now(),
  %(github)s, now(), 'stored' FROM generate_series(1, {CLOSED}) n;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, repository_id,
  closed_at, closed_by) SELECT '{HOOK}', 'refused-' || k || '-' || n, CASE k WHEN 1 THEN 'pull_request_review'
  ELSE 'deployment' END, 403, 'owner', now(), now(), CASE k WHEN 1 THEN 4711 WHEN 2 THEN %(github)s END, now(),
  'settled' FROM generate_series(1, 3) k, generate_series(1, {REFUSED}) n;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, closed_at,
  closed_by) SELECT '{HOOK}', 'unnamed-' || n, (ARRAY['check_run', 'workflow_run', 'push', 'status'])[1 + n %% 4], 403,
  'owner', now() - '20 years'::interval, now(), now(), 'settled' FROM generate_series(1, {UNNAMED}) n;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, repository_id,
  closed_at, closed_by) SELECT '{HOOK}', 'large-' || n, 'push', 413, 'size', r.reconciled_at - '2 minutes'::interval,
  now(), CASE WHEN n %% 2 = 0 THEN r.github_id END, now(), 'settled'
  FROM hub.core_repo r, generate_series(1, {LARGE}) n WHERE r.id = %(repo)s;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  repository_id) SELECT '{HOOK}', 'open-' || n, CASE WHEN n %% 2 = 0 THEN 'check_run' ELSE 'deployment' END, 500,
  'failed', now(), now(), CASE WHEN n %% 2 = 0 THEN 4711 WHEN n %% 3 = 0 THEN %(github)s END
  FROM generate_series(1, {ledger.MAX_MISSING}) n;
UPDATE hub.gh_hook_health SET open_failed = {ledger.MAX_MISSING};
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at)
  SELECT gen_random_uuid(), r.org_id, r.id,
  CASE WHEN n <= {CHECKS} THEN '{CHECKED}' ELSE md5(n::text) || '00000000' END,
  'check_run', '', 'check-' || n, 'completed', 'success', n, now()
  FROM hub.core_repo r, generate_series(1, {CLOSED}) n WHERE r.id = %(repo)s;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at) SELECT r.id, 1000 + n, r.org_id, repeat('a', 40), 'develop', jsonb_build_object(
  'heavy_rows_v2', 'success', 'text', repeat('x', 2000)), true, r.reconciled_at, r.reconciled_at
  FROM hub.core_repo r, generate_series(1, {FACTS}) n
  WHERE r.id = %(repo)s
"""
"""The ledger's gaps: stored ones, refused ones of another repository, of events of no fact in this one and without a
repository, those without a repository from before the pull request, large pushes the reader made good, and as many
open ones as are looked through (`mirrored.gapless`), half of them of checks of another repository; the checks of a
commit among many, and the kept facts of many pull requests (`unchanged.renew`, `hubfacts.keep`)."""


def _keep(connection: Any, scene: Scene) -> bool:
    """Keep a build over the kept facts of one of the many pull requests, with other facts each time, so that the write
    also keeps a version of the row (`hub.keep_row`)."""
    at = scene.clock()
    due = hubfacts.Due(scene.stored.repo, 999 + FACTS, STORED, at)
    kept = {"text": "y" * 2000, "build": uuid4().hex}
    built = hubfacts.Built("b" * 40, "develop", kept, hubfacts.Checked(read=True))
    org = UUID(str(scene.stored.desk.org))
    return hubfacts.keep(connection, org, due, at, built=built, failure=None, proven_at=at)


def _write(scene: Scene, seen: unchanged.Seen, now: datetime) -> None:
    """The two writes of the kept facts, a renewal without a build and a build (`_keep`), in one transaction."""
    with scene.stored.desk.hub.pool.connection() as connection:
        key = (scene.stored.repo, 1000 + FACTS)
        assert unchanged.renew(connection, key, seen, now, now, proven_at=now, aged_s=1) == now
        assert _keep(connection, scene)


def _written(statements: Any, facts: int) -> None:
    """Print the slowest call of each of the two writes of the kept facts (`_write`) with how many facts are kept."""
    renewal = timing.shape_of(unchanged._RENEW).digest
    for item in statements:
        if item.shape.digest == renewal:
            name = "unchanged._RENEW"
        elif item.shape.text.startswith("INSERT INTO hub.core_pull_facts "):
            name = "hubfacts.keep"
        else:
            continue
        print(f"{name}: largest {item.largest * 1000:.1f} ms of {item.count} calls, {facts:,} kept facts")


def _named(admin: Any, scene: Scene) -> dict[str, Any]:
    """The values `HEAD_ROWS` and `FLOW_ROWS` are written with for the repository and the head of the scene."""
    [[github]] = admin.execute(b"SELECT github_id FROM hub.core_repo WHERE id = %s", (scene.stored.repo,)).fetchall()
    return {"github": github, "sha": HEAD, "now": scene.clock(), "owner": OWNER}


def test_the_oldest_time_of_a_head_is_read_by_the_index_of_the_commit(
    stored: object, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a clock, so in every test run. Red before: the least creation time of the head, the newest commit, was
    looked for from the repository's oldest workflow run on (`gh_workflow_run_newest`)."""
    scene = Scene(stored, monkeypatch, State())  # type: ignore[arg-type]
    values = {"repo": scene.stored.repo, "number": NUMBER}
    with migrated_db.admin() as admin:
        admin.execute(FLOW_ROWS.encode(), {**_named(admin, scene), "flows": FLOWS_SMALL})
        admin.execute(b"ANALYZE hub.gh_workflow_run")
    with scene.stored.desk.hub.pool.connection() as connection:
        connection.execute("SET enable_seqscan = off")
        _uses(connection, mirrored.OLDEST, values, "gh_workflow_run_head", "gh_check_run_head", "gh_status_sha")
        assert "gh_workflow_run_newest" not in _plan(connection, mirrored.OLDEST, values)


def test_the_waiting_deliveries_are_read_from_the_position_on(
    stored: object, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a clock, so in every test run. Red before: the position was joined, and the primary key was walked from
    the oldest stored delivery on."""
    scene = Scene(stored, monkeypatch, State())  # type: ignore[arg-type]
    with migrated_db.admin() as admin:
        admin.execute(DELIVERED.encode())
        admin.execute(b"UPDATE hub.gh_position SET seq = %s WHERE name = 'projector'", (1_000_000 + DELIVERIES,))
        admin.execute(b"ANALYZE hub.github_delivery_raw")
        admin.execute(b"ANALYZE hub.gh_position")
    values = {"hooks": [HOOK], "repository": 7, "ahead": mirrored.AHEAD}
    with scene.stored.desk.hub.pool.connection() as connection:
        connection.execute("SET enable_seqscan = off")
        _uses(connection, mirrored.ARRIVING, values, "github_delivery_raw_pkey")


@pytest.mark.timing
def test_each_statement_of_a_build_from_the_mirror_stays_below_the_maximum(
    stored: object, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = [{**HUMAN, "id": number + 1, "body": TEXT} for number in range(OWN)]
    reviews = [{**item, "body": TEXT} for item in listed([(1, PERSON, "COMMENTED", HEAD)]) for _ in range(OWN)]
    for number, review in enumerate(reviews):
        review["id"] = number + 1
    drafts = [("ready_for_review" if n % 2 else "converted_to_draft", PERSON, n) for n in range(mirrored.DRAFTS_MAX)]
    scene = Scene(stored, monkeypatch, State(comments=comments, reviews=reviews, drafts=drafts))  # type: ignore[arg-type]
    volume = VOLUME.replace("invented-org/mirror", STORED).replace("invented-org", OWNER)
    with migrated_db.admin() as admin:
        # before the pull request's own deliveries in number, so the projector's position stays beyond them
        for statement in volume.split(";"):
            admin.execute(statement.encode())
        admin.execute(
            b"UPDATE hub.gh_position SET seq = %s, checks_through = %s WHERE name = 'projector'", (LAST, LAST)
        )
        admin.execute(MERGES.encode(), {"repo": str(scene.stored.repo), "many": MERGED})
        [[github]] = admin.execute(
            b"SELECT github_id FROM hub.core_repo WHERE id = %s", (scene.stored.repo,)
        ).fetchall()
        for statement in LEDGER.split(";\n"):
            admin.execute(statement.encode(), {"repo": str(scene.stored.repo), "github": github})
    more = ("merge_request", "core_branch", "gh_delivery_gap", "gh_hook_health", "core_check", "core_pull_facts")
    quiet(migrated_db, *(f"hub.{table}" for table in (*TABLES, *more)))
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    base = f"/repos/{STORED}"
    now = scene.clock()
    stood: Any = ()
    seen = unchanged.Seen("", "", "a" * 40, None, None, True, (), "develop", stood, now, now, False)

    def read() -> None:
        with scene.stored.desk.hub.pool.connection() as connection:
            assert len(standing.tips(connection, scene.stored.repo, scene.clock())) == BRANCHES
            # asks the ledger as every head whose rows the reader counted too does (`mirrored._lost`), and first how old
            # the head's rows are, as before a Ready keeps the facts of its draft (`hubfacts._carry`)
            mirrored.doubtful(connection, scene.stored.repo, NUMBER, scene.clock())
        held = scene.held()
        assert len(held.answer(f"{base}/issues/{NUMBER}/comments", ())) == OWN
        assert len(held.answer(f"{base}/pulls/{NUMBER}/reviews", ())) == OWN
        assert len(held.answer(f"{base}/issues/{NUMBER}/timeline", ())) == mirrored.DRAFTS_MAX
        assert held.answer(f"{base}/commits/{MERGE}/check-runs", (), MERGE) == []
        assert held.merge_of(CHECKED) is None  # the hub knows checks the mirror does not
        assert held.still()
        # why the reader's row was not read, for the count of the builds (`buildhours`)
        late, proof = scene.clock() + timedelta(seconds=mirrored.RECONCILED_S + 60), buildhours.Proof()
        with scene.stored.desk.hub.pool.connection() as connection:
            assert (
                mirrored.load(
                    scene.stored.desk.hub.pool, connection, scene.stored.repo, NUMBER, late, hooks={HOOK}, proof=proof
                )
                is None
            )
        assert proof.reason == buildhours.NOT_RECONCILED
        _write(scene, seen, now)

    for _ in range(WARM):
        read()
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    gc.collect()
    for _ in range(CALLS):
        read()
    statements = figures_now.snapshot().statements
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    with migrated_db.admin() as admin:
        [[facts]] = admin.execute(b"SELECT count(*) FROM hub.core_pull_facts").fetchall()
    _written(statements, facts)
    timed = {item.shape.digest for item in statements}
    for statement in (*mirrored.STATEMENTS, losses.LOST, unchanged._RENEW):
        assert timing.shape_of(statement).digest in timed, statement
    assert any(item.shape.text.startswith("INSERT INTO hub.core_pull_facts ") for item in statements)
    assert len(timed) >= len(mirrored.STATEMENTS) + 3
    assert [(item.shape.text[:80], item.largest) for item in statements if item.largest >= BOUND_SECONDS] == []


@pytest.mark.timing
def test_the_oldest_time_of_a_large_head_stays_below_the_maximum(
    stored: object, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`mirrored.OLDEST`, the one statement that reads every row of the head, on a head of `MANY` rows of each kind. In
    a database of its own, so its rows never lie on the disk beside the texts of the test above."""
    scene = Scene(stored, monkeypatch, State())  # type: ignore[arg-type]
    with migrated_db.admin() as admin:
        named = _named(admin, scene)
        for statement in HEAD_ROWS.split(";\n"):
            admin.execute(statement.encode(), named)
        admin.execute(FLOW_ROWS.encode(), {**named, "flows": FLOWS})
    quiet(migrated_db, "hub.gh_check_run", "hub.gh_status", "hub.gh_workflow_run")
    for index in range(WARM + CALLS):
        if index in {0, WARM}:
            figures_now = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", figures_now)
        with scene.stored.desk.hub.pool.connection() as connection:
            mirrored.doubtful(connection, scene.stored.repo, NUMBER, scene.clock())
    shape = timing.shape_of(mirrored.OLDEST).digest
    [oldest] = [item for item in figures_now.snapshot().statements if item.shape.digest == shape]
    print("OLDEST of many ms largest", round(oldest.largest * 1000, 1), oldest.count)
    assert oldest.largest < BOUND_SECONDS
