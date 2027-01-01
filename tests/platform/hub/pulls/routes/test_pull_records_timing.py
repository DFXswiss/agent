"""The records of a pull request answer within the maximum (the owner's rule for every Agent API endpoint, ADR-1191
section 6; docs/platform/pull-request-records.md, "The Agent API"): `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`
with its counts and records at the head, every page of `.../records` and `/v1/orgs/{org}/records/{record}/findings`, on
a scene of 5 coordinated repositories of 400 pull requests each, every pull request with 18 records over 3 heads (both
review runs at each head, four other kinds at the two newer ones, the local CI record with 12 jobs, the visual review
record with its clear facts of #2353, and the release record of each type at the two newer ones, #2351), and one busy
pull request with 300 heads of 2 review records of 50 findings each and 2 notices each and the release record of each
type at its head (1,202 records, 30,000 findings).

Measured, `ROUNDS` times each: the pull request of 20 pull requests and of the busy one, every page of the records of
the busy one and of 5 others, each with its total, the first pages of 10 of every head and of the earlier heads
(`heads=earlier`), and the findings of 40 records of the busy one, whole and the first 10 by class - every single
request through the hub app as a member's signed request, from the client's call to its answer. Every request and every
statement of the routes the hub records (`agent_hub.http.timing`) must hold the bound - no percentile and no second
round (ADR-1191 section 2). The test prints the figures of the hub call inventory. Marked `timing`: it runs only in a
measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, maximum, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.quiet import quiet

REPOS, PULLS, HEADS, BUSY_HEADS = 5, 400, 3, 300
ROUNDS = 3
BOUND_MS = maximum.DEFAULT_MS
ROUTES = (
    "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}",
    "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records",
    "GET /v1/orgs/{org}/records/{record}/findings",
)
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
HEAD = "lpad(to_hex(h), 40, '0')"
CI_JOBS = 12
LOCAL_CI_FACTS = ", ".join(
    f"CASE WHEN k.kind = 'local_ci' THEN {value} END"
    for value in (
        "repeat('e', 40)",
        f"%(now)s - make_interval(mins => {HEADS} * 10 - h * 10 + k.n)",
        "true",
        f"ARRAY(SELECT 'job-' || j FROM generate_series(1, {CI_JOBS}) j)",
        f"array_fill('pass'::text, ARRAY[{CI_JOBS}])",
        f"array_fill(0, ARRAY[{CI_JOBS}])",
        f"array_fill(1000, ARRAY[{CI_JOBS}])",
        f"array_fill(600000, ARRAY[{CI_JOBS}])",
        f"array_fill(repeat('d', 64), ARRAY[{CI_JOBS}])",
    )
)
"""The facts of a local CI record of `CI_JOBS` jobs (`base_sha` to `ci_digests`), null on every other kind."""
RELEASES = (
    "(VALUES ('release_review', 'pass', 0::smallint, 7), ('security_review', 'fail', 2::smallint, 8))"
    " AS k(type, outcome, findings, n)"
)
"""The release record of each type (#2351): a passed release review and a failed security review."""
VISUAL = (
    "CASE WHEN k.kind = 'visual_review' THEN lpad(to_hex(h + 1000000), 40, '0') END,"
    " CASE WHEN k.kind = 'visual_review' THEN 'approved' END, CASE WHEN k.kind = 'visual_review' THEN 0 END,"
    " CASE WHEN k.kind = 'visual_review' THEN 3 END, CASE WHEN k.kind = 'visual_review' THEN repeat('e', 64) END"
)
"""The clear facts of a visual review record (migration `20261223202000_pull_record_visual`), NULL on every other
kind: the reviewed head, an approval without defects of three baselines and their digest."""
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s, %(now)s, %(now)s, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author', false, 'open', 'develop', 'feature-' || n,
  lpad(to_hex(CASE WHEN n = 1 AND r.full_name = 'example-org/repo-1' THEN {BUSY_HEADS} ELSE {HEADS} END), 40, '0'),
  %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n WHERE r.org_id = %(org)s;
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints, base_sha, ran_at, ci_private, ci_jobs, ci_outcomes, ci_exits, ci_durations_ms,
  ci_timeouts_ms, ci_digests, visual_base_sha, visual_result, visual_defects, visual_files, visual_digest)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, k.kind, {HEAD},
  CASE WHEN k.kind IN ('closing', 'notice') THEN NULL ELSE %(wg)s::uuid END,
  CASE WHEN k.kind IN ('closing', 'notice') THEN NULL ELSE %(wg)s::uuid END,
  %(now)s - make_interval(mins => {HEADS} * 10 - h * 10 + k.n), k.run, CASE WHEN k.run IS NULL THEN NULL ELSE 2 END,
  CASE WHEN k.run IS NULL THEN NULL ELSE ARRAY['model-a', 'model-b'] END, CASE WHEN k.run IS NULL THEN NULL ELSE 1 END,
  CASE WHEN k.run IS NULL THEN NULL ELSE 2 END, CASE WHEN k.run IS NULL THEN NULL ELSE 3 END, {LOCAL_CI_FACTS},
  {VISUAL}
FROM hub.core_pull p CROSS JOIN generate_series(1, {HEADS}) h
CROSS JOIN (VALUES ('review', 1::smallint, 1), ('review', 2::smallint, 2), ('local_ci', NULL, 3),
  ('visual_review', NULL, 4), ('closing', NULL, 5), ('notice', NULL, 6)) AS k(kind, run, n)
WHERE p.org_id = %(org)s AND NOT (p.number = 1 AND p.head_sha = lpad(to_hex({BUSY_HEADS}), 40, '0'))
  AND (k.kind = 'review' OR h > 1);
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, 1, k.kind, {HEAD},
  CASE WHEN k.run IS NULL THEN NULL ELSE %(wg)s::uuid END,
  CASE WHEN k.run IS NULL THEN NULL ELSE %(wg)s::uuid END,
  %(now)s - make_interval(mins => {BUSY_HEADS} * 10 - h * 10 + k.n),
  k.run, CASE WHEN k.run IS NULL THEN NULL ELSE 3 END,
  CASE WHEN k.run IS NULL THEN NULL ELSE ARRAY['model-a', 'model-b', 'model-c'] END,
  CASE WHEN k.run IS NULL THEN NULL ELSE 10 END, CASE WHEN k.run IS NULL THEN NULL ELSE 20 END,
  CASE WHEN k.run IS NULL THEN NULL ELSE 20 END
FROM hub.core_pull p CROSS JOIN generate_series(1, {BUSY_HEADS}) h
CROSS JOIN (VALUES ('review', 1::smallint, 1), ('review', 2::smallint, 2), ('notice', NULL, 3), ('notice', NULL, 4))
  AS k(kind, run, n)
WHERE p.org_id = %(org)s AND p.number = 1 AND p.head_sha = lpad(to_hex({BUSY_HEADS}), 40, '0');
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, release_type,
  release_outcome, release_findings, release_base)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, 'release', {HEAD}, %(wg)s, %(wg)s,
  %(now)s - make_interval(mins => {HEADS} * 10 - h * 10 + k.n), k.type, k.outcome, k.findings, 'staging'
FROM hub.core_pull p CROSS JOIN generate_series(2, {HEADS}) h CROSS JOIN {RELEASES}
WHERE p.org_id = %(org)s AND NOT (p.number = 1 AND p.head_sha = lpad(to_hex({BUSY_HEADS}), 40, '0'));
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, release_type,
  release_outcome, release_findings, release_base)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, 1, 'release', p.head_sha, %(wg)s, %(wg)s, %(now)s - make_interval(mins => k.n),
  k.type, k.outcome, k.findings, 'staging'
FROM hub.core_pull p CROSS JOIN {RELEASES}
WHERE p.org_id = %(org)s AND p.number = 1 AND p.head_sha = lpad(to_hex({BUSY_HEADS}), 40, '0');
INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm)
SELECT r.id, f, %(org)s, CASE WHEN f <= 10 THEN 'merge_blocker' WHEN f <= 30 THEN 'task_todo' ELSE 'hint' END,
  CASE WHEN f <= 10 THEN 'security' END
FROM hub.pull_record r CROSS JOIN generate_series(1, 50) f WHERE r.org_id = %(org)s AND r.passes = 3;
ANALYZE hub.core_repo, hub.core_pull, hub.pull_record, hub.pull_finding
"""
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.pull_record", "hub.pull_finding")
"""The tables `SEED` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""


def pages_of_ten(
    timed: Callable[..., tuple[dict[str, Any], float]], pulls: list[str], findings: list[str]
) -> list[float]:
    """The milliseconds of the first pages of 10: the records of every head and of the earlier heads of `pulls`, the
    busy one first, the newest and the oldest first, and the findings by class of each path of `findings`."""
    took: list[float] = []
    for pull in pulls:
        whole, ms = timed(f"{pull}/records", limit="10")
        earlier, earlier_ms = timed(f"{pull}/records", limit="10", heads="earlier")
        assert (len(whole["records"]), len(earlier["records"])) == (10, 10)
        assert earlier["total"] == ((BUSY_HEADS - 1) * 4 if pull == pulls[0] else 10)
        took += [ms, earlier_ms]
        for params in ({}, {"heads": "earlier"}):  # the oldest first, and the page after it
            turned, turned_ms = timed(f"{pull}/records", limit="10", sort="oldest", **params)
            took.append(turned_ms)
            if turned["next"] is not None:
                took.append(timed(f"{pull}/records", limit="10", sort="oldest", before=turned["next"], **params)[1])
    for path in findings:
        answer, ms = timed(path, limit="10", order="class")
        assert (len(answer["findings"]), answer["total"]) == (10, 50)
        took.append(ms)
    return took


@pytest.mark.timing
def test_every_request_of_the_records_of_a_pull_request_stays_below_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    scene = desk.scene
    for statement in SEED.split(";"):
        owner.execute(statement, {"org": scene.org, "wg": scene.wg, "now": desk.hub.clock()})
    quiet(migrated_db, *SEEDED)
    base = f"/v1/orgs/{scene.org}"
    busy = f"{base}/pulls/example-org/repo-1/1"
    reader = scene.reader.browser

    def timed(path: str, **params: str) -> tuple[dict[str, Any], float]:
        start = time.perf_counter()
        response = reader.get(path, params=params)
        took = (time.perf_counter() - start) * 1000
        assert response.status_code == 200, response.text
        return dict(response.json()), took

    def pages(pull: str) -> tuple[list[dict[str, Any]], list[float]]:
        rows: list[dict[str, Any]] = []
        took: list[float] = []
        before: str | None = None
        while True:
            answer, ms = timed(f"{pull}/records", **({"before": before} if before else {}))
            rows += answer["records"]
            took.append(ms)
            before = answer["next"]
            if before is None:
                return rows, took

    pulls = [busy] + [f"{base}/pulls/example-org/repo-{1 + n % REPOS}/{2 + n}" for n in range(20)]
    # the warm-up, not measured: the busy pull request's records and the head's records of each
    busy_rows, _took = pages(busy)
    assert len(busy_rows) == BUSY_HEADS * 4 + 2
    head = timed(busy)[0]
    found = [(item["kind"], (item.get("release") or {}).get("type")) for item in head["head_records"]]
    assert found == [
        ("review", None),
        ("review", None),
        ("release", "release_review"),
        ("release", "security_review"),
        ("notice", None),
    ]
    # a head of the other pull requests holds a visual review record, which the pull request answers with its facts
    other = timed(pulls[1])[0]["head_records"]
    assert [item["visual"] for item in other if item["kind"] == "visual_review"] == [
        {"base_sha": f"{HEADS + 1_000_000:040x}", "result": "approved", "defects": 0, "files": 3, "digest": "e" * 64}
    ]
    reviews = [item["id"] for item in busy_rows if item["kind"] == "review"][:40]
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: list[float] = []
    for _ in range(ROUNDS):
        took += [timed(pull)[1] for pull in pulls]
        for pull in pulls[:6]:
            took += pages(pull)[1]
        for record in reviews:
            answer, ms = timed(f"{base}/records/{record}/findings")
            assert len(answer["findings"]) == 50
            took.append(ms)
        took += pages_of_ten(timed, pulls[:6], [f"{base}/records/{record}/findings" for record in reviews])
    snapshot = figures.snapshot()
    for route in ROUTES:
        statements = [kept for kept in snapshot.statements if kept.owner == route]
        longest = max(statements, key=lambda kept: kept.largest)
        hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == route)
        # the figures of the hub call inventory
        print(
            f"{route}: slowest {hub * 1000:.1f} ms at the hub; {sum(kept.count for kept in statements)} statements,"
            f" the longest {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
        )
        assert hub * 1000 <= BOUND_MS, f"{route}: a request took {hub * 1000:.1f} ms at the hub"
        assert longest.largest * 1000 <= BOUND_MS, f"{route}: a statement over {BOUND_MS} ms: {longest}"
    print(f"{len(took)} requests; slowest {max(took):.1f} ms at the client")
    assert snapshot.failures == 0
    assert max(took) <= BOUND_MS, f"a request took {max(took):.1f} ms ({sorted(took)[-10:]})"
