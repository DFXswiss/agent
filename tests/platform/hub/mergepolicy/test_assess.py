"""U-HUB-mergepolicy (ADR-1658 decisions 2 and 3): the profile of a repository from its trusted state, the stage of a
pull request on it, and the assessment of one head - every branch of `agent_hub.mergepolicy.profile`, `.assess` and
`.contract`, failing closed.

Red on the old state: the hub had no assessment of a head outside auto-merge's conditions - no stage, no release, no
repository without staging or CI.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from agent_hub.automerge.conditions import CHECKS, Conditions, Facts, without_review
from agent_hub.automerge.rules.policy import SHIPPED, load
from agent_hub.mergepolicy import assess as assess_module
from agent_hub.mergepolicy.assess import (
    AUTHORIZING,
    EXPLANATIONS,
    MAIN_DIRECT_ORDER,
    OBSERVATIONS,
    PERMANENT,
    RELEASE_ORDER,
    SOURCES,
    Inputs,
    assess,
)
from agent_hub.mergepolicy.contract import (
    AUTHORIZATIONS,
    EXECUTOR,
    OUTCOMES,
    PROFILES,
    SCHEMA,
    STAGES,
    VERDICTS,
    Assessment,
    Rule,
)
from agent_hub.mergepolicy.profile import Profile, profile_of, stage_of
from tests.platform.hub.mergepolicy.corpus import (
    NOW,
    POLICY,
    REPOS,
    direct_facts,
    feature_facts,
    release_facts,
)

APP = REPOS[1]
AGENT = REPOS[0]
NOTES = REPOS[7]
STAGED: dict[str, Any] = {"a38": {"enforce": ["develop"], "exclude": ["staging", "main"], "default": "enforce"}}
TWO: dict[str, Any] = {"a38": {"enforce": ["develop"], "exclude": ["main"], "default": "enforce"}}


def _inputs(**changes: Any) -> Inputs:
    base = Inputs(
        repo=APP.name,
        number=7,
        head_ref="feature/x",
        base_ref="develop",
        default_branch="develop",
        config=APP.config(),
        policy=POLICY,
        facts=feature_facts(APP),
        now=NOW,
    )
    return replace(base, **changes)


# ---------------------------------------------------------------------------------------------- profile


def test_profile_unreadable_config_is_undeclared() -> None:
    profile = profile_of(None, "develop", guard_removed=False)
    assert (profile.kind, profile.path, profile.guard_source) == ("undeclared", (), "none")
    assert profile.reason == "the trusted .github/pr-guard.json did not read"


def test_profile_without_file_on_main_is_main_direct() -> None:
    profile = profile_of({}, "main", guard_removed=False)
    assert (profile.kind, profile.ci_required, profile.guard_source) == ("main_direct", False, "none")


def test_profile_without_file_on_develop_is_undeclared() -> None:
    assert profile_of({}, "develop", guard_removed=False).kind == "undeclared"


def test_profile_on_a_release_default_branch_is_undeclared() -> None:
    profile = profile_of(STAGED, "main", guard_removed=True)
    assert (profile.kind, profile.guard_source) == ("undeclared", "approval")
    assert profile.reason == "the default branch main is a release base"


def test_profile_three_stage_and_its_path() -> None:
    profile = profile_of(STAGED, "develop", guard_removed=False)
    assert profile.kind == "three_stage"
    assert profile.path == (("develop", "staging"), ("staging", "main"))
    assert profile.release_of("staging", "main")
    assert not profile.release_of("develop", "main")
    assert (profile.ci_required, profile.auto_ready, profile.guard_source) == (False, False, "status")


def test_profile_two_stage() -> None:
    profile = profile_of(TWO, "develop", guard_removed=False)
    assert (profile.kind, profile.path) == ("two_stage", (("develop", "main"),))


@pytest.mark.parametrize(
    "a38",
    [
        {"enforce": ["develop"], "exclude": [], "default": "enforce"},
        {"enforce": ["develop"], "exclude": "main", "default": "enforce"},
        "not an object",
    ],
)
def test_profile_without_a_release_base_in_scope_is_undeclared(a38: object) -> None:
    profile = profile_of({"a38": a38}, "develop", guard_removed=False)
    assert (profile.kind, profile.reason) == ("undeclared", "a38.exclude names no release base")


@pytest.mark.parametrize(
    ("lifecycle", "expected"),
    [
        ({"enabled": True, "auto_ready": True, "required_workflows": [".github/workflows/pr.yml"]}, (True, True)),
        ({"enabled": True, "auto_ready": False, "required_workflows": []}, (False, False)),
        ({"enabled": True, "required_workflows": "x"}, (False, False)),
        ({"enabled": False, "auto_ready": True, "required_workflows": [".github/workflows/pr.yml"]}, (False, False)),
        ("not an object", (False, False)),
    ],
)
def test_profile_reads_ci_and_ready_from_the_lifecycle(lifecycle: object, expected: tuple[bool, bool]) -> None:
    profile = profile_of({**STAGED, "lifecycle": lifecycle}, "develop", guard_removed=False)
    assert (profile.ci_required, profile.auto_ready) == expected


@pytest.mark.parametrize(
    ("kind", "head", "base", "same", "stage"),
    [
        ("main_direct", "notes/x", "main", True, "main_direct"),
        ("main_direct", "notes/x", "archive", True, "unknown"),
        ("undeclared", "feature/x", "develop", True, "unknown"),
        ("three_stage", "develop", "staging", True, "release_staging"),
        ("three_stage", "staging", "main", True, "release_main"),
        ("three_stage", "staging", "main", False, "unknown"),
        ("three_stage", "develop", "main", True, "unknown"),
        ("three_stage", "feature/x", "staging", True, "unknown"),
        ("three_stage", "main", "develop", True, "unknown"),
        ("three_stage", "Develop", "develop", True, "feature"),
        ("three_stage", "feature/x", "develop", False, "feature"),
        ("two_stage", "develop", "main", True, "release_main"),
        ("two_stage", "feature/x", "feature/y", True, "feature"),
    ],
)
def test_stage_of_each_pair(kind: str, head: str, base: str, same: bool, stage: str) -> None:
    paths = {
        "main_direct": (),
        "undeclared": (),
        "three_stage": (("develop", "staging"), ("staging", "main")),
        "two_stage": (("develop", "main"),),
    }
    default = "main" if kind == "main_direct" else "develop"
    profile = Profile(kind, default, paths[kind], True, "status", True, "test")
    assert stage_of(profile, head, base, same_repo=same) == stage


# ---------------------------------------------------------------------------------------------- contract


def test_the_words_of_the_contract_are_closed() -> None:
    assert SCHEMA == "merge-assessment/v1"
    assert PROFILES == ("three_stage", "two_stage", "main_direct", "undeclared")
    assert STAGES == ("feature", "release_staging", "release_main", "main_direct", "unknown")
    assert OUTCOMES == ("pass", "fail", "unknown", "not_applicable")
    assert VERDICTS == ("merge", "person", "wait", "blocked", "unknown")
    assert AUTHORIZATIONS == ("unattended", "person_order")
    assert EXECUTOR == "hub"
    assert set(EXPLANATIONS) == set(VERDICTS)
    assert OBSERVATIONS == ("guard_divergence", "policy_path_conflict", "policy_merge_agent", "no_required_ci")


def test_every_rule_has_a_source_a_record_and_a_sentence() -> None:
    codes = {code for code, _test in CHECKS if code not in AUTHORIZING} | set(RELEASE_ORDER) | set(MAIN_DIRECT_ORDER)
    codes |= {"stage", "facts", "merge_blockers"}
    assert codes == set(SOURCES)
    assert set(SOURCES) >= PERMANENT
    for source, record, sentence in SOURCES.values():
        assert source
        assert record.startswith("ADR-")
        assert sentence.endswith(".")


def test_assessment_json_and_rule_lookup() -> None:
    found = assess(_inputs())
    data = found.to_json()
    assert list(data) == [
        "schema",
        "repo",
        "number",
        "head_sha",
        "base_ref",
        "head_ref",
        "profile",
        "stage",
        "verdict",
        "authorization",
        "executor",
        "first_failing",
        "ready",
        "dispatch",
        "rules",
        "observations",
        "explanation",
        "provenance",
    ]
    assert json.loads(json.dumps(data)) == data
    assert data["executor"] == "hub"
    assert data["schema"] == SCHEMA
    checks = found.rule("checks")
    assert checks is not None
    assert checks.to_json() == {
        "code": "checks",
        "outcome": "pass",
        "source": "checks",
        "record": "ADR-1153",
        "explanation": "Holds.",
    }
    assert found.rule("release_head") is None
    empty = Assessment("o/r", 1, None, "develop", "x", "undeclared", "unknown", "unknown", "person_order", None,
                       False, False, (), "x")  # fmt: skip
    assert empty.provenance == {}
    assert empty.observations == ()


# ---------------------------------------------------------------------------------------------- feature


def test_a_classed_clean_feature_head_merges_unattended() -> None:
    found = assess(_inputs())
    assert (found.profile, found.stage, found.verdict, found.authorization) == (
        "three_stage",
        "feature",
        "merge",
        "unattended",
    )
    assert found.first_failing is None
    assert all(rule.outcome == "pass" for rule in found.rules)
    assert found.explanation == EXPLANATIONS["merge"]
    assert [rule.code for rule in found.rules] == [code for code, _test in CHECKS if code not in AUTHORIZING]


def test_an_unclassed_clean_feature_head_needs_a_person() -> None:
    found = assess(_inputs(facts=feature_facts(APP, change_class="none")))
    assert (found.verdict, found.authorization, found.explanation) == ("person", "person_order", EXPLANATIONS["person"])


def test_a_merge_order_authorizes_without_a_class() -> None:
    found = assess(_inputs(facts=feature_facts(APP, change_class="none"), conditions=Conditions(merge_order=True)))
    assert (found.verdict, found.authorization) == ("merge", "unattended")
    assert found.provenance["merge_order"] is True


def test_the_hub_that_merges_by_itself_needs_no_class_but_every_rule() -> None:
    """Switch `hub_self_merge` (`Conditions.self_merge`): the class authorizes nothing any more, a rule still holds."""
    itself = Conditions(self_merge=True)
    found = assess(_inputs(facts=feature_facts(APP, change_class="none"), conditions=itself))
    assert (found.verdict, found.authorization) == ("merge", "unattended")
    held = assess(_inputs(facts=feature_facts(APP, change_class="none", review2="defects"), conditions=itself))
    assert (held.verdict, held.first_failing) == ("wait", "review2")


def test_a_missing_review_2_that_follows_the_merge_is_not_applicable_and_never_passed() -> None:
    """ADR-1153, amendment of 2026-12-24 (`Conditions.review2_after`)."""
    after = Conditions(self_merge=True, review2_after=True)
    missing = feature_facts(APP, review2="missing")
    found = assess(_inputs(facts=missing, conditions=after, classes=True, open_blockers=0))
    assert found.verdict == "merge"
    assert (_outcome(found, "review2"), _outcome(found, "merge_blockers")) == ("not_applicable", "pass")
    clean = assess(_inputs(conditions=after, classes=True, open_blockers=0))
    assert _outcome(clean, "review2") == "pass"
    first = assess(_inputs(facts=feature_facts(APP, review1="defects", review2="missing"), conditions=after,
                           classes=True, open_blockers=1))  # fmt: skip
    assert (first.verdict, first.first_failing) == ("wait", "review1")
    assert _outcome(first, "merge_blockers") == "fail"


@pytest.mark.parametrize("review2", ["missing", "defects"])
@pytest.mark.parametrize("classes", [False, True])
def test_a_recorded_blocker_holds_also_where_review_2_follows_the_merge(review2: str, *, classes: bool) -> None:
    """ADR-1153, amendment of 2026-12-27. Red before: the verdict was `merge` whatever Review 2 had found. A blocker the
    facts do not know yet (`missing`) holds by the count of the records alone."""
    after = Conditions(self_merge=True, review2_after=True)
    facts = feature_facts(APP, review2=review2)
    found = assess(_inputs(facts=facts, conditions=after, classes=classes, open_blockers=1))
    failing = [rule.code for rule in found.rules if rule.outcome == "fail"]
    expected = (["review2"] if review2 == "defects" else []) + (["merge_blockers"] if classes else [])
    assert (found.verdict, failing) == ("wait" if expected else "merge", expected)


def _rows(**changes: Any) -> Facts:
    """The facts of a head of result rows alone without any review, as every assessment reads them
    (`conditions.without_review`)."""
    unreviewed: dict[str, Any] = {"review1": "missing", "review2": "missing", "rows_only": True}
    return without_review(feature_facts(APP, **{**unreviewed, **changes}))


@pytest.mark.parametrize("after", [False, True])
def test_result_rows_alone_merge_without_any_review_record(*, after: bool) -> None:
    """Switch `finding_classes` on: a head of result rows alone is owed no review, so no review record of it is no
    unknown count of merge blockers, also where Review 2 holds the merge (`review2_after` false).

    Red on the old state with `after` false: `merge_blockers` was `unknown` and the verdict `wait`, for a review that
    nobody gives."""
    conditions = Conditions(self_merge=True, review2_after=after)
    found = assess(_inputs(facts=_rows(), conditions=conditions, classes=True, open_blockers=None))
    assert [rule.code for rule in found.rules if rule.outcome != "pass"] == []
    assert (found.verdict, found.authorization, found.first_failing) == ("merge", "unattended", None)
    other = feature_facts(APP, review1="missing", review2="missing")
    owed = assess(_inputs(facts=other, conditions=conditions, classes=True, open_blockers=None))
    assert (owed.verdict, owed.first_failing, _outcome(owed, "merge_blockers")) == ("wait", "review1", "unknown")
    reviewed = assess(_inputs(conditions=Conditions(self_merge=True), classes=True, open_blockers=None))
    assert (reviewed.verdict, _outcome(reviewed, "merge_blockers")) == ("wait", "unknown")  # any other head, as before


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize(
    ("changes", "blockers", "failing"),
    [
        ({}, 2, ["merge_blockers"]),  # a record of the head all the same, and it names merge blockers
        ({"review1": "defects"}, 1, ["review1", "merge_blockers"]),
        ({"review1": "defects"}, None, ["review1", "merge_blockers"]),  # a defect no record counts is no zero
        ({"review2": "defects"}, 1, ["review2", "merge_blockers"]),
        ({"checks": "failure"}, None, ["checks"]),
    ],
)
def test_result_rows_alone_keep_every_blocker_a_review_recorded(
    changes: dict[str, Any], blockers: int | None, failing: list[str], *, after: bool
) -> None:
    """Only the missing count is answered: a count the hub read stays, a review with a defect holds, and so does every
    other rule of the stage."""
    conditions = Conditions(self_merge=True, review2_after=after)
    found = assess(_inputs(facts=_rows(**changes), conditions=conditions, classes=True, open_blockers=blockers))
    assert [rule.code for rule in found.rules if rule.outcome in ("fail", "unknown")] == failing
    assert found.verdict == "wait"


def _outcome(found: Assessment, code: str) -> str:
    """The outcome of the rule `code`, which the assessment must hold."""
    rule = found.rule(code)
    assert rule is not None, code
    return rule.outcome


def test_a_missing_fact_is_unknown_never_pass() -> None:
    found = assess(_inputs(facts=feature_facts(APP, review1=None)))
    rule = found.rule("review1")
    assert rule is not None
    assert rule.outcome == "unknown"
    assert (found.verdict, found.first_failing) == ("wait", "review1")
    assert found.explanation == "The head waits for review1: " + SOURCES["review1"][2]


def test_a_failing_permanent_rule_blocks_and_names_it() -> None:
    found = assess(_inputs(facts=feature_facts(APP, protected=True, draft=True)))
    assert (found.verdict, found.first_failing) == ("blocked", "draft")
    assert found.explanation == "The head can never merge as it is: protected_path: " + SOURCES["protected_path"][2]


FEATURE_CODES = [code for code, _test in CHECKS if code not in AUTHORIZING]


@pytest.mark.parametrize("blockers", [None, 0, 3])
def test_with_the_switch_off_the_merge_blockers_are_no_rule(blockers: int | None) -> None:
    """Switch `finding_classes` off (ADR-2294): the count of open merge blockers changes nothing."""
    found = assess(_inputs(open_blockers=blockers))
    assert [rule.code for rule in found.rules] == FEATURE_CODES
    assert (found.verdict, found.first_failing) == ("merge", None)


@pytest.mark.parametrize(
    ("blockers", "outcome", "verdict"),
    [(0, "pass", "merge"), (1, "fail", "wait"), (4, "fail", "wait"), (None, "unknown", "wait")],
)
def test_with_the_switch_on_an_open_merge_blocker_holds_the_merge(
    blockers: int | None, outcome: str, verdict: str
) -> None:
    """Switch on: `merge_blockers` follows `review2`; one open merge blocker of a review record at the head waits, a
    count the hub did not read is `unknown` and waits as well, none merges."""
    found = assess(_inputs(classes=True, open_blockers=blockers))
    at = FEATURE_CODES.index("review2") + 1
    assert [rule.code for rule in found.rules] == [*FEATURE_CODES[:at], "merge_blockers", *FEATURE_CODES[at:]]
    rule = found.rule("merge_blockers")
    assert rule is not None
    assert (rule.outcome, rule.record, found.verdict) == (outcome, "ADR-2294", verdict)
    assert found.first_failing == (None if outcome == "pass" else "merge_blockers")


def test_with_the_switch_on_the_blockers_change_no_release_stage() -> None:
    """Open to-dos and merge blockers hold no release: the release stage asks no such rule in either state."""
    release = _inputs(head_ref="develop", base_ref="staging", facts=release_facts(APP))
    off = assess(release)
    on = assess(replace(release, classes=True, open_blockers=2))
    assert [rule.code for rule in on.rules] == [rule.code for rule in off.rules] == list(RELEASE_ORDER)
    assert on.verdict == off.verdict


def test_the_wishes_of_ready_and_dispatch_follow_auto_merge() -> None:
    ready = assess(_inputs(facts=feature_facts(APP, draft=True, checks="none", mergeable=False)))
    assert (ready.ready, ready.dispatch) == (True, False)
    dispatch = assess(_inputs(facts=feature_facts(APP, review2="missing", checks="none", light_missing=True)))
    assert (dispatch.ready, dispatch.dispatch) == (False, True)


GUARDED = load(
    {
        **SHIPPED,
        "repositories": [*SHIPPED["repositories"], "example/*"],
        "a38": {**SHIPPED["a38"], "inline": ["DFXswiss/agent"], "guard_removed": ["DFXswiss/agent"]},
    }
)
"""The shipped policy as before the hub-only merge of 2026-12-18: `APP` still judged by its guard's status, the case of
every repository whose guard still runs."""


def test_the_guard_divergence_is_observed_only_for_a_guard_status() -> None:
    passes = assess(_inputs(policy=GUARDED, facts=feature_facts(APP, review2="missing")))
    fails = assess(_inputs(policy=GUARDED, facts=feature_facts(APP, guard="failure")))
    pending = assess(_inputs(policy=GUARDED, facts=feature_facts(APP, guard="pending")))
    agent = assess(_inputs(repo=AGENT.name, config=AGENT.config(), facts=feature_facts(AGENT, review2="missing")))
    assert passes.observations == fails.observations == ("guard_divergence",)
    assert pending.observations == agent.observations == ()
    assert agent.provenance["guard_source"] == "approval"


# ---------------------------------------------------------------------------------------------- without facts


def test_without_facts_the_verdict_is_unknown() -> None:
    found = assess(_inputs(facts=None, unread="read_failed"))
    assert (found.verdict, found.first_failing, found.head_sha) == ("unknown", "facts", None)
    assert found.rules[0].explanation == "No fresh facts of the head: read_failed."
    assert found.explanation == "The hub has no fresh facts of the head (facts); nothing is merged."
    assert found.provenance["facts_key"] is None
    assert found.provenance["merge_method"] is None
    assert assess(_inputs(facts=None)).rules[0].explanation == "No fresh facts of the head: not_read_yet."


# ---------------------------------------------------------------------------------------------- releases


def _release(**changes: Any) -> Inputs:
    release = {"head_ref": "staging", "base_ref": "main", "facts": release_facts(APP), "release_gate": "success"}
    return _inputs(**{**release, **changes})


@pytest.mark.parametrize(
    ("gate", "outcome", "verdict"),
    [
        ("success", "pass", "person"),
        ("none", "not_applicable", "person"),
        ("pending", "fail", "wait"),
        ("missing", "fail", "wait"),
        ("failure", "fail", "wait"),
        (None, "unknown", "wait"),
        ("other", "unknown", "wait"),
    ],
)
def test_the_release_gate_of_the_base_holds_a_release(gate: str | None, outcome: str, verdict: str) -> None:
    """ADR-1688 (closes ADR-1658 D-6): the checks the rulesets of the base require, such as `release gate` of `main`,
    hold a release until they passed; a state the hub did not read never passes."""
    found = assess(_release(release_gate=gate))
    rule = found.rule("release_gate")
    assert rule is not None
    assert (rule.outcome, found.verdict) == (outcome, verdict)
    if outcome == "unknown":
        assert (
            rule.explanation == "The hub did not read the release gate of the base or the checks its rulesets require."
        )
    if verdict == "wait":
        assert found.first_failing == "release_gate"


def test_the_feature_stage_asks_no_release_gate() -> None:
    assert assess(_inputs(release_gate="failure")).rule("release_gate") is None


def test_a_green_release_needs_a_person_and_never_merges_unattended() -> None:
    found = assess(_release())
    assert (found.stage, found.verdict, found.authorization) == ("release_main", "person", "person_order")
    assert [rule.code for rule in found.rules] == list(RELEASE_ORDER)
    rule = found.rule("release_reviews")
    assert rule is not None
    assert (rule.outcome, rule.explanation) == ("not_applicable", "The stage asks no such rule.")
    assert found.provenance["policy_merge"] == "human"


def test_a_release_to_staging_observes_the_policys_agent_merge() -> None:
    found = assess(_inputs(head_ref="develop", base_ref="staging", facts=release_facts(APP), release_gate="none"))
    assert (found.stage, found.verdict, found.observations) == ("release_staging", "person", ("policy_merge_agent",))


def test_a_release_without_a_loaded_policy_waits_unknown() -> None:
    found = assess(_release(policy=None))
    rule = found.rule("release_head")
    assert rule is not None
    assert (rule.outcome, rule.explanation) == ("unknown", "The approval policy does not load.")
    assert found.verdict == "wait"
    assert found.provenance["policy"] == "unloaded"


def test_a_release_of_a_repository_the_policy_does_not_serve_is_blocked() -> None:
    found = assess(_release(repo="other/repo"))
    head = found.rule("release_head")
    reviews = found.rule("release_reviews")
    assert head is not None
    assert head.outcome == "fail"
    assert reviews is not None
    assert reviews.outcome == "unknown"
    assert found.verdict == "blocked"
    assert found.provenance["policy"] == "unserved"


@pytest.mark.parametrize(
    ("changes", "word", "text"),
    [
        ({"policy": None}, "unloaded", "The approval policy does not load."),
        ({"repo": "other/repo"}, "unserved", "The approval policy does not serve this repository."),
    ],
)
def test_the_policy_word_and_the_reviews_text_name_why_there_is_no_rule(
    changes: dict[str, Any], word: str, text: str
) -> None:
    """Review 2 of head 78e2ddd: the provenance and the text of `release_reviews` name the true reason."""
    found = assess(_release(**changes))
    reviews = found.rule("release_reviews")
    assert reviews is not None
    assert (reviews.outcome, reviews.explanation) == ("unknown", text)
    assert found.provenance["policy"] == word


def test_a_served_repository_without_a_rule_of_the_base_is_no_base_rule() -> None:
    found = assess(_inputs(base_ref="feature/y", facts=feature_facts(APP, base_listed=False, base_default=False)))
    assert found.provenance["policy"] == "no_base_rule"
    assert found.provenance["policy_merge"] is None
    data = {**SHIPPED, "bases": {"develop": SHIPPED["bases"]["develop"], "staging": SHIPPED["bases"]["staging"]}}
    release = assess(_release(policy=load(data)))
    reviews = release.rule("release_reviews")
    assert reviews is not None
    assert reviews.explanation == "The approval policy names no rule of this base."
    assert release.provenance["policy"] == "no_base_rule"


def test_a_two_stage_release_conflicts_with_the_policy_path() -> None:
    packages = REPOS[4]
    found = assess(
        _inputs(repo=packages.name, config=packages.config(), head_ref="develop", base_ref="main",
                facts=release_facts(packages))
    )  # fmt: skip
    assert (found.stage, found.verdict, found.first_failing) == ("release_main", "blocked", "release_head")
    assert found.observations == ("policy_path_conflict",)


@pytest.mark.parametrize(
    ("review1", "review2", "outcome"),
    [("clean", "clean", "pass"), ("clean", "missing", "fail"), (None, "clean", "unknown")],
)
def test_release_reviews_where_the_policy_asks_them(review1: str | None, review2: str, outcome: str) -> None:
    data = {
        **SHIPPED,
        "bases": {**SHIPPED["bases"], "main": {"heads": ["staging"], "reviews": "a38", "merge": "human"}},
    }
    found = assess(_release(policy=load(data), facts=release_facts(APP, review1=review1, review2=review2)))
    rule = found.rule("release_reviews")
    assert rule is not None
    assert rule.outcome == outcome


# ---------------------------------------------------------------------------------------------- main_direct


def _direct(**changes: Any) -> Inputs:
    direct = {
        "repo": NOTES.name,
        "config": {},
        "default_branch": "main",
        "head_ref": "notes/x",
        "base_ref": "main",
        "facts": direct_facts(NOTES),
    }
    return _inputs(**{**direct, **changes})


@pytest.mark.parametrize(
    ("checks", "verdict"), [("none", "person"), ("success", "person"), ("pending", "wait"), ("failure", "wait")]
)
def test_main_direct_needs_no_ci_but_a_check_that_ran_must_pass(checks: str, verdict: str) -> None:
    found = assess(_direct(facts=direct_facts(NOTES, checks=checks)))
    assert (found.profile, found.stage, found.verdict, found.authorization) == (
        "main_direct",
        "main_direct",
        verdict,
        "person_order",
    )
    assert [rule.code for rule in found.rules] == list(MAIN_DIRECT_ORDER)
    assert found.provenance["config"] == "absent"
    assert found.provenance["guard_source"] == "none"


def test_main_direct_into_another_base_is_off_path() -> None:
    found = assess(_direct(base_ref="archive"))
    assert (found.stage, found.verdict, found.first_failing) == ("unknown", "blocked", "stage")
    assert found.rules[0].explanation == (
        "notes/x into archive: no trusted .github/pr-guard.json and the default branch main: changes go to main itself."
    )


# ---------------------------------------------------------------------------------------------- provenance


def test_provenance_names_every_trusted_input() -> None:
    found = assess(_inputs(policy=GUARDED, guard_pin="b" * 40, facts=feature_facts(APP, guard_source="status")))
    assert assess(_inputs()).provenance["guard_source"] == "approval"  # the shipped policy: `APP`'s guard is retired
    assert found.provenance == {
        "profile_reason": "a38.exclude names staging and main: the path runs through staging",
        "default_branch": "develop",
        "config": "trusted",
        "guard_source": "status",
        "guard_pin": "b" * 40,
        "policy": "loaded",
        "policy_merge": "agent",
        "facts_key": "F" * 43,
        "facts_guard_source": "status",
        "merge_order": False,
        "from_admin": True,
        "from_owner": False,
        "change_class": "tests",
        "merge_method": "squash",
    }
    assert assess(_inputs(config=None, facts=None)).provenance["config"] == "unreadable"


def test_a_docs_profile_without_required_ci_is_observed() -> None:
    docs = REPOS[5]
    found = assess(_inputs(repo=docs.name, config=docs.config(), facts=feature_facts(docs)))
    assert found.observations == ("no_required_ci",)


def test_the_module_has_no_second_rule_set() -> None:
    """The feature rules are auto-merge's own predicates, not a copy (`assess._BY_CODE`)."""
    by_code = dict(CHECKS)
    for code, test in assess_module._FEATURE_CHECKS:
        assert by_code[code] is test


def test_rule_dataclass_is_frozen() -> None:
    rule = Rule("checks", "pass", "checks", "ADR-1153", "Holds.")
    with pytest.raises(AttributeError):
        rule.outcome = "fail"  # type: ignore[misc]
