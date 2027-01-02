"""U-HUB-personacts (timing, ADR-1191 section 6; Review 2 of #4464): the two reads of the releases whose offer the
job `personacts.offers` works out (`offers.LIVE`, `offers.UNANSWERED`) stay below the maximum on every call at a volume
far above production's, now that a merged release stays live while a release text of its workgroup expired within
`RECENT` or is still valid (`offers._TEXT_RECENT`).

- 2,000 release pull requests `staging` -> `main` of the release repository, one open, the others closed 30 days ago;
- 10 workgroups of the organization with a live deploy target each;
- one release request per release pull request and workgroup (20,000), all expired 30 days ago but those of two
  numbers: one valid for another 5 hours (`HELD`, live), one expired 3 days ago (`GONE`, not live);
- a stored offer (`hub.release_own`) for every workgroup and each of the newer half of the numbers (10,000), all
  without a refusal but those of `STUCK`, kept as `request_ordered` though every text of it expired 30 days ago (live
  until the job works it out again, `offers._ORDERED_KEPT`), and those of `NAMED` to `MISSING_LAST` (5,000), kept as
  `facts_missing`; the older half has no answer yet;
- the mirror's row of GitHub's delivery (`hub.gh_pull`) of every merged release, with its merge commit but for those
  after `NAMED` to `MISSING_LAST`, merged before their deliveries were stored (follow-up of #4907, point 3).

`LIVE` reads the open release, `HELD`, `STUCK` and `NAMED` in every workgroup and nothing else, never a release kept as
`facts_missing` whose merge commit the mirror does not name (`offers._MISSING_KEPT`); `UNANSWERED` reads only releases
without an answer, never `HELD`. The release requests are read per release by the index `release_request_number`
(wg_id, number) or once as a hashed set, as the planner decides; the stored offers by their primary key; the plan is
printed. The first call of both, before any plan or repeated call, and each of the `CALLS` calls after it stay below
the maximum (ADR-1191 section 1); the 99th percentile and the median are printed only as an aid."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.personacts import offers
from agent_hub.release.text import BRANCH, HEAD_BRANCH, REPO
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.merging.test_waiting_timing import V7, _plan
from tests.platform.hub.quiet import quiet

ORG = UUID("01a2c47a-0000-7000-8000-00000000c001")
RELEASE_REPO = UUID("01a2c47a-0000-7000-8000-00000000c002")
NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
CALLS = 50
PULLS = 2_000
WORKGROUPS = 10
HELD = PULLS - 1
"""The merged release whose text in every workgroup is still valid: live, though GitHub's row is 30 days old."""
GONE = PULLS - 2
"""The merged release whose texts expired 3 days ago: not live any more."""
STUCK = PULLS - 3
"""The merged release whose stored offer names `request_ordered` though its texts expired 30 days ago: live."""
NAMED = PULLS // 2 + 1
"""The merged release whose stored offer names `facts_missing` and whose merge commit the mirror names now: live."""
MISSING_LAST = PULLS // 2 + 500
"""The last of the merged releases after `NAMED` whose stored offer names `facts_missing` and whose merge commit the
mirror never named (merged before their deliveries were stored): not live (follow-up of #4907, point 3)."""
GITHUB_ID = 4700
VOLUME = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, github_id)
VALUES (%(repo)s, %(org)s, %(name)s, %(now)s, 'ok', 60, %(github)s);
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, %(repo)s, n, 'Release: staging -> main', 'github-actions', false,
  CASE WHEN n = %(pulls)s THEN 'open' ELSE 'closed' END, %(base)s, %(head)s, lpad(to_hex(n), 40, 'a'),
  %(now)s - interval '30 days', %(now)s - interval '30 days', 'release', true, false, true, %(now)s, 'reconcile'
  FROM generate_series(1, %(pulls)s) n;
INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch, header_text,
  ct, sig, created_by, created_at, updated_by, updated_at)
SELECT gen_random_uuid(), %(org)s, gen_random_uuid(), 'ssh-ed25519 ' || repeat('A', 68),
  decode(repeat('01', 32), 'hex'), decode(repeat('02', 32), 'hex'), '{{}}', 1, 1, '{{}}',
  decode(repeat('03', 200), 'hex'), decode(repeat('04', 64), 'hex'), gen_random_uuid(), %(now)s, gen_random_uuid(),
  %(now)s
  FROM generate_series(1, %(workgroups)s);
INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,
  proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)
SELECT {V7}, encode(sha256(convert_to(t.id::text || '-' || n, 'UTF8')), 'hex'), %(org)s, t.wg_id, n, repeat('b', 40),
  lpad(to_hex(n), 40, 'a'), repeat('c', 40), t.id, n, 'release text', 'proposal signature',
  %(now)s - interval '31 days',
  CASE n WHEN %(held)s THEN %(now)s + interval '5 hours' WHEN %(gone)s THEN %(now)s - interval '3 days'
    ELSE %(now)s - interval '30 days' END,
  'void', 'stale', gen_random_uuid(), %(now)s - interval '31 days', %(now)s - interval '31 days'
  FROM hub.deploy_target t, generate_series(1, %(pulls)s) n WHERE t.org_id = %(org)s;
INSERT INTO hub.release_own (wg_id, number, org_id, offer, changed_at)
SELECT t.wg_id, n, %(org)s, jsonb_build_object('act', 'rollout', 'conditions', jsonb_build_array('merged_on_github'),
  'refusals', jsonb_build_object('granted', CASE WHEN n = %(stuck)s THEN 'request_ordered'
    WHEN n BETWEEN %(named)s AND %(missing_last)s THEN 'facts_missing' END),
  'node_id', NULL, 'head', lpad(to_hex(n), 40, 'a')), %(now)s - interval '30 days'
  FROM hub.deploy_target t, generate_series(%(pulls)s / 2 + 1, %(pulls)s) n WHERE t.org_id = %(org)s;
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login, head_ref,
  head_sha, base_ref, base_sha, label_ids, labels, created_at, closed_at, merged_at, merge_sha, auto_merge,
  declared_switches, text_seq, text_digest, fact_digest, seq, as_of, written_at, source)
SELECT %(github)s * 10000 + n, split_part(%(name)s, '/', 1), %(github)s, n, 'closed', true, false, 1, 'github-actions',
  %(head)s, lpad(to_hex(n), 40, 'a'), %(base)s, repeat('b', 40), '{{}}', '{{}}', %(now)s - interval '31 days',
  %(now)s - interval '30 days', %(now)s - interval '30 days',
  CASE WHEN n BETWEEN %(named)s + 1 AND %(missing_last)s THEN NULL ELSE lpad(to_hex(n), 40, 'e') END, false, '{{}}',
  1, decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, %(now)s, %(now)s, 'delivery'
  FROM generate_series(1, %(pulls)s - 1) n
"""


@pytest.mark.timing
def test_the_releases_the_offers_job_reads_stay_below_the_maximum_at_volume(
    owner: psycopg.Connection[Any], writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    seed = {
        "org": ORG,
        "repo": RELEASE_REPO,
        "name": REPO,
        "base": BRANCH,
        "head": HEAD_BRANCH,
        "now": NOW,
        "pulls": PULLS,
        "workgroups": WORKGROUPS,
        "held": HELD,
        "gone": GONE,
        "stuck": STUCK,
        "named": NAMED,
        "missing_last": MISSING_LAST,
        "github": GITHUB_ID,
    }
    for statement in VOLUME.split(";"):
        owner.execute(statement, seed)
    tables = ("hub.core_repo", "hub.core_pull", "hub.deploy_target", "hub.release_request", "hub.release_own")
    quiet(migrated_db, *tables, "hub.gh_pull")
    recent = NOW - offers.RECENT
    asked = {"base": BRANCH, "head": HEAD_BRANCH, "repo": REPO, "recent": recent, "limit": offers.RELEASES}
    statements = {"offers.LIVE": offers.LIVE, "offers.UNANSWERED": offers.UNANSWERED}
    first: dict[str, list[float]] = {}
    with writer.transaction(force_rollback=True):  # what each finds, and the time of its first call with its fetch
        started = time.perf_counter()
        live = writer.execute(offers.LIVE, asked).fetchall()
        first["offers.LIVE"] = [time.perf_counter() - started]
        assert sorted({int(row[2]) for row in live}) == [NAMED, STUCK, HELD, PULLS]
        assert len(live) == 4 * WORKGROUPS
        started = time.perf_counter()
        unanswered = writer.execute(offers.UNANSWERED, asked).fetchall()
        first["offers.UNANSWERED"] = [time.perf_counter() - started]
        assert len(unanswered) == offers.RELEASES
        assert {int(row[2]) for row in unanswered} <= set(range(1, PULLS // 2 + 1))  # only releases without an answer
    print("ms first", {name: round(took * 1000, 1) for name, (took,) in first.items()})
    for name, sql in statements.items():
        nodes = _plan(writer, sql, asked)
        print("plan", name, sorted({str(node.get("Index Name")) for node in nodes if node.get("Index Name")}))
        print("scans", name, sorted({(node["Node Type"], str(node.get("Relation Name"))) for node in nodes}))
    measured: dict[str, list[float]] = {}
    for name, sql in statements.items():
        durations = list(first[name])  # the first call counts against the bound as every later one does
        for _ in range(CALLS):
            with writer.transaction(force_rollback=True):
                started = time.perf_counter()
                writer.execute(sql, asked).fetchall()
                durations.append(time.perf_counter() - started)
        measured[name] = durations
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
