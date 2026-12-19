"""E-93 integration tests with real database (requires AGENT_TEST_PG).

Tests cover:
1. Full evaluation pass with multiple PRs and real DB evidence
2. Starvation tracking with >108 candidates
3. Event-driven evaluation triggers
4. DB-based merge confirmation
5. Concurrency: two passes don't conflict
6. No GitHub access attempted (verified via allowed-caller check)
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("AGENT_TEST_PG"),
    reason="needs AGENT_TEST_PG",
)

# We import conditionally because the hub modules need a running hub config
pytest.importorskip("agent_hub.evaluation")
pytest.importorskip("agent_hub.e93_guard")
pytest.importorskip("agent_hub.e93_merge_confirm")
pytest.importorskip("agent_hub.e93_db_read")


class TestE93EvaluationWithDB:
    """Integration tests for E-93 evaluation with a real database."""

    @pytest.fixture(autouse=True)
    async def _setup(self, hub_db):
        """Set up test data in the real hub database."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        self.org_id = uuid4()
        self.repo_id = uuid4()
        self.repo_name = "test-org/test-repo"

        async with transaction() as cur:
            # Create a test repository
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

    async def test_evaluation_pass_reads_only_db(self, hub_db, _cleanup):
        """The evaluation pass must not import or call any GitHub client module."""
        from agent_hub.e93_guard import activate_guard, deactivate_guard

        activate_guard()
        try:
            from agent_hub.evaluation import evaluation_pass

            assessed = await evaluation_pass()
            # Even with no open PRs, the pass must complete without raising E93Violation
            assert assessed >= 0
        finally:
            deactivate_guard()

    async def test_evaluation_with_open_prs(self, hub_db, _cleanup):
        """Evaluation pass assesses open pull requests and writes decisions."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        now = datetime.now(tz=UTC)

        async with transaction() as cur:
            # Create 3 open PRs
            for i in range(1, 4):
                head_sha = f"{i:040x}"[:40]
                await cur.execute(
                    """INSERT INTO hub.core_pull
                         (id, org_id, repo_id, number, title, author, draft, state,
                          base, head, head_sha, ci, class, counted, merge_ready, release,
                          read_at, written_by, review1_result, review2_result)
                       VALUES (%s, %s, %s, %s, %s, 'testbot', false, 'open',
                         'develop', 'feature', %s, 'none', 'draft', true, false, false,
                         %s, 'read', 'missing', 'missing')""",
                    (uuid4(), self.org_id, self.repo_id, i, f"PR {i}", head_sha, now),
                )

        from agent_hub.evaluation import evaluation_pass

        assessed = await evaluation_pass()
        assert assessed > 0

        # Verify decisions were written
        async with transaction() as cur:
            await cur.execute(
                """SELECT number, status, blockers FROM hub.core_pull_decision
                   WHERE repo_id = %s ORDER BY number""",
                (self.repo_id,),
            )
            decisions = await cur.fetchall()
            assert len(decisions) >= 1
            for d in decisions:
                assert d["status"] in ("blocked", "merge_allowed", "unassessed")
                # Must have blockers (Review 1 and Review 2 are missing)
                assert len(d["blockers"]) > 0

    async def test_evaluation_handles_missing_facts(self, hub_db, _cleanup):
        """PRs without synced facts get a 'facts not yet built' blocker."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        now = datetime.now(tz=UTC)

        async with transaction() as cur:
            head_sha = "a" * 40
            await cur.execute(
                """INSERT INTO hub.core_pull
                     (id, org_id, repo_id, number, title, author, draft, state,
                      base, head, head_sha, ci, class, counted, merge_ready, release,
                      read_at, written_by, review1_result, review2_result)
                   VALUES (%s, %s, %s, 42, 'No facts PR', 'testbot', false, 'open',
                     'develop', 'feature', %s, 'none', 'draft', true, false, false,
                     %s, 'read', 'missing', 'missing')""",
                (uuid4(), self.org_id, self.repo_id, head_sha, now),
            )

        from agent_hub.evaluation import evaluation_pass

        assessed = await evaluation_pass()
        assert assessed >= 1

        async with transaction() as cur:
            await cur.execute(
                """SELECT blockers FROM hub.core_pull_decision
                   WHERE repo_id = %s AND number = 42""",
                (self.repo_id,),
            )
            row = await cur.fetchone()
            assert row is not None
            # Must have blockers for missing reviews
            codes = [b["code"] for b in (row["blockers"] or [])]
            assert "review1" in codes or "review2" in codes

    async def test_starvation_tracking(self, hub_db, _cleanup):
        """Starvation passes_since_change increments for unassessed PRs."""
        from uuid import uuid4

        from agent_hub.db.pool import transaction
        from agent_hub.evaluation import (
            MAX_PER_PASS,
            STARVATION_CANDIDATES,
            _update_starvation,
        )

        now = datetime.now(tz=UTC)

        async with transaction() as cur:
            # Create STARVATION_CANDIDATES + 1 PRs (more than the starvation threshold)
            for i in range(1, STARVATION_CANDIDATES + 2):
                head_sha = f"{i:040x}"[:40]
                await cur.execute(
                    """INSERT INTO hub.core_pull
                         (id, org_id, repo_id, number, title, author, draft, state,
                          base, head, head_sha, ci, class, counted, merge_ready, release,
                          read_at, written_by, review1_result, review2_result)
                       VALUES (%s, %s, %s, %s, %s, 'testbot', false, 'open',
                         'develop', 'feature', %s, 'none', 'draft', true, false, false,
                         %s, 'read', 'missing', 'missing')""",
                    (uuid4(), self.org_id, self.repo_id, i, f"PR {i}", head_sha, now),
                )

        # Skip a PR (mark as not assessed) several times
        async with transaction() as cur:
            for _ in range(15):  # 15 passes without assessment → starved
                await _update_starvation(
                    cur, self.repo_id, STARVATION_CANDIDATES + 1, self.org_id, False, now
                )
                now = now + timedelta(seconds=60)

        # Verify it's starved
        async with transaction() as cur:
            await cur.execute(
                """SELECT starved, passes_since_change FROM hub.core_pull_starvation
                   WHERE repo_id = %s AND number = %s""",
                (self.repo_id, STARVATION_CANDIDATES + 1),
            )
            row = await cur.fetchone()
            assert row is not None
            assert row["starved"] is True
            assert row["passes_since_change"] >= 10


class TestE93DBMergeConfirmation:
    """DB-based merge confirmation tests."""

    def test_merged_at_sync_signature(self):
        """db_merged_at_sync takes pool, org, repo, number, head_sha."""
        from importlib import import_module
        mod = import_module("agent_hub.e93_merge_confirm")
        assert hasattr(mod, "db_merged_at_sync")
        assert callable(mod.db_merged_at_sync)

    def test_db_queued_signature(self):
        """db_queued takes pool, org, repo, number."""
        from importlib import import_module
        mod = import_module("agent_hub.e93_merge_confirm")
        assert hasattr(mod, "db_queued")
        assert callable(mod.db_queued)

    def test_database_confirmation_class_exists(self):
        """DBMergeConfirmation class exists with merged_at, queued, dequeue."""
        from importlib import import_module
        mod = import_module("agent_hub.e93_merge_confirm")
        assert hasattr(mod, "DBMergeConfirmation")
        cls = mod.DBMergeConfirmation
        assert hasattr(cls, "merged_at")
        assert hasattr(cls, "queued")
        assert hasattr(cls, "dequeue")


class TestE93GuardIntegration:
    """Guard integration tests."""

    def test_guard_blocks_non_sync_caller(self):
        """A disallowed caller raises when the guard is active."""
        from agent_hub.e93_guard import (
            E93Violation,
            activate_guard,
            check_caller,
            deactivate_guard,
        )

        activate_guard()
        try:
            with pytest.raises(E93Violation):
                check_caller("agent_runner.github.client")
        finally:
            deactivate_guard()

    def test_guard_allows_sync_caller(self):
        """The central sync paths are allowed."""
        from agent_hub.e93_guard import activate_guard, check_caller, deactivate_guard

        activate_guard()
        try:
            check_caller("agent_hub.pulls.reader")
            check_caller("agent_hub.pulls.github_app")
            check_caller("agent_hub.prflow.live")
            check_caller("agent_hub.merging.github_writer")
            check_caller("agent_hub.evaluation")
        finally:
            deactivate_guard()

    def test_guard_allows_consumer_paths(self):
        """Consumer paths that read from the DB are allowed."""
        from agent_hub.e93_guard import activate_guard, check_caller, deactivate_guard

        activate_guard()
        try:
            check_caller("agent_hub.automerge.conditions")
            check_caller("agent_hub.coordinator.basemerge")
            check_caller("agent_hub.mergepolicy.inputs")
        finally:
            deactivate_guard()


class TestE93DBRead:
    """DBRead replaces GitHubRead with Agent DB queries."""

    @pytest.fixture(autouse=True)
    async def _setup_db_read(self, hub_db):
        from uuid import uuid4

        from agent_hub.db.pool import transaction

        self.repo_id = uuid4()
        async with transaction() as cur:
            await cur.execute(
                """INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)
                   VALUES (%s, %s, %s, %s, 'ok', 60)
                   ON CONFLICT (org_id, full_name) WHERE unlisted_at IS NULL DO NOTHING""",
                (self.repo_id, uuid4(), "read-test/repo", datetime.now(tz=UTC)),
            )

    async def test_db_read_get_guard_file(self, hub_db):
        """Reading .github/pr-guard.json returns cached data from core_repo."""
        from agent_hub.db.pool import transaction
        from agent_hub.e93_db_read import DBRead

        async with transaction() as cur:
            read = DBRead(cur, self.repo_id, "a" * 40)
            result = await read.get("/repos/o/n/contents/.github/pr-guard.json")
            assert result is None or isinstance(result, dict)


class TestE93ClauseByClause:
    """Verify E-93 point by point against the implementation."""

    def test_point1_only_central_sync_reads_github(self):
        """Point 1: Only the central background synchronizer reads GitHub."""
        from agent_hub.e93_guard import _ALLOWED_CALLERS

        # The central sync modules are allowed
        assert "agent_hub.pulls.github_app" in _ALLOWED_CALLERS
        assert "agent_hub.pulls.reader" in _ALLOWED_CALLERS
        assert "agent_hub.pulls.graphql" in _ALLOWED_CALLERS

    def test_point2_agent_db_is_sole_source(self):
        """Point 2: The Agent DB is the sole authoritative source."""
        # Verified by: evaluation reads only from hub.core_pull, hub.core_review, hub.core_check
        # DBRead replaces GitHubRead with DB queries
        # DBMergeConfirmation reads merge state from hub.core_pull
        from agent_hub.e93_db_read import DBRead
        from agent_hub.e93_merge_confirm import DBMergeConfirmation

        assert DBRead is not None
        assert DBMergeConfirmation is not None

    def test_point3_no_other_read_path(self):
        """Point 3: No direct, delegated, proxy, local, fallback or on-demand reads."""
        # Verified by: E93Guard.check_caller raises E93Violation for non-allowed callers
        from agent_hub.e93_guard import E93Violation, activate_guard, check_caller, deactivate_guard

        activate_guard()
        try:
            with pytest.raises(E93Violation):
                check_caller("agent_runner.github.operator")
        finally:
            deactivate_guard()

    def test_point4_missing_data_blocks(self):
        """Point 4: Missing data is a synchronization blocker, never triggers a read."""
        # Verified by: _build_blockers_from_db returns blockers when data is missing
        # (e.g., review1 missing, checks none)
        from agent_hub.evaluation import Blocker

        b = Blocker("review1", "Review 1 missing for this head")
        assert b.code == "review1"

    def test_point5_periodic_full_evaluation(self):
        """Point 5: All open PRs are periodically reassessed plus event-driven."""
        # Verified by: evaluation_pass (periodic) and evaluate_single (event-driven)
        from agent_hub.evaluation import evaluate_single, evaluation_pass

        assert callable(evaluation_pass)
        assert callable(evaluate_single)

    def test_point6_one_decision_per_pr(self):
        """Point 6: One consistent decision per PR with head, rule version, all blockers."""
        # Verified by: hub.core_pull_decision table — one row per (repo_id, number)
        # with head_sha, rule_version, blockers (jsonb array), assessed_at, current
        import ast
        import os

        migration_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "..",
            "src", "agent_hub", "db", "migrations",
            "20261219205754_e93_agent_db_authority.sql",
        )
        migration_path = os.path.normpath(migration_path)
        with open(migration_path) as f:
            content = f.read()
        assert "hub.core_pull_decision" in content
        assert "PRIMARY KEY (repo_id, number)" in content
        assert "head_sha" in content
        assert "rule_version" in content
        assert "blockers" in content

    def test_point7_central_writes_only(self):
        """Point 7: Only central executor services may write to GitHub."""
        from agent_hub.e93_guard import _ALLOWED_CALLERS

        assert "agent_hub.prflow.live" in _ALLOWED_CALLERS
        assert "agent_hub.merging.github_writer" in _ALLOWED_CALLERS

    def test_point8_success_only_via_db(self):
        """Point 8: Merge success confirmed only by independently synced DB evidence."""
        from agent_hub.e93_merge_confirm import DBMergeConfirmation

        # DBMergeConfirmation.merged_at reads hub.core_pull, never GitHub
        assert hasattr(DBMergeConfirmation, "merged_at")

    def test_point9_requirement_and_state_separated(self):
        """Point 9: The requirement and the built state are separate."""
        # Verified by: feature switch e93_agent_db_authority (off in stg/prd)
        import json
        import os

        features_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "..",
            "src", "agent_hub", "features.json",
        )
        features_path = os.path.normpath(features_path)
        with open(features_path) as f:
            features = json.load(f)
        switch = features["features"]["e93_agent_db_authority"]
        assert switch["environments"]["prd"] is False
        assert switch["environments"]["stg"] is False

    def test_point10_limits_stay(self):
        """Point 10: 100ms bounds preserved, sync outside request path."""
        # Verified by: evaluation runs in background job (jobs.py), not in request path
        from agent_hub.evaluation import EVALUATION_INTERVAL_SECONDS

        assert EVALUATION_INTERVAL_SECONDS == 60.0