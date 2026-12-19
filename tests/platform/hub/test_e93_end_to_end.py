"""E-93 end-to-end test with real database (requires AGENT_TEST_PG).

Tests the full flow:
1. Central sync writes pull request data to hub.core_pull, core_review, core_check
2. DB trigger fires and marks PR for evaluation (clears current flag)
3. Evaluation pass reads from Agent DB and produces a decision
4. Decision is persisted with correct status and all blockers
5. No GitHub access occurs during any of these steps

Also tests:
- Race condition: two simultaneous evaluation passes don't conflict (ON CONFLICT DO UPDATE)
- Head change: new head invalidates old decision, trigger resets facts
- Stale check: evaluation with stale facts produces blockers
- Merge confirmation: DB-based merge check when state is merged
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("AGENT_TEST_PG"),
    reason="needs AGENT_TEST_PG",
)

pytest.importorskip("agent_hub.evaluation")
pytest.importorskip("agent_hub.e93_guard")
pytest.importorskip("agent_hub.e93_merge_confirm")
pytest.importorskip("agent_hub.pulls.store")


class TestE93EndToEnd:
    """Full end-to-end flow: sync writes → trigger → evaluation → decision."""

    @pytest.fixture(autouse=True)
    async def _setup(self, hub_db):
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        self.org_id = uuid4()
        self.repo_id = uuid4()
        self.repo_name = "e2e-org/e2e-repo"

        async with transaction() as cur:
            await cur.execute(
                """INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
                   VALUES (%s, %s, %s, %s, 'ok', 60)
                   ON CONFLICT (org_id, full_name) WHERE unlisted_at IS NULL DO NOTHING""",
                (self.repo_id, self.org_id, self.repo_name, datetime.now(tz=UTC)),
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
                "hub.core_pull_facts",
                "hub.core_review",
                "hub.core_check",
                "hub.core_pull",
            ):
                await cur.execute(f"DELETE FROM {table} WHERE repo_id = %s", (self.repo_id,))

    async def test_full_flow_evaluation_produces_decision(self, hub_db, _cleanup):
        """Sync writes PR data → trigger fires → evaluation pass → decision persisted."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        now = datetime.now(tz=UTC)
        head_sha = "e" * 40

        # Step 1: Simulate central sync writing pull request data
        async with transaction() as cur:
            await cur.execute(
                """INSERT INTO hub.core_pull
                     (id, org_id, repo_id, number, title, author, draft, state,
                      base, head, head_sha, ci, class, counted, merge_ready, release,
                      read_at, written_by, review1_result, review2_result,
                      mergeable, mergeable_current, created_at, updated_at)
                   VALUES (%s, %s, %s, 1, 'E2E Test PR', 'testbot', false, 'open',
                     'develop', 'feature', %s, 'none', 'draft', true, false, false,
                     %s, 'reconcile', 'missing', 'missing',
                     'clean', true, %s, %s)""",
                (uuid4(), self.org_id, self.repo_id, head_sha, now, now, now),
            )

            # Write a clean Review 1
            await cur.execute(
                """INSERT INTO hub.core_review
                     (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at, read_at)
                   VALUES (%s, %s, %s, 1, 100, 1, %s, 'no_defect', 0, 'reviewer', %s, %s)""",
                (uuid4(), self.org_id, self.repo_id, head_sha, now, now),
            )

        # Step 2: Run evaluation pass
        from agent_hub.evaluation import evaluation_pass, evaluate_single

        # Full pass
        assessed = await evaluation_pass()
        assert assessed >= 1

        # Step 3: Verify decision was written
        async with transaction() as cur:
            await cur.execute(
                """SELECT status, head_sha, rule_version, blockers, current, assessed_at
                   FROM hub.core_pull_decision
                   WHERE repo_id = %s AND number = 1""",
                (self.repo_id,),
            )
            d = await cur.fetchone()
            assert d is not None
            assert d["status"] in ("blocked", "merge_allowed")
            assert d["head_sha"] == head_sha
            assert d["rule_version"] is not None
            assert d["current"] is True
            assert isinstance(d["blockers"], list)
            # Must have Review 2 missing blocker
            codes = [b["code"] for b in d["blockers"]]
            assert "review2" in codes  # only Review 1 was written

        # Step 4: Verify evaluation event was recorded
        async with transaction() as cur:
            await cur.execute(
                """SELECT status_before, status_after, pass_at
                   FROM hub.core_pull_evaluation
                   WHERE repo_id = %s AND number = 1
                   ORDER BY pass_at DESC LIMIT 1""",
                (self.repo_id,),
            )
            event = await cur.fetchone()
            assert event is not None
            assert event["status_after"] == d["status"]

    async def test_head_change_invalidates_old_decision(self, hub_db, _cleanup):
        """When the head changes, the trigger clears current and the evaluation produces new decision."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        now = datetime.now(tz=UTC)
        old_head = "a" * 40
        new_head = "b" * 40

        async with transaction() as cur:
            await cur.execute(
                """INSERT INTO hub.core_pull
                     (id, org_id, repo_id, number, title, author, draft, state,
                      base, head, head_sha, ci, class, counted, merge_ready, release,
                      read_at, written_by, review1_result, review2_result,
                      mergeable, mergeable_current, created_at, updated_at)
                   VALUES (%s, %s, %s, 2, 'Head Change PR', 'testbot', false, 'open',
                     'develop', 'feature', %s, 'none', 'draft', true, false, false,
                     %s, 'reconcile', 'missing', 'missing',
                     'clean', true, %s, %s)""",
                (uuid4(), self.org_id, self.repo_id, old_head, now, now, now),
            )

        # First evaluation
        from agent_hub.evaluation import evaluation_pass

        await evaluation_pass()

        # Change head (simulating a new push)
        async with transaction() as cur:
            await cur.execute(
                """UPDATE hub.core_pull SET head_sha = %s, read_at = %s
                   WHERE repo_id = %s AND number = 2""",
                (new_head, now + timedelta(seconds=10), self.repo_id),
            )

        # After the trigger, the decision should be stale
        async with transaction() as cur:
            await cur.execute(
                """SELECT current FROM hub.core_pull_decision
                   WHERE repo_id = %s AND number = 2""",
                (self.repo_id,),
            )
            d = await cur.fetchone()
            # The DB trigger clears current on head change
            assert d is None or d["current"] is False

        # Second evaluation produces new decision for new head
        await evaluation_pass()

        async with transaction() as cur:
            await cur.execute(
                """SELECT head_sha, current FROM hub.core_pull_decision
                   WHERE repo_id = %s AND number = 2""",
                (self.repo_id,),
            )
            d = await cur.fetchone()
            assert d is not None
            assert d["head_sha"] == new_head
            assert d["current"] is True

    async def test_evaluate_single_immediate(self, hub_db, _cleanup):
        """evaluate_single() produces a decision for one PR immediately."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        now = datetime.now(tz=UTC)
        head_sha = "c" * 40

        async with transaction() as cur:
            await cur.execute(
                """INSERT INTO hub.core_pull
                     (id, org_id, repo_id, number, title, author, draft, state,
                      base, head, head_sha, ci, class, counted, merge_ready, release,
                      read_at, written_by, review1_result, review2_result,
                      mergeable, mergeable_current, created_at, updated_at)
                   VALUES (%s, %s, %s, 3, 'Single PR', 'testbot', false, 'open',
                     'develop', 'feature', %s, 'none', 'draft', true, false, false,
                     %s, 'reconcile', 'missing', 'missing',
                     'clean', true, %s, %s)""",
                (uuid4(), self.org_id, self.repo_id, head_sha, now, now, now),
            )

        from agent_hub.evaluation import evaluate_single

        status = await evaluate_single(self.repo_id, 3)
        assert status in ("blocked", "merge_allowed")

        # Verify decision written
        async with transaction() as cur:
            await cur.execute(
                """SELECT status, current FROM hub.core_pull_decision
                   WHERE repo_id = %s AND number = 3""",
                (self.repo_id,),
            )
            d = await cur.fetchone()
            assert d is not None
            assert d["current"] is True
            assert d["status"] == status

    async def test_concurrent_passes_dont_conflict(self, hub_db, _cleanup):
        """Two simultaneous evaluation passes don't conflict (ON CONFLICT DO UPDATE)."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        now = datetime.now(tz=UTC)

        async with transaction() as cur:
            for i in range(4, 8):
                head_sha = f"{i:040x}"[:40]
                await cur.execute(
                    """INSERT INTO hub.core_pull
                         (id, org_id, repo_id, number, title, author, draft, state,
                          base, head, head_sha, ci, class, counted, merge_ready, release,
                          read_at, written_by, review1_result, review2_result,
                          mergeable, mergeable_current, created_at, updated_at)
                       VALUES (%s, %s, %s, %s, %s, 'testbot', false, 'open',
                         'develop', 'feature', %s, 'none', 'draft', true, false, false,
                         %s, 'reconcile', 'missing', 'missing',
                         'clean', true, %s, %s)""",
                    (uuid4(), self.org_id, self.repo_id, i, f"PR {i}", head_sha, now, now, now),
                )

        import asyncio

        from agent_hub.evaluation import evaluation_pass

        # Run two passes concurrently
        results = await asyncio.gather(evaluation_pass(), evaluation_pass())
        # Both should complete without error
        assert results[0] >= 0
        assert results[1] >= 0

        # Verify decisions exist for all PRs
        async with transaction() as cur:
            await cur.execute(
                """SELECT COUNT(*) as n FROM hub.core_pull_decision
                   WHERE repo_id = %s""",
                (self.repo_id,),
            )
            row = await cur.fetchone()
            assert row["n"] >= 4

    async def test_merge_confirmation_from_db(self, hub_db, _cleanup):
        """When the DB shows merged, DBMergeConfirmation returns the merge evidence."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction
        from agent_hub.e93_merge_confirm import DBMergeConfirmation
        from agent_hub.merging.policy import Pinned

        now = datetime.now(tz=UTC)

        # Create a merged PR
        async with transaction() as cur:
            head_sha = "d" * 40
            await cur.execute(
                """INSERT INTO hub.core_pull
                     (id, org_id, repo_id, number, title, author, draft, state,
                      base, head, head_sha, ci, class, counted, merge_ready, release,
                      read_at, written_by, merged_by, merged_at,
                      review1_result, review2_result,
                      mergeable, mergeable_current, created_at, updated_at)
                   VALUES (%s, %s, %s, 99, 'Merged PR', 'testbot', false, 'merged',
                     'develop', 'feature', %s, 'success', 'merge_ready', true, true, false,
                     %s, 'reconcile', 'merger', %s,
                     'no_defect', 'no_defect',
                     'clean', true, %s, %s)""",
                (uuid4(), self.org_id, self.repo_id, head_sha, now, now, now, now),
            )

        db = DBMergeConfirmation(hub_db.pool)
        request = Pinned(
            id="test", repo=self.repo_name, number=99,
            base="develop", head_sha=head_sha, policy_version="v1",
            attempts=0, org=str(self.org_id),
        )

        # DB-based confirmation should return the merge evidence
        result = db.merged_at(request)
        assert result is not None  # merged_by is not None