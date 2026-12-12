"""The state of a milestone (ADR-1049 section 3): `agent_hub.milestones.state.evaluate` against the shared vectors
`contracts/vectors/milestones/state.json`, the reason list against its contract, and the order of the lists."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.milestones import state

REPO = Path(__file__).resolve().parents[4]
VECTORS: dict[str, Any] = json.loads((REPO / "contracts/vectors/milestones/state.json").read_text(encoding="utf-8"))
REASONS: dict[str, Any] = json.loads((REPO / "contracts/enums/milestone-reasons.json").read_text(encoding="utf-8"))


def _time(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text.replace("Z", "+00:00"))


def _at(text: str) -> datetime:
    found = _time(text)
    assert found is not None
    return found


def _prs(case: dict[str, Any]) -> list[state.Pr]:
    return [
        state.Pr(
            pr["id"],
            state.pr_state(exists=pr["exists"], outcome=pr["outcome"], watch=pr["watch"]),
            _at(pr["added_at"]),
        )
        for pr in case["prs"]
    ]


def _items(case: dict[str, Any]) -> list[state.Item]:
    return [state.Item(item["id"], item["position"], item["done"]) for item in case["items"]]


@pytest.mark.parametrize("case", VECTORS["cases"], ids=[case["name"] for case in VECTORS["cases"]])
def test_the_vectors(case: dict[str, Any]) -> None:
    milestone = state.Milestone(
        due_at=_at(case["due_at"]),
        reached_at=_time(case.get("reached_at")),
        cancelled_at=_time(case.get("cancelled_at")),
    )
    found = state.evaluate(milestone, _prs(case), _items(case), _at(case["now"]), tasks=case.get("tasks", 0))
    assert found.state == case["state"]
    assert list(found.reasons) == case["reasons"]
    if "figures" in case:
        assert found.figures == case["figures"]
    if "missing" in case:
        assert found.missing == case["missing"]


def test_the_vectors_reach_every_state_and_reason_and_both_sides_of_each_boundary() -> None:
    cases = VECTORS["cases"]
    assert {case["state"] for case in cases} == set(state.STATES)
    assert {reason for case in cases for reason in case["reasons"]} == set(state.REASONS)
    offsets = {
        _at(case["now"]) - _at(case["due_at"])
        for case in cases
        if not case.get("cancelled_at") and not case.get("reached_at")
    }
    one = timedelta(milliseconds=1)
    for boundary in (-state.RISK, timedelta(0)):
        assert boundary in offsets
        assert boundary - one in offsets
    assert VECTORS["risk_hours"] * 3600 == state.RISK.total_seconds()


def test_the_reasons_equal_their_contract() -> None:
    assert tuple(REASONS["reasons"]) == state.REASONS


@pytest.mark.parametrize(
    ("exists", "outcome", "watch", "expected"),
    [
        (False, "merged", "merged", "missing"),
        (True, "merged", None, "merged"),
        (True, None, "merged", "merged"),
        (True, "closed", "merged", "merged"),
        (True, "merged", "closed", "merged"),
        (True, "closed", None, "closed"),
        (True, None, "closed", "closed"),
        (True, None, "clean", "open"),
        (True, None, "conflict", "open"),
        (True, None, "checking", "open"),
        (True, None, None, "open"),
    ],
)
def test_the_state_of_a_pull_request(exists: bool, outcome: str | None, watch: str | None, expected: str) -> None:
    assert state.pr_state(exists=exists, outcome=outcome, watch=watch) == expected


def test_ordered_prs_puts_the_ones_not_merged_first_each_by_the_time_added() -> None:
    at = datetime(2026, 12, 1, tzinfo=UTC)
    prs = [
        state.Pr("merged-1", "merged", at),
        state.Pr("open-1", "open", at),
        state.Pr("missing-1", "missing", at + timedelta(hours=1)),
        state.Pr("closed-2", "closed", at + timedelta(hours=2)),
        state.Pr("closed-1", "closed", at + timedelta(hours=1)),
        state.Pr("merged-0", "merged", at - timedelta(hours=1)),
        state.Pr("open-b", "open", at),
    ]
    assert [pr.id for pr in state.ordered_prs(prs)] == [
        "closed-1",
        "closed-2",
        "missing-1",
        "open-1",
        "open-b",
        "merged-0",
        "merged-1",
    ]
