"""U-HUB-automerge (ADR-695 sections 2-4 and 10 point 4): the conditions of auto-merge on the facts of one head, in
their order, failing closed (`agent_hub.automerge.conditions`).

Red on the old state: there was no decision of the hub - a person merged every pull request."""

from __future__ import annotations

import itertools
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
    DISPATCH_AFTER,
    DRAFT_HOLDS,
    DRAFT_NAMED,
    FILES_UNREAD,
    HAND_OVER,
    METHODS,
    NO_READY_WRITER,
    OUTCOMES,
    READY_ENDED,
    REASONS,
    Conditions,
    Facts,
    author_alone,
    beside_author,
    class_reason,
    classed,
    dispatch_wanted,
    draft_reason,
    first_missing,
    holding,
    method_of,
    ready_wanted,
)
from agent_hub.automerge.reads import READ_REASONS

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
    head_release=False,
    guard="success",
    review2="clean",
    checks="success",
    migrations="success",
    mergeable=True,
    changes_requested=False,
    criteria=True,
    protected=False,
    rules_files="none",
    approvals=0,
    named_checks="none",
    head_at=NOW - timedelta(hours=1),
    change_class="tests",
    review1="clean",
    guard_source="status",
    migration_files=False,
    wording=True,
    merge_methods=("merge", "squash", "rebase"),
    light_missing=False,
    red_checks=False,
    from_admin=True,
)
NONE = Conditions()


def missing(facts: Facts | None = PASSING, conditions: Conditions = NONE, **switch: bool) -> str | None:
    return first_missing(
        facts, conditions, NOW, enabled=switch.get("enabled", True), account=switch.get("account", True)
    )


def broken(**changes: Any) -> Facts:
    return replace(PASSING, **changes)


def test_a_finished_draft_is_wanted_ready() -> None:
    """`ready_wanted`: the draft is the first missing condition, no person holds it, Review 1 and Review 2 are clean, no
    check is red, and nothing outside `READY_WAITS` is missing; what only its checks or GitHub's ready state bring may
    still be missing."""
    draft = broken(draft=True, checks="none", guard="missing", mergeable=False, criteria=False)
    assert ready_wanted(draft, NONE, NOW, missing(draft)) is True
    # the gate's verdict red for the missing checks of a draft (`checks` failure) is no red check (`red_checks`)
    gated = replace(draft, checks="failure", guard="failure", guard_source="approval")
    assert ready_wanted(gated, NONE, NOW, missing(gated)) is True
    assert ready_wanted(PASSING, NONE, NOW, missing(PASSING)) is False  # no draft
    for changes in (
        {"draft_hold": "held"},
        {"draft_hold": "pending"},
        {"review1": "defects"},
        {"review2": "missing"},
        {"red_checks": True},
        {"red_checks": None},
        {"protected": True},
        {"fork": True},
        {"head_release": True},
        {"base_listed": False},
        {"changes_requested": True},
        {"wording": False},
        {"summary_both": False},
        {"rows_open": True},
        {"no_change_yet": True},
        {"merge_methods": ["rebase"]},
    ):
        held = replace(draft, **changes)
        assert ready_wanted(held, NONE, NOW, missing(held)) is False, changes
    assert ready_wanted(broken(draft=True, open=False), NONE, NOW, "closed") is False


def test_a_missing_summary_block_holds_no_merge() -> None:
    """ADR-702, amendment of 2026-12-26: only Ready asks `summary_both`; a ready pull request merges without it."""
    assert missing(broken(summary_both=False)) is None


def test_every_condition_met_orders_the_merge() -> None:
    assert missing() is None
    # the passing values of each condition (ADR-695 section 3): an undeclared migration series, a listed default
    # branch such as develop, approvals beyond what the link asks; a waived second run is none (ADR-1153)
    assert missing(broken(review2="waived")) == "review2"
    assert missing(broken(migrations="undeclared")) is None
    assert missing(broken(base_default=True)) is None
    assert missing(broken(approvals=3), Conditions(github_approvals=2)) is None
    assert missing(broken(approvals=2), Conditions(github_approvals=2)) is None
    # owner decision of 2026-12-14: no gate verdict where the guard is removed (the hub checks both reviews itself),
    # no migration status on a head that changes no migration file, a base that allows only a squash
    assert missing(broken(guard="missing", guard_source="approval")) is None
    assert missing(broken(migrations="missing", migration_files=False)) is None
    assert missing(broken(merge_methods=("squash",))) is None


def test_the_workgroup_and_the_merge_account_come_first() -> None:
    assert missing(enabled=False) == "workgroup_off"
    assert missing(None, enabled=False, account=False) == "workgroup_off"
    assert missing(account=False) == "no_merge_account"
    assert missing(None, account=False) == "no_merge_account"
    # without facts: the pure function names no cause (`store.decide` names it from `reads`), never the silent `unread`
    assert missing(None) == "not_read_yet"


CASES = [
    # the owner's decision of 2026-12-26: only an admin's pull request, whatever else is missing
    ("not_admin", {"from_admin": False}),
    ("not_admin", {"from_admin": None}),
    ("not_admin", {"from_admin": False, "change_class": "none", "draft": True}),
    # ADR-1276: only a head in a class merges, whatever wants the link
    ("not_eligible", {"change_class": "none"}),
    ("not_eligible", {"change_class": None}),
    # the pull request is closed or merged meanwhile
    ("closed", {"open": False}),
    ("draft", {"draft": True}),
    # ADR-695, addendum of 2026-12-25: a wait for a person and an open earlier pull request, also of a draft
    ("waits_for", {"waits_for": True}),
    ("waits_for", {"waits_for": True, "earlier_open": True, "draft": True}),
    ("earlier_open", {"earlier_open": True, "draft": True}),
    # ADR-695, addendum of 2026-12-29: a head without a change, whatever its reviews and checks say
    ("no_change_yet", {"no_change_yet": True}),
    ("no_change_yet", {"no_change_yet": True, "draft": True}),
    ("no_change_yet", {"no_change_yet": True, "from_admin": False, "from_owner": True}),
    # decision D3: never a pull request from a fork
    ("fork", {"fork": True}),
    # ADR-695 section 2: never into a release branch, whatever `auto_merge.bases` says
    ("release_base", {"base_release": True}),
    ("release_base", {"base_excluded": True}),
    ("release_base", {"base_release_rule": True}),
    # ADR-695 addendum of 2026-12-14: never a head of the release path of the same repository (develop, staging,
    # main into any base), also when the device could not tell
    ("release_base", {"head_release": True}),
    # an older device that does not report the fact: counted as a release (fail closed)
    ("release_base", {"head_release": None}),
    ("release_base", {"base_default": True, "base_listed": False}),
    ("base_not_allowed", {"base_listed": False}),
    # a human draft hold, also one that could not be read or is still pending
    ("draft_hold", {"draft_hold": "held"}),
    ("draft_hold", {"draft_hold": "unavailable"}),
    ("draft_hold", {"draft_hold": "pending"}),
    ("guard", {"guard": "failure"}),
    ("guard", {"guard": "pending"}),
    ("guard", {"guard": "missing"}),
    # owner decision of 2026-12-14: a present verdict of the gate that is not success blocks also where the guard is
    # removed; a missing guard status of a guard workflow, or one of an unnamed source, still blocks
    ("guard", {"guard": "failure", "guard_source": "approval"}),
    ("guard", {"guard": "pending", "guard_source": "approval"}),
    ("guard", {"guard": "missing", "guard_source": None}),
    # Review 1 of exactly this head without a defect (the device reports the guard's choice of the first run)
    ("review1", {"review1": "defects"}),
    ("review1", {"review1": "missing"}),
    ("review1", {"review1": None}),
    ("review1", {"guard": "missing", "guard_source": "approval", "review1": "missing"}),
    # stricter than the guard: a second run with defects, or none at all (also of an older head: `missing`)
    ("review2", {"review2": "defects"}),
    ("review2", {"review2": "missing"}),
    # red, cancelled (failure as Ready reads it), running and absent checks
    ("checks", {"checks": "failure"}),
    ("checks", {"checks": "pending"}),
    ("checks", {"checks": "none"}),
    ("migrations", {"migrations": "failure"}),
    ("migrations", {"migrations": "pending"}),
    # a missing status passes only on a head that changes no migration file
    ("migrations", {"migrations": "missing", "migration_files": True}),
    ("migrations", {"migrations": "missing", "migration_files": None}),
    ("migrations", {"migrations": "failure", "migration_files": False}),
    ("not_mergeable", {"mergeable": False}),
    ("changes_requested", {"changes_requested": True}),
    ("pr_text", {"wording": False}),
    ("pr_text", {"wording": None}),
    ("merge_criteria", {"criteria": False}),
    # ADR-695 section 4: the gate itself stays with a person
    ("protected_path", {"protected": True}),
    # ADR-4767: rules documents with other files and without a release; a list of files the hub did not read whole holds
    # as strictly and names what is true, also where the unknown list counts as a protected path
    ("rules_mixed", {"rules_files": "mixed"}),
    ("files_unread", {"rules_files": None}),
    ("files_unread", {"rules_files": None, "protected": True}),
    ("files_unread", {"rules_files": "later"}),
    ("rules_mixed", {"rules_files": "mixed", "rules_released": True}),
    ("rules_release", {"rules_files": "only"}),
    ("rules_release", {"rules_files": "only", "rules_released": None}),
    # a base whose rules allow only a rebase, none at all, or methods the device did not measure
    ("merge_method", {"merge_methods": ("rebase",)}),
    ("merge_method", {"merge_methods": ()}),
    ("merge_method", {"merge_methods": None}),
]


@pytest.mark.parametrize(("reason", "changes"), CASES)
def test_each_condition_holds_the_merge(reason: str, changes: dict[str, Any]) -> None:
    assert missing(broken(**changes)) == reason


def test_no_order_and_no_setting_merges_a_head_without_a_change() -> None:
    """Red before: a pull request of 0 changed files was merged on the clean Review 1 of its empty commit."""
    empty = broken(no_change_yet=True)
    for given in (Conditions(merge_order=True), Conditions(self_merge=True, review2_after=True)):
        assert missing(empty, given) == "no_change_yet"
        assert missing(PASSING, given) is None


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
        ("not_admin", {"from_admin": False}),
        ("not_eligible", {"change_class": "none"}),
        ("closed", {"open": False}),
        ("waits_for", {"waits_for": True}),
        ("earlier_open", {"earlier_open": True}),
        ("no_change_yet", {"no_change_yet": True}),
        ("draft", {"draft": True}),
        ("fork", {"fork": True}),
        ("release_base", {"base_release": True}),
        ("base_not_allowed", {"base_listed": False}),
        ("draft_hold", {"draft_hold": "held"}),
        ("guard", {"guard": "failure"}),
        ("review1", {"review1": "missing"}),
        ("review2", {"review2": "missing"}),
        ("checks", {"checks": "pending"}),
        ("migrations", {"migrations": "failure"}),
        ("not_mergeable", {"mergeable": False}),
        ("changes_requested", {"changes_requested": True}),
        ("pr_text", {"wording": False}),
        ("merge_criteria", {"criteria": False}),
        ("protected_path", {"protected": True}),
        ("rules_mixed", {"rules_files": "mixed"}),
        ("rules_release", {"rules_files": "only"}),
        ("merge_method", {"merge_methods": ()}),
        ("approvals", {"approvals": 0}),
        ("named_checks", {"named_checks": "failure"}),
        ("quiet_time", {"head_at": NOW}),
    ]
    conditions = Conditions(github_approvals=1, checks=("e2e",), quiet_minutes=5)
    named: list[str | None] = []
    for position in range(len(breaks)):
        changes: dict[str, Any] = {"approvals": 1, "named_checks": "success"}
        for _reason, change in reversed(breaks[position:]):  # `rules_mixed` and `rules_release` share one fact
            changes.update(change)
        named.append(missing(broken(**changes), conditions))
    assert named == [reason for reason, _change in breaks]
    # without facts the hub names why (`reads.READ_REASONS`); `unread` stays only on rows of a previous hub
    assert ["workgroup_off", "no_merge_account", *READ_REASONS, "unread", *named] == list(REASONS)
    assert [reason for reason, _check in CHECKS] == named == list(REASONS[3 + len(READ_REASONS) :])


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


@pytest.mark.parametrize(
    ("review2", "after", "holds"),
    [
        ("clean", False, False),
        ("missing", False, True),
        ("missing", True, False),
        ("waived", True, False),
        ("defects", False, True),
        ("defects", True, True),
        ("skipped", True, True),
        (None, True, True),
    ],
)
def test_a_review_2_that_follows_the_merge_holds_it_unless_it_is_not_there_yet(
    review2: str | None, after: bool, holds: bool
) -> None:
    """ADR-1153, amendment of 2026-12-27; red before for `defects`, `skipped` and None with `after`: Review 2 was thrown
    away there whatever it said."""
    found = missing(broken(review2=review2), Conditions(review2_after=after))
    assert found == ("review2" if holds else None)


def test_only_an_admins_merge_order_lifts_the_author() -> None:
    """The switch `hub_self_merge` and a class say nothing about the person; an order was given by an admin."""
    member = broken(from_admin=False)
    assert missing(member, Conditions(self_merge=True)) == "not_admin"
    assert missing(member, Conditions(self_merge=True, review2_after=True)) == "not_admin"
    assert missing(member, Conditions(merge_order=True)) is None
    assert missing(replace(member, review2="missing"), Conditions(merge_order=True)) == "review2"


def test_a_members_draft_is_not_taken_out_of_draft_but_its_light_checks_start() -> None:
    draft = broken(from_admin=False, draft=True, checks="none", guard="missing", mergeable=False)
    assert ready_wanted(draft, NONE, NOW, missing(draft)) is False
    waiting = broken(from_admin=False, light_missing=True, checks="none")
    first = missing(waiting)
    assert first == "not_admin"
    assert beside_author(waiting, NONE, NOW, first) == "checks"
    assert dispatch_wanted(waiting, beside_author(waiting, NONE, NOW, first)) is True
    # nothing else is missing, and a reason that is not the author's stays
    alone = broken(from_admin=False)
    assert beside_author(alone, NONE, NOW, missing(alone)) is None
    assert author_alone(alone, NONE, NOW) is True
    assert author_alone(waiting, NONE, NOW) is False
    assert beside_author(waiting, NONE, NOW, "closed") == "closed"


def test_only_a_class_of_the_list_is_a_class() -> None:
    """ADR-1276 (rule of the owner of 2026-12-15, it replaces "a class decides nothing" of the decision of 2026-12-14):
    `markdown` and `tests` are classes, and since the owner's correction of 2026-12-16 `bugfix` and `feature_off`, which
    the pull request declares, both reviews confirm and the hub checks mechanically (`declared`); `none`, a class the
    facts do not carry and any other value fail closed. A class decides no other condition: every condition is still
    checked."""
    assert CLASSES == ("markdown", "tests", "bugfix", "feature_off")
    for change in CLASSES:
        assert classed(broken(change_class=change)) is True
        assert missing(broken(change_class=change)) is None
        assert missing(broken(change_class=change, guard="pending")) == "guard"
        assert missing(broken(change_class=change, protected=True)) == "protected_path"
    unknown: tuple[Any, ...] = (None, "none", "docs", "Markdown", "", 1, True, "Bugfix", "feature_on")
    for change in unknown:
        assert classed(broken(change_class=change)) is False, change
        assert missing(broken(change_class=change)) == "not_eligible", change


def test_a_head_in_no_class_waits_first_and_says_why() -> None:
    """ADR-1276: `not_eligible` comes right after the reasons without facts, before every other condition, so a head
    that can never merge shows why at once: `unread` without a reported class, `no_class` for any other head in no
    class."""
    assert CLASS_REASONS == (
        "unread",
        "no_class",
        "not_asked",
        "class_declaration",
        "class_unconfirmed",
        "class_paths",
        "bugfix_without_test",
        "switch_on",
        "switch_unread",
    )
    assert missing(broken(change_class="none", draft=True, guard="pending")) == "not_eligible"
    assert class_reason(broken(change_class=None)) == "unread"
    assert class_reason(broken(change_class=None), asked=False) == "not_asked"
    assert class_reason(broken(change_class="none"), asked=False) == "no_class"
    for change in ("none", "feature_on", "", 1):
        assert class_reason(broken(change_class=change)) == "no_class", change
    # why a declared class does not hold (correction of 2026-12-16); a word outside the list is `no_class`
    for check in CLASS_REASONS[3:]:
        assert class_reason(broken(change_class="none", class_check=check)) == check
    for other in ("unread", "no_class", "other", None):
        assert class_reason(broken(change_class="none", class_check=other)) == "no_class"


def test_a_head_in_no_class_is_neither_readied_nor_given_light_checks() -> None:
    """ADR-1276: a finished draft in no class is not marked ready and gets no start of its light checks by the hub:
    a person merges it (the hub's Ready step and dispatch serve only a head it may merge)."""
    draft = broken(draft=True, checks="none", guard="missing", mergeable=False, criteria=False)
    assert ready_wanted(draft, NONE, NOW, missing(draft)) is True
    unclassed = replace(draft, change_class="none")
    assert missing(unclassed) == "not_eligible"
    assert ready_wanted(unclassed, NONE, NOW, missing(unclassed)) is False
    waiting = broken(light_missing=True, checks="none", change_class="none")
    assert dispatch_wanted(waiting, missing(waiting)) is False


def test_the_hub_chooses_a_merge_commit_before_a_squash_and_never_a_rebase() -> None:
    """The method the hub orders (`method_of`): DFXswiss/agent's rulesets allow only a squash, so the hub orders one;
    a base that allows a merge commit gets one; a rebase is never ordered; unknown values count for nothing."""
    assert METHODS == ("merge", "squash")
    assert method_of(PASSING) == "merge"
    assert method_of(broken(merge_methods=("squash", "rebase"))) == "squash"
    assert method_of(broken(merge_methods=("rebase",))) is None
    assert method_of(broken(merge_methods=None)) is None
    assert method_of(broken(merge_methods=["squash"])) is None  # only a tuple is read


@pytest.mark.parametrize("missing_reason", DISPATCH_AFTER)
def test_the_light_checks_are_started_for_a_head_with_a_clean_review_1_and_no_run(missing_reason: str) -> None:
    """The hub starts the CI gate of a head (`dispatch_wanted`) when every condition before `guard` holds, Review 1 of
    the head is clean, no check is red but the verdicts on A38 (`red_checks` false) and a required light workflow has no
    run; never for another red check, nor for a device that does not report one."""
    waiting = broken(light_missing=True, checks="none")
    assert dispatch_wanted(waiting, missing_reason) is True
    assert dispatch_wanted(broken(light_missing=True, checks="pending"), missing_reason) is True
    assert dispatch_wanted(broken(light_missing=True, checks="failure", red_checks=True), missing_reason) is False
    assert dispatch_wanted(broken(light_missing=True, checks="none", red_checks=None), missing_reason) is False
    assert dispatch_wanted(broken(light_missing=False, checks="none"), missing_reason) is False
    assert dispatch_wanted(broken(light_missing=None, checks="none"), missing_reason) is False
    assert dispatch_wanted(broken(light_missing=True, checks="none", review1="missing"), missing_reason) is False


def test_a_red_gate_verdict_for_missing_light_checks_does_not_hold_their_start() -> None:
    """Review 1 finding 5 at b3b8a13: the facts as the device reports a head of DFXswiss/agent whose light checks never
    ran - the gate's check run `agent/approval` red because `platform-pr-check` is missing, so `checks` is `failure` and
    `guard` `failure` - start the light checks, because no check but the verdict on A38 is red (`red_checks` false).
    Red on the old state: `checks` `failure` held the start."""
    device = broken(guard="failure", guard_source="approval", checks="failure", light_missing=True, red_checks=False)
    reason = missing(device)
    assert reason == "guard"
    assert dispatch_wanted(device, reason) is True
    # the same head where the guard's status is red (a repository with the guard workflow)
    status = replace(device, guard_source="status")
    assert dispatch_wanted(status, missing(status)) is True
    # a red check besides the verdicts (the device's `red_checks`) still holds the start
    assert dispatch_wanted(replace(device, red_checks=True), reason) is False


@pytest.mark.parametrize(
    "missing_reason", [None, "draft", "fork", "release_base", "draft_hold", "review1", "migrations"]
)
def test_no_start_before_every_earlier_condition_holds(missing_reason: str | None) -> None:
    assert dispatch_wanted(broken(light_missing=True, checks="none"), missing_reason) is False


def test_the_reasons_are_the_closed_list_of_the_contract(repo_root: Path) -> None:
    listed = json.loads((repo_root / "contracts/enums/auto-merge-reasons.json").read_text(encoding="utf-8"))
    assert listed["reasons"] == [*REASONS, FILES_UNREAD, *DRAFT_HOLDS, *HAND_OVER, *OUTCOMES]


def test_unknown_files_hold_as_before_and_every_place_names_them() -> None:
    """ADR-4767: a head whose changed files the hub does not know is held by the same conditions as ever - only the name
    is the true one: for the first missing condition, beside the author, on a draft and for the next job."""
    unread = broken(rules_files=None, protected=True)
    held = {reason for reason, test in CHECKS if test(unread, NONE, NOW)}
    assert held == {"protected_path", "rules_mixed"}
    assert missing(unread) == FILES_UNREAD
    assert beside_author(replace(unread, from_admin=False), NONE, NOW, "not_admin") == FILES_UNREAD
    assert holding(unread, NONE, NOW) == FILES_UNREAD
    draft = replace(unread, draft=True)
    assert ready_wanted(draft, NONE, NOW, missing(draft)) is False
    assert draft_reason(draft, NONE, NOW) == FILES_UNREAD
    # an owner lifts the protected path and nothing of the rules documents
    assert missing(replace(unread, from_owner=True)) == FILES_UNREAD
    # another condition keeps its own name, and known files keep theirs
    assert missing(replace(unread, wording=False)) == "pr_text"
    assert missing(replace(unread, rules_files="none")) == "protected_path"
    assert missing(replace(unread, rules_files="mixed", protected=False)) == "rules_mixed"


# --------------------------------------------------------------------- what a draft shows (addendum of 2026-12-31)

DRAFT = broken(draft=True, checks="none", guard="missing", guard_source="approval", mergeable=False)
"""A finished draft: nothing but its draft, and what its ready state brings, is missing."""
HOLDS: list[tuple[str, dict[str, Any]]] = [
    ("fork", {"fork": True}),
    ("release_base", {"head_release": True}),
    ("base_not_allowed", {"base_listed": False}),
    ("draft_hold", {"draft_hold": "held"}),
    ("not_mergeable", {"conflict": True, "rows_open": True}),  # never alone: such a draft is marked ready all the same
    ("review1", {"review1": "missing"}),
    ("review2", {"review2": "defects"}),
    ("checks", {"checks": "failure", "red_checks": True, "light_open": True}),
    ("heavy_rows", {"rows_open": True, "rows_unread": False}),
    ("changes_requested", {"changes_requested": True}),
    ("pr_text", {"wording": False}),
    ("summary_missing", {"summary_both": False}),
    ("protected_path", {"protected": True}),
    ("merge_method", {"merge_methods": ()}),
    ("ready_unread", {"rows_open": True, "rows_unread": True}),
]
"""What may hold the Ready of a draft, in the order it is named."""


def test_every_hold_of_a_draft_names_itself() -> None:
    """Red before: every one of them showed `draft`, whatever held it. The two left out say why the hub does not mark
    a draft ready although nothing on its head holds it, as `ready_unread` also does: they are the store's
    (`store._not_marked`, `test_name_wait.py`)."""
    store_only = {NO_READY_WRITER, READY_ENDED}
    # `files_unread` stands for a protected path of files nobody knows (`test_unknown_files_hold_as_before...`)
    assert {name for name, _changes in HOLDS} | store_only | {FILES_UNREAD} == DRAFT_NAMED
    assert draft_reason(DRAFT, NONE, NOW) == "draft"
    for name, changes in HOLDS:
        held = replace(DRAFT, **changes)
        assert missing(held) == "draft", name
        assert ready_wanted(held, NONE, NOW, "draft") is False, name
        assert draft_reason(held, NONE, NOW) == name


def test_of_several_holds_the_first_one_is_named() -> None:
    """All at once, then without the first, the second and so on: always exactly one, in the order of `HOLDS`."""
    named = []
    for position in range(len(HOLDS)):
        changes: dict[str, Any] = {}
        for _name, change in reversed(HOLDS[position:]):
            changes.update(change)
        named.append(draft_reason(replace(DRAFT, **changes), NONE, NOW))
    assert named == [name for name, _changes in HOLDS]


@pytest.mark.parametrize(
    ("changes", "after", "named"),
    [
        ({"review2": "missing"}, False, "review2"),
        ({"review2": "missing", "rows_open": True}, False, "heavy_rows"),  # a defect of Review 2 comes before them
        ({"review2": "defects", "rows_open": True}, False, "review2"),
        ({"review2": "missing", "light_open": True}, False, "checks"),
        ({"light_open": True}, False, "draft"),  # the hub marks it ready all the same: its checks follow
        ({"rows_open": True, "light_open": True}, False, "checks"),
        ({"rows_open": True, "light_open": None}, False, "checks"),
        ({"rows_open": None}, False, "heavy_rows"),
        # a verdict on the rows nobody could read names no open or red run, and comes after what is known to hold
        ({"rows_open": True, "rows_unread": True, "light_open": True}, False, "checks"),
        ({"rows_open": True, "rows_unread": True, "review2": "missing"}, False, "review2"),
        ({"rows_open": True, "rows_unread": True, "summary_both": False}, False, "summary_missing"),
        ({"red_checks": True}, False, "checks"),
        ({"red_checks": None}, False, "checks"),
        ({"summary_both": None}, False, "summary_missing"),
        # during a conflict no light check starts, so it comes before every step; alone it holds no Ready
        ({"conflict": True, "review2": "missing", "light_open": True}, False, "not_mergeable"),
        ({"conflict": True, "review1": "defects"}, False, "not_mergeable"),
        ({"conflict": True, "draft_hold": "held"}, False, "draft_hold"),
        ({"conflict": True}, False, "draft"),
        # Review 2 follows the merge: a missing one holds nothing, and the checks have to pass first
        ({"review2": "missing"}, True, "checks"),
        ({"review2": "missing", "checks": "success"}, True, "draft"),
        ({"review2": "defects", "checks": "success"}, True, "review2"),
    ],
)
def test_the_checks_come_before_what_waits_for_them(changes: dict[str, Any], after: bool, named: str) -> None:
    given = Conditions(review2_after=after)
    assert draft_reason(replace(DRAFT, **changes), given, NOW) == named


def _decisions(facts: Facts, given: Conditions) -> tuple[Any, ...]:
    """Every decision auto-merge takes on the facts of a head."""
    first = missing(facts, given)
    beside = beside_author(facts, given, NOW, first)
    return first, ready_wanted(facts, given, NOW, first), dispatch_wanted(facts, beside), holding(facts, given, NOW)


def test_the_shown_reason_changes_no_decision() -> None:
    """Over every combination of what holds a draft: it shows `draft` exactly when the hub marks it ready, else one hold
    of the closed list; `first_missing` still answers `draft`, as the Ready and the start of the checks ask it; and
    `light_open`, `rows_unread` and `conflict`, which only the shown reason reads, change none of the decisions."""
    states: dict[str, tuple[Any, ...]] = {
        "review1": ("clean", "missing", "defects"),
        "review2": ("clean", "missing", "defects"),
        "red_checks": (False, True),
        "checks": ("success", "pending"),
        "rows_open": (False, True),
        "light_open": (False, True),
        "summary_both": (True, False),
        "draft_hold": ("none", "held"),
        "changes_requested": (False, True),
        "protected": (False, True),
    }
    seen: set[str] = set()
    for values in itertools.product(*states.values()):
        facts = replace(DRAFT, **dict(zip(states, values, strict=True)))
        for given in (NONE, Conditions(review2_after=True)):
            first = missing(facts, given)
            assert first == "draft"
            shown = draft_reason(facts, given, NOW)
            assert (shown == "draft") is ready_wanted(facts, given, NOW, first), facts
            assert shown == "draft" or shown in DRAFT_NAMED, facts
            assert _decisions(facts, given) == _decisions(replace(facts, light_open=not facts.light_open), given)
            running = replace(facts, checks_running=True)  # only the tell reads it (`store._told`)
            assert (_decisions(running, given), draft_reason(running, given, NOW)) == (_decisions(facts, given), shown)
            red = replace(running, workflow_red=True)  # the tell's alone as well
            assert (_decisions(red, given), draft_reason(red, given, NOW)) == (_decisions(facts, given), shown)
            # the tell's alone as well
            blind = replace(facts, checks_unread=True, guard_unread=True, migrations_unread=True)
            assert (_decisions(blind, given), draft_reason(blind, given, NOW)) == (_decisions(facts, given), shown)
            blind = replace(facts, checks_withheld=True, tell_judged=False)
            assert (_decisions(blind, given), draft_reason(blind, given, NOW)) == (_decisions(facts, given), shown)
            unread = replace(facts, rows_unread=True)
            assert _decisions(facts, given) == _decisions(unread, given)
            unread_shown = draft_reason(unread, given, NOW)
            assert unread_shown != "heavy_rows", facts
            assert (unread_shown == "draft") is (shown == "draft"), facts
            conflict = replace(facts, conflict=True)
            assert _decisions(facts, given) == _decisions(conflict, given)
            named = shown if shown in ("draft", "draft_hold") else "not_mergeable"
            assert draft_reason(conflict, given, NOW) == named, facts
            seen.add(shown)
    assert seen == {
        "draft", "draft_hold", "review1", "review2", "checks", "heavy_rows", "changes_requested", "summary_missing",
        "protected_path",
    }  # fmt: skip
