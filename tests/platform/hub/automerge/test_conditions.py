"""U-HUB-automerge (ADR-695 sections 2-4 and 10 point 4): the conditions of auto-merge on the facts of one head, in
their order, failing closed (`agent_hub.automerge.conditions`).

Red on the old state: there was no decision of the hub - a person merged every pull request."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.automerge.conditions import (
    CHECKS,
    CLASS_REASONS,
    CLASSES,
    OUTCOMES,
    REASONS,
    UNCONFIRMED,
    Conditions,
    Facts,
    class_reason,
    classed,
    first_missing,
)

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
PASSING = Facts(
    head_key="H" * 42 + "A",
    facts_key="F" * 42 + "Q",
    open=True,
    draft=False,
    fork=False,
    draft_hold="none",
    base_listed=True,
    base_release=False,
    base_default=False,
    base_excluded=False,
    base_release_rule=False,
    guard="success",
    review2="clean",
    checks="success",
    migrations="success",
    mergeable=True,
    changes_requested=False,
    criteria=True,
    protected=False,
    approvals=0,
    named_checks="none",
    head_at=NOW - timedelta(hours=1),
    change_class="tests",
)
NONE = Conditions()


def missing(facts: Facts | None = PASSING, conditions: Conditions = NONE, **switch: bool) -> str | None:
    return first_missing(
        facts, conditions, NOW, enabled=switch.get("enabled", True), account=switch.get("account", True)
    )


def broken(**changes: Any) -> Facts:
    return replace(PASSING, **changes)


def test_every_condition_met_orders_the_merge() -> None:
    assert missing() is None
    # the passing values of each condition (ADR-695 section 3): an undeclared migration series, a listed default
    # branch such as develop, approvals beyond what the link asks; a waived second run is none (ADR-1153)
    assert missing(broken(review2="waived")) == "review2"
    assert missing(broken(migrations="undeclared")) is None
    assert missing(broken(base_default=True)) is None
    assert missing(broken(approvals=3), Conditions(github_approvals=2)) is None
    assert missing(broken(approvals=2), Conditions(github_approvals=2)) is None


def test_the_workgroup_and_the_merge_account_come_first() -> None:
    assert missing(enabled=False) == "workgroup_off"
    assert missing(None, enabled=False, account=False) == "workgroup_off"
    assert missing(account=False) == "no_merge_account"
    assert missing(None, account=False) == "no_merge_account"
    assert missing(None) == "unread"


CASES = [
    # ADR-1276: only a head in a class merges, whatever wants the link
    ("not_eligible", {"change_class": "none", "class_reason": "paths"}),
    ("not_eligible", {"change_class": None}),
    # the pull request is closed or merged meanwhile
    ("closed", {"open": False}),
    ("draft", {"draft": True}),
    # decision D3: never a pull request from a fork
    ("fork", {"fork": True}),
    # ADR-695 section 2: never into a release branch, whatever `auto_merge.bases` says
    ("release_base", {"base_release": True}),
    ("release_base", {"base_excluded": True}),
    ("release_base", {"base_release_rule": True}),
    ("release_base", {"base_default": True, "base_listed": False}),
    ("base_not_allowed", {"base_listed": False}),
    # a human draft hold, also one that could not be read or is still pending
    ("draft_hold", {"draft_hold": "held"}),
    ("draft_hold", {"draft_hold": "unavailable"}),
    ("draft_hold", {"draft_hold": "pending"}),
    ("guard", {"guard": "failure"}),
    ("guard", {"guard": "pending"}),
    ("guard", {"guard": "missing"}),
    # stricter than the guard: a second run with defects, or none at all
    ("review2", {"review2": "defects"}),
    ("review2", {"review2": "missing"}),
    # red, cancelled (failure as Ready reads it), running and absent checks
    ("checks", {"checks": "failure"}),
    ("checks", {"checks": "pending"}),
    ("checks", {"checks": "none"}),
    ("migrations", {"migrations": "failure"}),
    ("migrations", {"migrations": "pending"}),
    ("migrations", {"migrations": "missing"}),
    ("not_mergeable", {"mergeable": False}),
    ("changes_requested", {"changes_requested": True}),
    ("merge_criteria", {"criteria": False}),
    # ADR-695 section 4: the gate itself stays with a person
    ("protected_path", {"protected": True}),
]


@pytest.mark.parametrize(("reason", "changes"), CASES)
def test_each_condition_holds_the_merge(reason: str, changes: dict[str, Any]) -> None:
    assert missing(broken(**changes)) == reason


def test_the_extra_conditions_of_the_link() -> None:
    """Decision D1: approvals, named checks and a quiet time, each only when the link sets it."""
    assert missing(broken(approvals=0), Conditions(github_approvals=1)) == "approvals"
    assert missing(broken(approvals=1), Conditions(github_approvals=2)) == "approvals"
    # named checks only when the link names some; then only success passes
    for state in ("failure", "pending", "missing", "none"):
        assert missing(broken(named_checks=state)) is None
        assert missing(broken(named_checks=state), Conditions(checks=("e2e",))) == "named_checks"
    assert missing(broken(named_checks="success"), Conditions(checks=("e2e",))) is None
    # the quiet time after the head's commit, to the minute
    quiet = Conditions(quiet_minutes=30)
    assert missing(broken(head_at=NOW - timedelta(minutes=29, seconds=59)), quiet) == "quiet_time"
    assert missing(broken(head_at=NOW - timedelta(minutes=30)), quiet) is None
    # without a quiet time a head whose commit time lies ahead (a clock of the author) does not wait
    assert missing(broken(head_at=NOW + timedelta(hours=1))) is None
    assert missing(broken(head_at=NOW + timedelta(hours=1)), quiet) == "quiet_time"


def test_the_first_missing_condition_is_named_in_the_order_of_the_contract() -> None:
    """Every condition missing at once: removing them one by one names them in exactly the order of
    contracts/changes/ADR-695.md."""
    breaks: list[tuple[str, dict[str, Any]]] = [
        ("not_eligible", {"class_reason": "undeclared"}),
        ("closed", {"open": False}),
        ("draft", {"draft": True}),
        ("fork", {"fork": True}),
        ("release_base", {"base_release": True}),
        ("base_not_allowed", {"base_listed": False}),
        ("draft_hold", {"draft_hold": "held"}),
        ("guard", {"guard": "failure"}),
        ("review2", {"review2": "missing"}),
        # the same reason again: a class only the reviews have not confirmed yet waits after them
        ("not_eligible", {"change_class": "none", "class_reason": "unconfirmed"}),
        ("checks", {"checks": "pending"}),
        ("migrations", {"migrations": "failure"}),
        ("not_mergeable", {"mergeable": False}),
        ("changes_requested", {"changes_requested": True}),
        ("merge_criteria", {"criteria": False}),
        ("protected_path", {"protected": True}),
        ("approvals", {"approvals": 0}),
        ("named_checks", {"named_checks": "failure"}),
        ("quiet_time", {"head_at": NOW}),
    ]
    conditions = Conditions(github_approvals=1, checks=("e2e",), quiet_minutes=5)
    named: list[str | None] = []
    for position in range(len(breaks)):
        changes: dict[str, Any] = {"approvals": 1, "named_checks": "success"}
        for _reason, change in breaks[position:]:
            changes.update(change)
        if position == 0:
            changes.update(breaks[0][1], change_class="none")  # a reason no review changes wins over `unconfirmed`
        named.append(missing(broken(**changes), conditions))
    assert named == [reason for reason, _change in breaks]
    assert ["workgroup_off", "no_merge_account", "unread", *dict.fromkeys(named)] == list(REASONS)
    assert [reason for reason, _check in CHECKS] == named


def test_an_unknown_value_never_passes() -> None:
    """Fail closed: a flag must be exactly True or False, a state exactly a passing word, a count an integer."""
    for name in ("open", "base_listed", "mergeable", "criteria"):
        assert missing(broken(**{name: None})) is not None, name
        assert missing(broken(**{name: 1})) is not None, name
    for name in ("draft", "fork", "changes_requested", "protected", "base_release", "base_excluded"):
        assert missing(broken(**{name: None})) is not None, name
        assert missing(broken(**{name: 0})) is not None, name
    assert missing(broken(base_release_rule=None)) == "release_base"
    # an unknown default flag counts as a release branch unless the trusted file lists the base explicitly
    assert missing(broken(base_default=None, base_listed=False)) == "release_base"
    assert missing(broken(base_default=None, base_listed=None)) == "release_base"
    assert missing(broken(base_default=False, base_listed=None)) == "base_not_allowed"
    for name, value in (
        ("draft_hold", "None"),
        ("guard", "neutral"),
        ("review2", "skipped"),
        ("checks", "SUCCESS"),
        ("migrations", "skipped"),
    ):
        assert missing(broken(**{name: value})) == name, name
    assert missing(broken(approvals=True), Conditions(github_approvals=1)) == "approvals"
    assert missing(broken(approvals="5"), Conditions(github_approvals=1)) == "approvals"
    assert missing(broken(approvals=5), Conditions(github_approvals=True)) == "approvals"
    assert missing(broken(named_checks="unknown"), Conditions(checks=("e2e",))) == "named_checks"
    assert missing(enabled=None) == "workgroup_off"  # type: ignore[arg-type]
    assert missing(account=1) == "no_merge_account"  # type: ignore[arg-type]


def test_only_a_class_of_the_list_is_a_class() -> None:
    """ADR-695 addendum of 2026-12-14 and ADR-1276: `markdown`, `tests`, `feature_off` and `bugfix` are classes; `none`,
    a class the device did not report and any other value fail closed. A class decides no other condition: every
    condition is still checked."""
    assert CLASSES == ("markdown", "tests", "feature_off", "bugfix")
    for change in CLASSES:
        assert classed(broken(change_class=change)) is True
        assert missing(broken(change_class=change)) is None
        assert missing(broken(change_class=change, guard="pending")) == "guard"
    unknown: tuple[Any, ...] = (None, "none", "docs", "Markdown", "", 1, True, "feature", "fix")
    for change in unknown:
        assert classed(broken(change_class=change)) is False, change
        assert missing(broken(change_class=change)) == "not_eligible", change


def test_a_head_in_no_class_waits_with_the_reason_of_the_device() -> None:
    """ADR-1276: `not_eligible` comes right after `unread` for every reason no review changes, so a head that can never
    merge shows why at once; `unconfirmed` waits behind the reviews; an unknown or absent reason is `unread`."""
    for why in CLASS_REASONS:
        facts = broken(change_class="none", class_reason=why, draft=True, guard="pending")
        assert class_reason(facts) == why
        assert missing(facts) == ("draft" if why == UNCONFIRMED else "not_eligible"), why
        assert missing(replace(facts, draft=False)) == ("guard" if why == UNCONFIRMED else "not_eligible"), why
    assert missing(broken(change_class="none", class_reason=UNCONFIRMED)) == "not_eligible"
    for unknown in (None, "", "Paths", "merged", 1):
        assert class_reason(broken(change_class="none", class_reason=unknown)) == "unread", unknown
        assert missing(broken(change_class="none", class_reason=unknown, open=False)) == "not_eligible", unknown
    # a reason beside a class changes nothing: the class decides
    assert missing(broken(change_class="bugfix", class_reason="paths")) is None


def test_the_reasons_are_the_closed_list_of_the_contract(repo_root: Path) -> None:
    listed = json.loads((repo_root / "contracts/enums/auto-merge-reasons.json").read_text(encoding="utf-8"))
    assert listed["reasons"] == [*REASONS, *OUTCOMES]
