"""E-87 (ADR-2032 S9d and S9e, ADR-1191): the two reads of a commit's checks from the hub's mirror
(`agent_hub.ghmirror.sessionchecks`) answer every single call within the maximum in the hub's process, named by a
number, a SHA and a branch, or one without any check, and every database statement of them stays within the maximum, on
a real PostgreSQL.

Measured as `test_mirror_session_read_timing` does. The commit read has as many check runs and statuses as a read
answers at all (`ci.MAX_ROWS`) and more workflow runs than one answer names, each delivery as large as GitHub's; the
tables hold the checks of a large organization's other commits. A module of its own: its seeding is heavy. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
from typing import Any

import pytest

from agent_hub.ghmirror import ci, sessionchecks
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_mirror_session_checks import KINDS, Checks, flow, job, scene
from tests.platform.hub.ghmirror.support import HEAD, NEXT_HEAD
from tests.platform.hub.ghmirror.test_checks import status
from tests.platform.hub.quiet import quiet

__all__ = ["core_org", "fresh_budget", "ops", "scene"]  # the fixtures of the modules they come from
CALLS, WARM = 40, 5
"""Of each read by each way to name the commit."""
HEADS, PER_HEAD, PULLS = 5_000, 40, 5_000
"""5,000 other commits with 40 check runs, 40 statuses and a workflow run each; 5,000 open pull requests at the
reader."""
FLOWS = 25
FILL = "x" * 30_000
"""What makes a workflow run's delivery as large as GitHub's, which carries both repositories and the commit."""
TABLES = (
    "gh_delivery_gap",
    "gh_check_run",
    "gh_status",
    "gh_workflow_run",
    "github_delivery_raw",
    "gh_pull",
    "core_pull",
    "core_branch",
)
GAPS = 100_000
"""Deliveries the hub never stored, of the events the reads ask for, all older than the pull request: a
third each of the repository, of another one and of none GitHub's list named."""
VOLUME = f"""
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, closed_at,
  closed_by, repository_id)
SELECT 'app:1', 'gap-' || n,
  (ARRAY['pull_request', 'issue_comment', 'pull_request_review', 'workflow_run',
    'check_run', 'status'])[mod(n, 6) + 1],
  0, 'failed', '1960-01-01'::timestamptz + n * interval '1 second', now(), now(), 'expired',
  CASE mod(n / 6, 3) WHEN 0 THEN 7 WHEN 1 THEN 8 END
  FROM generate_series(1, {GAPS}) n;
INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,
  fact_digest, seq, as_of, written_at, source, owner)
SELECT 1000000 + h * 100 + k, 7, lpad(to_hex(h), 40, '0'), 'check-' || k, 1000000 + h, 15368, 'github-actions',
  'completed', 'success', sha256('f'), 1, now(), now(), 'delivery', 'invented-org'
  FROM generate_series(1, {HEADS}) h, generate_series(1, {PER_HEAD}) k;
INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of, written_at, source, owner)
SELECT 1000000 + h * 100 + k, 7, lpad(to_hex(h), 40, '0'), 'context-' || k, 'success', 'hub[bot]', 1, now(), now(),
  'delivery', 'invented-org' FROM generate_series(1, {HEADS}) h, generate_series(1, {PER_HEAD}) k;
INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,
  conclusion, linked_numbers, fact_digest, seq, as_of, written_at, source, owner)
SELECT 1000000 + h, 7, lpad(to_hex(h), 40, '0'), 1, '.github/workflows/ci.yml', 1000000 + h, 'completed', 'success',
  '{{}}', sha256('f'), 1, now(), now(), 'delivery', 'invented-org' FROM generate_series(1, {HEADS}) h;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), r.org_id, r.id, 1000 + n, 'A pull request', 'someone', false, 'open', 'develop',
  'other-' || n, lpad(to_hex(n), 40, '0'), now(), now(), 'waiting', true, false, false, now(), 'read'
  FROM hub.core_repo r, generate_series(1, {PULLS}) n
"""


@pytest.mark.timing
def test_the_reads_of_a_commit_and_each_statement_stay_below_the_maximum(
    scene: Checks,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    for statement in VOLUME.split(";"):
        scene.write(statement)
    flows = [flow(900 + n, 500 + n) for n in range(FLOWS)]
    for _event, payload in flows:
        payload["workflow_run"]["head_commit"] = {"message": FILL}
    jobs = [job(n + 1, 500 + n % FLOWS, "success", name=f"job-{n}") for n in range(ci.MAX_ROWS)]
    statuses = [("status", status(n + 1, "success", 1, context=f"context-{n}")) for n in range(ci.MAX_ROWS)]
    scene.send(*flows, *jobs, *statuses)
    scene.write("UPDATE hub.core_pull SET ci = 'success' WHERE number > 1000")
    counts = f'{{"success": {2 * ci.MAX_ROWS}}}'
    scene.write("UPDATE hub.core_pull SET ci = 'success', ci_counts = %s WHERE number = 12", counts)
    quiet(migrated_db, *(f"hub.{table}" for table in TABLES))
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(scene.ops.hub.app.middleware_stack)
    monkeypatch.setattr(scene.ops.hub.app, "middleware_stack", timer)
    late: list[tuple[str, dict[str, Any], float]] = []
    for kind in KINDS:
        for change in ({"number": 12}, {"ref": HEAD}, {"ref": "feature"}):
            for index in range(WARM + CALLS):
                if index == WARM:
                    gc.collect()
                    del timer.seen[:]
                answer = scene.read(kind, **change)
                assert answer["kept"] is True, answer
                assert len(answer["check_runs" if kind == "checks" else "runs"]) in (
                    ci.MAX_ROWS,
                    sessionchecks.RUNS_SHOWN,
                )
            print(kind, change, "ms max/p99/median", [round(value, 1) for value in figures(timer.seen)])
            late += [(kind, change, value) for value in timer.seen if value >= BOUND_SECONDS]
    # a commit without any check at the head of the pull request: what `OPENED` reads
    for table in ("gh_pull", "core_pull"):
        scene.write(f"UPDATE hub.{table} SET head_sha = %s WHERE number = 12", NEXT_HEAD)
    scene.write("UPDATE hub.core_pull SET ci = 'none', ci_counts = '{}' WHERE number = 12")
    del timer.seen[:]
    for _ in range(CALLS):
        assert scene.read(number=12)["check_runs"] == []
    late += [("none", {"number": 12}, value) for value in timer.seen if value >= BOUND_SECONDS]
    statements = [item for item in figures_now.snapshot().statements if "github-mirror" in item.owner]
    for item in sorted(statements, key=lambda found: -found.largest)[:12]:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    # the kept text of a statement is cut, its beginning is this one's alone
    opened = [round(item.largest * 1000, 1) for item in statements if "SELECT g.created_at" in item.shape.text]
    print("without any check", opened)
    assert opened != []
    assert late == []
    assert [(item.shape.text[:80], item.largest) for item in statements if item.largest >= BOUND_SECONDS] == []
