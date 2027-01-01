"""U-HUB-mergepolicy (ADR-1658 decision 6): the shadow comparison of the assessment with auto-merge's decision on the
same facts - agreement, the explained differences of the catalogue, and everything else unexplained, which blocks
enforcement.

Red on the old state: nothing compared a second decision with auto-merge's.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from agent_hub.automerge.conditions import Conditions
from agent_hub.mergepolicy.assess import Inputs, assess
from agent_hub.mergepolicy.contract import Assessment
from agent_hub.mergepolicy.shadow import (
    EXPLAINED,
    KINDS,
    Comparison,
    Legacy,
    compare,
    enforceable,
    expected_reason,
    legacy_of,
    summary,
)
from tests.platform.hub.mergepolicy.corpus import NOW, POLICY, REPOS, direct_facts, feature_facts, release_facts

APP = REPOS[1]


def _assessment(**changes: object) -> Assessment:
    found = assess(
        Inputs(APP.name, 1, "feature/x", "develop", "develop", APP.config(), POLICY, feature_facts(APP), NOW)
    )
    return replace(found, **changes)  # type: ignore[arg-type]


def test_the_kinds_and_the_catalogue() -> None:
    assert KINDS == ("agree", "explained", "unexplained")
    assert set(EXPLAINED) == {"release_flow", "main_direct_profile", "stage_outside_path", "config_unreadable"}
    for record, sentence in EXPLAINED.values():
        assert record.startswith("ADR-1658 decision ")
        assert sentence.endswith(".")


def test_legacy_of_without_and_with_facts() -> None:
    assert legacy_of(None, Conditions(), NOW) == Legacy("not_read_yet", False, False)
    assert legacy_of(None, Conditions(), NOW, unread="read_failed") == Legacy("read_failed", False, False)
    assert legacy_of(feature_facts(APP), Conditions(), NOW) == Legacy(None, False, False)
    draft = feature_facts(APP, draft=True, checks="none", mergeable=False)
    assert legacy_of(draft, Conditions(), NOW) == Legacy("draft", True, False)


def test_expected_reason_folds_the_authorization_into_not_eligible() -> None:
    assert expected_reason(_assessment(authorization="person_order", first_failing="checks")) == "not_eligible"
    assert expected_reason(_assessment(first_failing="checks")) == "checks"


@pytest.mark.parametrize(
    ("files", "protected", "first", "reason"),
    [
        (None, False, "rules_mixed", "files_unread"),
        (None, True, "protected_path", "files_unread"),
        ("mixed", False, "rules_mixed", "rules_mixed"),
        ("none", True, "protected_path", "protected_path"),
    ],
)
def test_unknown_files_agree_under_their_true_name(files: str | None, protected: bool, first: str, reason: str) -> None:
    """ADR-4767: auto-merge names a hold on the changed files `files_unread` while they are not known, the assessment
    its rule; a hold on known files keeps its name on both sides."""
    facts = feature_facts(APP, rules_files=files, protected=protected)
    found = assess(Inputs(APP.name, 1, "feature/x", "develop", "develop", APP.config(), POLICY, facts, NOW))
    compared = compare(found, legacy_of(facts, Conditions(), NOW))
    assert found.first_failing == first
    assert (compared.kind, compared.legacy_reason, compared.expected_reason) == ("agree", reason, reason)


def test_feature_agreement_and_mismatch() -> None:
    agree = compare(_assessment(), Legacy(None, False, False))
    assert (agree.kind, agree.code, agree.expected_reason) == ("agree", None, None)
    other = compare(_assessment(), Legacy("checks", False, False))
    assert (other.kind, other.code) == ("unexplained", "mismatch")
    wish = compare(_assessment(), Legacy(None, True, False))
    assert wish.kind == "unexplained"


def test_without_facts_both_must_refuse() -> None:
    unknown = _assessment(verdict="unknown", first_failing="facts")
    assert compare(unknown, Legacy("read_failed", False, False)).kind == "agree"
    assert compare(unknown, Legacy(None, False, False)).kind == "unexplained"
    assert compare(unknown, Legacy("draft", True, False)).kind == "unexplained"
    assert compare(unknown, Legacy("checks", False, True)).kind == "unexplained"


@pytest.mark.parametrize(
    ("stage", "verdict", "code"),
    [
        ("release_staging", "person", "release_flow"),
        ("release_main", "wait", "release_flow"),
        ("main_direct", "person", "main_direct_profile"),
        ("unknown", "blocked", "stage_outside_path"),
    ],
)
def test_explained_differences(stage: str, verdict: str, code: str) -> None:
    found = compare(_assessment(stage=stage, verdict=verdict), Legacy("not_eligible", False, False))
    assert (found.kind, found.code) == ("explained", code)
    assert found.to_json() == {
        "kind": "explained",
        "code": code,
        "verdict": verdict,
        "legacy_reason": "not_eligible",
        "expected_reason": None,
        "record": EXPLAINED[code][0],
    }


@pytest.mark.parametrize(
    ("stage", "verdict", "legacy"),
    [
        ("release_main", "person", Legacy(None, False, False)),  # the legacy decision would merge a release
        ("release_main", "merge", Legacy("not_eligible", False, False)),  # the assessment would merge a release
        ("release_main", "person", Legacy("not_eligible", True, False)),
        ("main_direct", "person", Legacy("not_eligible", False, True)),
        ("unknown", "wait", Legacy("not_eligible", False, False)),
    ],
)
def test_never_explained(stage: str, verdict: str, legacy: Legacy) -> None:
    found = compare(_assessment(stage=stage, verdict=verdict), legacy)
    assert (found.kind, found.code) == ("unexplained", "mismatch")
    assert found.to_json()["record"] is None


def test_an_unreadable_config_is_never_explained_as_off_path() -> None:
    """Review 1 of head bd2460a: a configuration that did not read waits (`config_unreadable`), never `blocked` and
    never `stage_outside_path`; a `blocked` head whose configuration did not read stays unexplained."""
    unreadable = {"config": "unreadable"}
    waiting = _assessment(stage="unknown", verdict="wait", provenance=unreadable)
    assert compare(waiting, Legacy("review2", False, False)).code == "config_unreadable"
    blocked = _assessment(stage="unknown", verdict="blocked", provenance=unreadable)
    assert compare(blocked, Legacy("review2", False, False)).kind == "unexplained"


def test_an_unreadable_config_with_fresh_facts_waits() -> None:
    waiting = feature_facts(APP, review2="missing")
    found = assess(Inputs(APP.name, 1, "feature/x", "develop", "develop", None, POLICY, waiting, NOW))
    assert (found.profile, found.stage, found.verdict, found.first_failing) == (
        "undeclared",
        "unknown",
        "wait",
        "stage",
    )
    assert found.rules[0].outcome == "unknown"
    assert compare(found, legacy_of(waiting, Conditions(), NOW)).code == "config_unreadable"
    # where auto-merge would merge on the same facts, the difference stays unexplained (one side would merge)
    clean = assess(Inputs(APP.name, 1, "feature/x", "develop", "develop", None, POLICY, feature_facts(APP), NOW))
    assert compare(clean, legacy_of(feature_facts(APP), Conditions(), NOW)).kind == "unexplained"


def test_summary_and_enforceable() -> None:
    agree = Comparison("agree", None, "merge", None, None)
    explained = Comparison("explained", "release_flow", "person", "not_eligible", None)
    unexplained = Comparison("unexplained", "mismatch", "merge", "checks", None)
    assert summary([agree, explained, explained]) == {
        "agree": 1,
        "explained": 2,
        "explained:release_flow": 2,
    }
    assert enforceable([agree, explained]) is True
    assert enforceable([agree, unexplained]) is False
    assert enforceable([]) is False


def test_real_assessments_of_each_stage_compare() -> None:
    notes = REPOS[7]
    release_of = release_facts(APP)
    direct_of = direct_facts(notes)
    release = assess(Inputs(APP.name, 1, "staging", "main", "develop", APP.config(), POLICY, release_of, NOW))
    direct = assess(Inputs(notes.name, 1, "notes/x", "main", "main", {}, POLICY, direct_of, NOW))
    assert compare(release, legacy_of(release_of, Conditions(), NOW)).code == "release_flow"
    assert compare(direct, legacy_of(direct_of, Conditions(), NOW)).code == "main_direct_profile"
