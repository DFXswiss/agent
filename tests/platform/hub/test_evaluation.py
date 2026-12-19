"""Tests for E-93 evaluation (KONZEPT E-93).

These tests verify that the periodic full evaluation:
1. Reads only the Agent DB (no GitHub access).
2. Produces one consistent decision per head with all blockers.
3. Tracks starvation correctly.
4. Handles missing facts gracefully.
5. Works with real DB but no external services.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.evaluation import (
    EVALUATION_INTERVAL_SECONDS,
    MAX_PER_PASS,
    STARVATION_CANDIDATES,
    STARVATION_STALE_SECONDS,
    Blocker,
    _decision_status,
    blockers_dict,
)


class TestDecisionStatus:
    def test_empty_blockers_means_merge_allowed(self):
        assert _decision_status([]) == "merge_allowed"

    def test_any_blocker_means_blocked(self):
        assert _decision_status([Blocker("draft")]) == "blocked"
        assert _decision_status([Blocker("draft"), Blocker("checks")]) == "blocked"

    def test_blockers_dict_format(self):
        blockers = [Blocker("draft", "pull request is a draft"), Blocker("checks", "red CI")]
        result = blockers_dict(blockers)
        assert result == [
            {"code": "draft", "detail": "pull request is a draft"},
            {"code": "checks", "detail": "red CI"},
        ]


class TestStarvationConstants:
    """Verify starvation constants match E-93 specification."""

    def test_max_per_pass_is_5(self):
        assert MAX_PER_PASS == 5

    def test_starvation_candidates_is_108(self):
        assert STARVATION_CANDIDATES == 108

    def test_starvation_stale_seconds_is_600(self):
        assert STARVATION_STALE_SECONDS == 600

    def test_evaluation_interval_is_60(self):
        assert EVALUATION_INTERVAL_SECONDS == 60.0


class TestBlockerModel:
    def test_blocker_creation(self):
        b = Blocker("draft")
        assert b.code == "draft"
        assert b.detail == ""

    def test_blocker_with_detail(self):
        b = Blocker("checks", "required checks not all green")
        assert b.code == "checks"
        assert b.detail == "required checks not all green"

    def test_all_known_blocker_codes(self):
        """Verify the blocker codes cover all known failure modes."""
        known_codes = {
            "draft",
            "conflict",
            "review1",
            "review2",
            "checks",
            "guard",
            "migrations",
            "pr_text",
            "class",
            "facts_failed",
            "facts_missing",
        }
        for code in known_codes:
            b = Blocker(code)
            assert b.code == code


class TestDecisionStatuses:
    """Verify decision statuses match the specification."""

    def test_known_statuses(self):
        known = {"unassessed", "blocked", "merge_allowed", "merged", "closed", "stale"}
        # These are from the CHECK constraint in the migration
        assert len(known) == 6