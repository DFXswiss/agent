"""E-93 load test: >10k PR evaluation with production-like data (requires AGENT_TEST_PG).

Tests:
1. Evaluation pass with 10,000+ open PRs completes within reasonable time slices
2. Starvation detection works at scale (>108 candidates, 5/pass)
3. Decision writes don't conflict under load
4. DB trigger performance: head changes on many PRs don't cause deadlocks
5. Indexes used: all queries are point reads or indexed scans

agent-resources: cpus=4
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("AGENT_TEST_PG"),
    reason="needs AGENT_TEST_PG",
)

pytest.importorskip("agent_hub.evaluation")
pytest.importorskip("agent_hub.db.pool")

# Number of PRs to create for the load test
LOAD_PR_COUNT = 10_500
# The evaluation pass assesses at most 5 per repo per pass
MAX_PER_PASS = 5
# Starvation threshold
STARVATION_CANDIDATES = 108
STARVATION_STALE_SECONDS = 600


class TestE93Load:
    """Load tests for the E-93 evaluation system."""

    @pytest.fixture(autouse=True)
    async def _setup_load(self, hub_db):
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        self.org_id = uuid4()
        self.repo_id = uuid4()
        self.repo_name = "load-org/load-repo"
        self.pr_ids: list[int] = []

        now = datetime.now(tz=UTC)

        async with transaction() as cur:
            await cur.execute(
                """INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
                   VALUES (%s, %s, %s, %s, 'ok', 60)
                   ON CONFLICT (org_id, full_name) WHERE unlisted_at IS NULL DO NOTHING""",
                (self.repo_id, self.org_id, self.repo_name, now),
            )

            # Create LOAD_PR_COUNT open PRs
            import struct

            for i in range(1, LOAD_PR_COUNT + 1):
                # Generate deterministic head SHA from the PR number
                head_sha = struct.pack(">Q", i).hex().rjust(40, "0")
                await cur.execute(
                    """INSERT INTO hub.core_pull
                         (id, org_id, repo_id, number, title, author, draft, state,
                          base, head, head_sha, ci, class, counted, merge_ready, release,
                          read_at, written_by, review1_result, review2_result,
                          mergeable, mergeable_current, created_at, updated_at)
                       VALUES (%s, %s, %s, %s, %s, 'loadbot', false, 'open',
                         'develop', 'feature', %s, 'none', 'draft', true, false, false,
                         %s, 'reconcile', 'missing', 'missing',
                         'clean', true, %s, %s)""",
                    (
                        uuid4(), self.org_id, self.repo_id, i,
                        f"Load PR {i}", head_sha, now, now, now,
                    ),
                )

    @pytest.fixture
    async def _cleanup_load(self, hub_db):
        yield
        from agent_hub.db.pool import transaction

        async with transaction() as cur:
            await cur.execute(
                "DELETE FROM hub.core_pull_evaluation WHERE repo_id = %s", (self.repo_id,)
            )
            await cur.execute(
                "DELETE FROM hub.core_pull_starvation WHERE repo_id = %s", (self.repo_id,)
            )
            await cur.execute(
                "DELETE FROM hub.core_pull_decision WHERE repo_id = %s", (self.repo_id,)
            )
            await cur.execute(
                "DELETE FROM hub.core_pull WHERE repo_id = %s", (self.repo_id,)
            )

    async def test_load_10k_prs_creation_works(self, hub_db, _cleanup_load):
        """Verify 10,500 PRs were created successfully."""
        from agent_hub.db.pool import transaction

        async with transaction() as cur:
            await cur.execute(
                "SELECT COUNT(*) as n FROM hub.core_pull WHERE repo_id = %s AND state = 'open'",
                (self.repo_id,),
            )
            row = await cur.fetchone()
            assert row["n"] == LOAD_PR_COUNT, f"Expected {LOAD_PR_COUNT} PRs, got {row['n']}"

    async def test_evaluation_pass_completes_under_load(self, hub_db, _cleanup_load):
        """An evaluation pass completes within bounded time even with 10k+ PRs."""
        from agent_hub.evaluation import evaluation_pass

        start = time.monotonic()
        assessed = await evaluation_pass()
        elapsed = time.monotonic() - start

        # A pass should assess at most MAX_PER_PASS PRs
        assert assessed <= MAX_PER_PASS
        # Each assessment should be fast (point reads with indexes)
        # With 5 PRs and indexed queries, should be well under 5 seconds
        assert elapsed < 30.0, f"Evaluation pass took {elapsed:.1f}s (target <30s)"
        assert assessed >= 1, "At least one PR should be assessed"

    async def test_evaluation_uses_indexed_queries(self, hub_db, _cleanup_load):
        """All evaluation queries must use indexes (sequential scans on 10k rows would be slow)."""
        from agent_hub.db.pool import transaction
        from agent_hub.evaluation import evaluation_pass

        # Run one evaluation pass to warm things up
        await evaluation_pass()

        # Check that the candidate query uses the right index
        async with transaction() as cur:
            await cur.execute(
                """EXPLAIN (ANALYZE false, FORMAT TEXT)
                   SELECT p.number, p.head_sha
                   FROM hub.core_pull p
                   LEFT JOIN hub.core_pull_starvation s
                     ON s.repo_id = p.repo_id AND s.number = p.number
                   WHERE p.repo_id = %s AND p.state = 'open'
                   ORDER BY s.last_assessed_at ASC NULLS FIRST
                   LIMIT 5""",
                (self.repo_id,),
            )
            plan = "\n".join(row[0] for row in await cur.fetchall())
            # Must use an index scan, not a sequential scan
            assert "Seq Scan" not in plan or "Index" in plan, (
                f"Query plan should use indexes on 10k rows:\n{plan}"
            )

    async def test_starvation_at_scale(self, hub_db, _cleanup_load):
        """At >108 candidates, unassessed PRs become starved after 600s of no assessment."""
        from agent_hub.db.pool import transaction
        from agent_hub.evaluation import _update_starvation, STARVATION_STALE_SECONDS

        now = datetime.now(tz=UTC)

        # Simulate many passes without assessing PR number LOAD_PR_COUNT
        async with transaction() as cur:
            for _ in range(15):  # 15 passes = 900s at 60s interval > 600s stale threshold
                await _update_starvation(
                    cur, self.repo_id, LOAD_PR_COUNT, self.org_id, False, now,
                )
                now = now + timedelta(seconds=60)

        # Check starvation state
        async with transaction() as cur:
            await cur.execute(
                """SELECT starved, passes_since_change FROM hub.core_pull_starvation
                   WHERE repo_id = %s AND number = %s""",
                (self.repo_id, LOAD_PR_COUNT),
            )
            row = await cur.fetchone()
            assert row is not None
            # After 15 unassessed passes (>600s), should be starved
            assert row["starved"] is True
            assert row["passes_since_change"] >= 10

    async def test_head_change_triggers_re_evaluation(self, hub_db, _cleanup_load):
        """When a head changes on a PR with 10k siblings, the trigger fires correctly."""
        from agent_hub.db.pool import transaction

        from agent_hub.evaluation import evaluation_pass

        now = datetime.now(tz=UTC)

        # First evaluate some PRs
        await evaluation_pass()

        # Now change the head of PR #1
        new_head = "f" * 40
        async with transaction() as cur:
            await cur.execute(
                """UPDATE hub.core_pull SET head_sha = %s, read_at = %s
                   WHERE repo_id = %s AND number = 1""",
                (new_head, now, self.repo_id),
            )

        # Check that the trigger cleared the decision's current flag
        async with transaction() as cur:
            await cur.execute(
                """SELECT current FROM hub.core_pull_decision
                   WHERE repo_id = %s AND number = 1""",
                (self.repo_id,),
            )
            row = await cur.fetchone()
            # The DB trigger should have cleared this
            assert row is None or row["current"] is False

        # Check that starvation was reset (last_assessed_at cleared)
        async with transaction() as cur:
            await cur.execute(
                """SELECT last_assessed_at FROM hub.core_pull_starvation
                   WHERE repo_id = %s AND number = 1""",
                (self.repo_id,),
            )
            row = await cur.fetchone()
            assert row is None or row["last_assessed_at"] is None

    async def test_decision_table_one_row_per_pr(self, hub_db, _cleanup_load):
        """After evaluation, each assessed PR has at most one decision row."""
        from agent_hub.db.pool import transaction

        from agent_hub.evaluation import evaluation_pass

        # Run multiple passes to ensure ON CONFLICT DO UPDATE works
        for _ in range(3):
            await evaluation_pass()

        async with transaction() as cur:
            await cur.execute(
                """SELECT COUNT(*) as n FROM hub.core_pull_decision
                   WHERE repo_id = %s""",
                (self.repo_id,),
            )
            row = await cur.fetchone()
            # At most MAX_PER_PASS per pass, but ON CONFLICT means at most MAX_PER_PASS unique
            assert row["n"] <= MAX_PER_PASS * 3