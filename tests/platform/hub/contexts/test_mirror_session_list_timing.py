"""E-87 (ADR-2032 S9b, ADR-1191): the read of a repository's open pull requests from the hub's mirror
(`agent_hub.ghmirror.sessionlist`) answers every single call within the maximum in the hub's process, and every database
statement of it stays within the maximum, on a real PostgreSQL.

Measured as `test_mirror_session_read_timing` does, on a repository with more open and ended pull requests than any core
repository has, each open one with comments. A module of its own: its seeding is heavy. Marked `timing`: it runs
only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
from typing import Any

import pytest

from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_mirror_session_list import Listing, scene
from tests.platform.hub.quiet import quiet

__all__ = ["core_org", "fresh_budget", "ops", "scene"]  # the fixtures of the modules they come from
CALLS, WARM = 40, 5
"""Of each question."""
OPEN, ENDED, COMMENTS = 1_000, 20_000, 20
"""1,000 open pull requests with 20 comments each and 20,000 ended ones, at the reader and in the mirror."""
TABLES = ("gh_pull", "gh_comment", "core_pull", "github_delivery_raw")
VOLUME = f"""
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), r.org_id, r.id, 1000 + n, repeat('t', 250), 'someone', false,
  CASE WHEN n <= {OPEN} THEN 'open' ELSE 'merged' END, CASE WHEN mod(n, 2) = 0 THEN 'develop' ELSE 'main' END,
  'other-' || n, lpad(to_hex(n), 40, '0'), now() - make_interval(mins => n), now(), 'waiting', true, false, false,
  now(), 'read' FROM hub.core_repo r, generate_series(1, {OPEN + ENDED}) n;
INSERT INTO hub.gh_pull (id, repository_id, number, state, merged, draft, author_id, author_login, head_ref, head_sha,
  head_repository_id, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches, text_seq,
  text_digest, fact_digest, seq, as_of, written_at, source, owner)
SELECT 1000000 + c.number, g.repository_id, c.number, CASE WHEN c.state = 'open' THEN 'open' ELSE 'closed' END,
  c.state <> 'open', false, 1, 'someone', c.head, c.head_sha, g.repository_id, c.base, g.base_sha, '{{}}', '{{}}',
  c.created_at, false, '{{}}', g.text_seq, g.text_digest, g.fact_digest, g.seq, c.updated_at, now(), 'delivery', g.owner
  FROM hub.core_pull c, hub.gh_pull g WHERE c.number > 1000 AND g.number = 12;
INSERT INTO hub.gh_comment SELECT (jsonb_populate_record(x, jsonb_build_object('id', 1000000 + n * 100 + k,
  'number', 1000 + n))).* FROM hub.gh_comment x, generate_series(1, {OPEN}) n, generate_series(1, {COMMENTS}) k
  WHERE x.id = 901
"""


@pytest.mark.timing
def test_the_read_of_the_open_pull_requests_and_each_statement_stay_below_the_maximum(
    scene: Listing,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    scene.deliver(scene.comment(901))
    for statement in VOLUME.split(";"):
        scene.write(statement)
    quiet(migrated_db, *(f"hub.{table}" for table in TABLES))
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(scene.ops.hub.app.middleware_stack)
    monkeypatch.setattr(scene.ops.hub.app, "middleware_stack", timer)
    late: list[tuple[dict[str, Any], float]] = []
    for change in ({}, {"per_page": 100}, {"per_page": 100, "page": 10, "direction": "asc"}, {"base": "main"}):
        for index in range(WARM + CALLS):
            if index == WARM:
                gc.collect()
                del timer.seen[:]
            answer = scene.read(**change)
            assert answer["kept"] is True, answer
            assert len(answer["pulls"]) == change.get("per_page", 30)
        print(change, "ms max/p99/median", [round(value, 1) for value in figures(timer.seen)])
        late += [(change, value) for value in timer.seen if value >= BOUND_SECONDS]
    statements = [item for item in figures_now.snapshot().statements if "github-mirror" in item.owner]
    for item in sorted(statements, key=lambda found: -found.largest)[:6]:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert late == []
    assert [(item.shape.text[:80], item.largest) for item in statements if item.largest >= BOUND_SECONDS] == []
