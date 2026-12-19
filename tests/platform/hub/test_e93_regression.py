"""E-93 committed regression test: full sweep asserts COUNT(DISTINCT PR) decisions
matching exact current SHA for all PRs after a full pass.

This test exercises the actual production evaluation logic against a real database.
It verifies:
- Every open PR gets exactly one decision after evaluation_pass completes
- Every decision's head_sha matches the PR's current head_sha exactly
- No decision carries a stale head_sha
- Decisions are marked current=true for all assessed PRs
- The evaluation job function produces the expected number of decisions
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("AGENT_TEST_PG"),
    reason="needs AGENT_TEST_PG",
)

pytest.importorskip("agent_hub.evaluation")
pytest.importorskip("agent_hub.db.pool")


class TestE93RegressionFullSweep:
    """Regression: full evaluation produces correct decisions for all PRs."""

    @pytest.fixture(autouse=True)
    async def _setup(self, hub_db):
        from uuid import uuid4

        from agent_hub.db.pool import transaction
        from psycopg.types.json import Jsonb

        self.org_id = uuid4()
        self.repo_id = uuid4()
        self.repo_name = "regression/repo"
        self.pr_count = 108
        now = datetime.now(tz=UTC)

        async with transaction() as cur:
            await cur.execute(
                """INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
                   VALUES (%s, %s, %s, %s, 'ok', 60)
                   ON CONFLICT DO NOTHING""",
                (self.repo_id, self.org_id, self.repo_name, now),
            )
            for i in range(1, self.pr_count + 1):
                head = f"regr{i:06x}"[:40]
                await cur.execute(
                    """INSERT INTO hub.core_pull
                         (id, org_id, repo_id, number, title, author, draft, state,
                          base, head, head_sha, ci, class, counted, merge_ready, release,
                          read_at, written_by, review1_result, review2_result,
                          review1_on_head, review2_on_head, mergeable, mergeable_current,
                          created_at, updated_at)
                       VALUES (%s, %s, %s, %s, %s, 'regbot', false, 'open',
                         'develop', 'feat', %s, 'none', 'draft', true, false, false,
                         %s, 'reconcile', 'no_defect', 'no_defect',
                         true, true, 'clean', true,
                         %s, %s)""",
                    (uuid4(), self.org_id, self.repo_id, i, f"Regr PR {i}",
                     head, now, now, now),
                )
                # Add clean reviews and checks for each PR
                await cur.execute(
                    """INSERT INTO hub.core_review
                         (id, org_id, repo_id, number, comment_id, run, head_sha,
                          result, defects, author, at, read_at)
                       VALUES (%s, %s, %s, %s, %s, 1, %s, 'no_defect', 0, 'r1', %s, %s)""",
                    (uuid4(), self.org_id, self.repo_id, i, i * 10, head, now, now),
                )
                await cur.execute(
                    """INSERT INTO hub.core_review
                         (id, org_id, repo_id, number, comment_id, run, head_sha,
                          result, defects, author, at, read_at)
                       VALUES (%s, %s, %s, %s, %s, 2, %s, 'no_defect', 0, 'r2', %s, %s)""",
                    (uuid4(), self.org_id, self.repo_id, i, i * 10 + 1, head, now, now),
                )
                await cur.execute(
                    """INSERT INTO hub.core_check
                         (id, org_id, repo_id, head_sha, kind, workflow, name,
                          status, conclusion, github_id, read_at)
                       VALUES (%s, %s, %s, %s, 'check_run', 'ci.yml', 'lint',
                         'completed', 'success', %s, %s)""",
                    (uuid4(), self.org_id, self.repo_id, head, i * 10, now),
                )

    @pytest.fixture
    async def _cleanup(self, hub_db):
        yield
        from agent_hub.db.pool import transaction

        async with transaction() as cur:
            for table in (
                "hub.core_pull_evaluation",
                "hub.core_pull_starvation",
                "hub.core_pull_decision",
                "hub.core_repo_evaluation",
                "hub.core_check",
                "hub.core_review",
                "hub.core_pull",
            ):
                await cur.execute(f"DELETE FROM {table} WHERE repo_id = %s", (self.repo_id,))

    async def test_full_pass_produces_exact_sha_decisions(self, hub_db, _cleanup):
        """After a full evaluation pass, every PR has one decision with exact SHA."""
        from agent_hub.db.pool import transaction

        from agent_hub.evaluation import evaluation_pass

        assessed = await evaluation_pass()
        assert assessed > 0, "evaluation_pass assessed no PRs"

        async with transaction() as cur:
            # COUNT(DISTINCT number) = total PR count
            await cur.execute(
                "SELECT COUNT(DISTINCT number) FROM hub.core_pull_decision WHERE repo_id = %s",
                (self.repo_id,),
            )
            distinct = (await cur.fetchone())[0]
            assert distinct == self.pr_count, (
                f"COUNT(DISTINCT number)={distinct}, expected {self.pr_count}"
            )

            # All decisions are current
            await cur.execute(
                "SELECT COUNT(*) FROM hub.core_pull_decision WHERE repo_id = %s AND current = true",
                (self.repo_id,),
            )
            current_count = (await cur.fetchone())[0]
            assert current_count == self.pr_count, (
                f"current=true count={current_count}, expected {self.pr_count}"
            )

            # Every decision's head_sha matches the PR's current head_sha
            await cur.execute(
                """SELECT COUNT(*)
                   FROM hub.core_pull_decision d
                   JOIN hub.core_pull p ON p.repo_id = %s AND p.number = d.number
                     AND p.head_sha = d.head_sha""",
                (self.repo_id,),
            )
            sha_match = (await cur.fetchone())[0]
            assert sha_match == self.pr_count, (
                f"SHA match count={sha_match}, expected {self.pr_count}"
            )

            # Zero SHA mismatches
            await cur.execute(
                """SELECT COUNT(*)
                   FROM hub.core_pull_decision d
                   JOIN hub.core_pull p ON p.repo_id = %s AND p.number = d.number
                   WHERE d.repo_id = %s AND d.current = true AND d.head_sha != p.head_sha""",
                (self.repo_id, self.repo_id),
            )
            mismatches = (await cur.fetchone())[0]
            assert mismatches == 0, f"{mismatches} SHA mismatches"

    async def test_evaluation_job_produces_expected_statuses(self, hub_db, _cleanup):
        """The evaluation job produces merge_allowed for PRs with clean reviews/checks."""
        from agent_hub.db.pool import transaction

        from agent_hub.evaluation import evaluate_single, evaluation_pass

        await evaluation_pass()

        async with transaction() as cur:
            await cur.execute(
                "SELECT status, COUNT(*) FROM hub.core_pull_decision "
                "WHERE repo_id = %s GROUP BY status",
                (self.repo_id,),
            )
            statuses = {row[0]: row[1] for row in await cur.fetchall()}
            # All PRs have reviews + checks → should be merge_allowed
            assert statuses.get("merge_allowed", 0) == self.pr_count, (
                f"Expected {self.pr_count} merge_allowed, got {statuses}"
            )

    async def test_single_evaluate_produces_decision(self, hub_db, _cleanup):
        """evaluate_single() produces a decision for one PR."""
        from agent_hub.evaluation import evaluate_single

        status = await evaluate_single(self.repo_id, 1)
        assert status in ("blocked", "merge_allowed")

        from agent_hub.db.pool import transaction

        async with transaction() as cur:
            await cur.execute(
                "SELECT status, current, head_sha FROM hub.core_pull_decision "
                "WHERE repo_id = %s AND number = 1",
                (self.repo_id,),
            )
            d = await cur.fetchone()
            assert d is not None
            assert d["current"] is True
            assert d["status"] == status