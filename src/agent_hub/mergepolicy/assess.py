"""The assessment of one pull request head (ADR-1658 decision 3): pure, no read, no write.

In: the trusted state of the repository (`Inputs.config`, `default_branch`, `guard_removed`), the approval policy
(`Inputs.policy`), the facts the hub built of the head (`agent_hub.automerge.conditions.Facts`, None without fresh
ones, with the reason why in `unread`), the link's conditions and the hub's time. Out: an `contract.Assessment`.

The rules of a stage, in their order:

- `feature`: exactly the conditions of auto-merge (`agent_hub.automerge.conditions.CHECKS`, ADR-695, ADR-1153,
  ADR-1276, ADR-1433) after `not_eligible`, with the same predicates - the hub's existing evaluation, not a second
  one. `not_admin` and `not_eligible` are no rules here but the authorization (`AUTHORIZING`, `_unattended`): a merge
  order of ADR-1433 is `unattended`, and so is the pull request of an admin (`agent_hub.automerge.admins`) in a class of
  ADR-1276, or in any while the hub merges every finished one by itself (`Conditions.self_merge`, switch
  `hub_self_merge`), and so is the pull request of a person whose pull requests the hub merges at once
  (`agent_hub.automerge.owners`, the owner's decision of 2026-12-28), in any class; everything else - every pull request
  of no admin - is `person_order`. `protected_path` holds no such person's pull request (`conditions.owned`).
  With the switch `finding_classes` on (`Inputs.classes`, ADR-2294) the rule `merge_blockers` follows `review2`: no
  review record of Review 1 or Review 2 at the head names an open merge blocker (`engine.HEAD_BLOCKERS`, counted at
  the assessed head; no record of the head is unknown); open to-dos are no condition. Off, the stage is exactly as
  before. Where Review 2 follows the merge (`Conditions.review2_after`, ADR-1153 amendments of 2026-12-24 and
  2026-12-27), `review2` is `not_applicable` while it is missing; once a review of the head names a merge blocker,
  `review2` and `merge_blockers` hold as everywhere.
- `release_staging` and `release_main`: `closed`, `draft`, `fork`, `release_head` (the approval policy's heads of the
  base, `approval-policy.json` `bases.<base>.heads`), `release_reviews` (the policy's `reviews` of the base: `none`
  does not apply, `a38` asks Review 1 and Review 2 clean at the head), `checks` (every check that ran on the head and on
  GitHub's merge commit, and every check the trusted lifecycle requires), `release_gate` (on the head, the release
  gate the organization's setting names for the base (`agent_hub.automerge.mergerules`), and every check its rulesets
  require: `Inputs.release_gate`, kept by the hub's reader, `agent_hub.mergepolicy.inputs`; ADR-1658 D-6 closed by
  ADR-1688), `migrations`,
  `not_mergeable`, `changes_requested`, `merge_method`. The authorization is always `person_order`: the hub merges
  no release pull request by itself, it carries out a merge request under a release grant (ADR-1660). An agent merges
  the one into `staging` that way for its person, and only a person the one into `main` (CONTRIBUTING.md, "Release
  flow"; the policy's `merge: human` of `main`).
- `main_direct`: `closed`, `draft`, `fork`, `checks_without_ci` (no CI is declared: a head on which nothing ran
  passes, a check that ran must pass), `not_mergeable`, `changes_requested`, `pr_text`, `rules_mixed`, `rules_release`,
  `merge_method`; always `person_order`.
- Rules documents (ADR-4767): `rules_mixed` and `rules_release` hold a head of the stages `feature` and `main_direct`,
  whoever authorizes its merge. The release stages ask neither of a release pull request of the release automation
  (`Facts.release_automation`, `agent_hub.automerge.rulesrelease`): it carries what was merged under these rules
  before. Of one that anybody else opened on the same pair they ask both, right before `merge_method`.
- `unknown`: the one rule `stage` fails: the pair of branches is not on the profile's path (`blocked`); it is
  `unknown` when the trusted configuration did not read, so the head waits instead.

Outcomes: a rule whose fact the hub did not report (None) is `unknown`, a rule whose condition is missing `fail`, else
`pass`; `not_applicable` only where the stage asks no such rule. The verdict (contract, "Verdict"): `unknown` without
facts; `blocked` when a failing rule is one of `PERMANENT`; `wait` when another rule fails or is unknown; else `merge`
for `unattended` and `person` for `person_order`.

Fail closed everywhere: an unknown profile, stage, policy or fact never yields `merge`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_hub.automerge.conditions import (
    CHECKS,
    NOT_ADMIN,
    Conditions,
    Facts,
    beside_author,
    classed,
    dispatch_wanted,
    first_missing,
    method_of,
    owned,
    ready_wanted,
    released,
    review2_holds,
)
from agent_hub.automerge.rules.policy import Policy
from agent_hub.mergepolicy.contract import ADR, Assessment, Rule
from agent_hub.mergepolicy.profile import Profile, profile_of, stage_of

RULES = ("release_head", "release_reviews", "release_gate", "checks_without_ci", "stage", "facts", "merge_blockers")
"""The codes of the assessment's own rules (the others are reasons of `agent_hub.automerge.conditions.REASONS`)."""
RELEASE_GATE_STATES = ("success", "none", "pending", "missing", "failure")
"""The state on the head of the release gate the organization's setting names for a base, and of
every check its rulesets require (`Inputs.release_gate`): `success` every one passed, `none` no gate is named and the
rulesets require none, `pending` one still runs, `missing` one has no run or status on the head, or the gate no status,
`failure` one did not pass; None (not read) is `unknown`."""
PERMANENT = frozenset(
    {
        "closed",
        "fork",
        "release_base",
        "base_not_allowed",
        "protected_path",
        "rules_mixed",
        "release_head",
        "stage",
    }
)
"""The rules a head can never meet once they fail: a new head, a person or a change of the trusted state is needed."""
OBSERVATIONS = (
    "guard_divergence",
    "policy_path_conflict",
    "policy_merge_agent",
    "no_required_ci",
)
"""Findings that change no verdict (contract `Assessment.observations`):

- `guard_divergence`: the guard's commit status (a guard workflow pinned at its own revision) and the hub's count of
  the reviews at the head disagree - the status passes while a review is not clean, or fails while both are clean.
- `policy_path_conflict`: the profile's release path names a head the approval policy does not admit for the base
  (a `two_stage` repository's `develop` into `main` against `bases.main.heads`).
- `policy_merge_agent`: the policy names `merge: agent` for a release base; the assessment keeps the stricter rule of
  a person's order.
- `no_required_ci`: a staged profile whose trusted lifecycle names no required workflow."""

FEATURE_FIELDS: Mapping[str, str] = {
    "draft_hold": "draft_hold",
    "guard": "guard",
    "review1": "review1",
    "review2": "review2",
    "checks": "checks",
    "migrations": "migrations",
    "not_mergeable": "mergeable",
    "changes_requested": "changes_requested",
    "pr_text": "wording",
    "merge_criteria": "criteria",
    "protected_path": "protected",
    "rules_mixed": "rules_files",
    "merge_method": "merge_methods",
    "release_base": "head_release",
}
"""The fact of each rule whose absence (None) makes the rule `unknown` rather than `fail`."""

SOURCES: Mapping[str, tuple[str, str, str]] = {
    "closed": ("pull_request", "ADR-695", "The pull request is closed or merged."),
    "waits_for": ("pull_request", "ADR-695", "The hub keeps that the pull request waits for a person."),
    "earlier_open": (
        "pull_request",
        "ADR-695",
        "An earlier pull request the line Merge order names is still open.",
    ),
    "no_change_yet": ("pull_request", "ADR-695", "The head changes no file against its base."),
    "draft": ("pull_request", "ADR-1298", "The pull request is a draft."),
    "fork": ("pull_request", "ADR-695", "The head is a branch of a fork."),
    "release_base": (
        "trusted_config",
        "ADR-695",
        "The base is a release branch, or the head is a branch of the release path.",
    ),
    "base_not_allowed": ("trusted_config", "ADR-695", "The base is not listed in auto_merge.bases."),
    "draft_hold": ("guard", "ADR-1298", "A person holds the pull request as a draft."),
    "guard": ("guard", "ADR-871", "The verdict on A38 of the head does not pass."),
    "review1": ("guard", "ADR-1153", "Review 1 of exactly this head is missing or reports defects."),
    "review2": ("guard", "ADR-1153", "Review 2 of exactly this head is missing or reports defects."),
    "checks": ("checks", "ADR-1153", "A check of the head or of GitHub's merge commit did not run or did not pass."),
    "migrations": ("checks", "ADR-386", "The migration status of the head does not pass."),
    "not_mergeable": ("pull_request", "ADR-695", "GitHub does not report the head as cleanly mergeable."),
    "changes_requested": ("pull_request", "ADR-695", "A current review requests changes."),
    "pr_text": ("pull_request", "ADR-702", "The title or text breaks the repository's pull request text rule."),
    "merge_criteria": ("workgroup", "ADR-695", "The workgroup's merge criteria do not hold."),
    "protected_path": ("trusted_config", "ADR-695", "The head changes a protected path."),
    "rules_mixed": (
        "pull_request",
        "ADR-4767",
        "The head changes rules documents together with other files, or the hub has not read every changed file.",
    ),
    "rules_release": (
        "pull_request",
        "ADR-4767",
        "The head changes rules documents, and no admin of the repository released exactly this head.",
    ),
    "merge_method": ("github_rules", "ADR-1471", "GitHub allows no merge method the hub orders on the base."),
    "approvals": ("link", "ADR-695", "The link asks for more GitHub approvals than the head has."),
    "named_checks": ("link", "ADR-695", "A check the link names did not pass."),
    "quiet_time": ("link", "ADR-695", "The quiet time of the link has not passed since the head's commit."),
    "release_head": (
        "approval_policy",
        "ADR-871",
        "The approval policy does not admit this head branch for the release base.",
    ),
    "release_reviews": ("approval_policy", "ADR-871", "The approval policy asks clean reviews of the head."),
    "release_gate": (
        "trusted_config",
        "ADR-1065",
        "The release gate of the base, or a check its rulesets require, did not pass on the head.",
    ),
    "checks_without_ci": ("checks", ADR, "A check ran on the head and did not pass."),
    "stage": ("trusted_config", ADR, "The pair of branches is on no release path of the repository's profile."),
    "facts": ("hub_facts", "ADR-1316", "The hub has no fresh facts of the head."),
    "merge_blockers": (
        "pull_records",
        "ADR-2294",
        "A review record of Review 1 or Review 2 of this head names an open merge blocker.",
    ),
}
"""Per rule: where its fact comes from, the record that states it and the sentence of a failing rule."""
UNCOUNTED = "The hub has no merge-blocker count for this head."
"""The sentence of `merge_blockers` while its count is unknown (#2383); the unknown rule holds the merge."""

AUTHORIZING = (NOT_ADMIN, "not_eligible")
"""The conditions of auto-merge that are no rule of the head but say whether the hub may merge it unattended
(`_unattended`)."""
_FEATURE_CHECKS = tuple((code, test) for code, test in CHECKS if code not in AUTHORIZING)
_BY_CODE: Mapping[str, Callable[[Facts, Conditions, datetime], bool]] = dict(_FEATURE_CHECKS)
RELEASE_ORDER = (
    "closed",
    "draft",
    "fork",
    "release_head",
    "release_reviews",
    "checks",
    "release_gate",
    "migrations",
    "not_mergeable",
    "changes_requested",
    "merge_method",
)
RULES_DOCUMENTS = ("rules_mixed", "rules_release")
"""The rules a release stage asks besides `RELEASE_ORDER`, before its last one, of a pull request the release automation
did not open (module docstring, "Rules documents")."""
MAIN_DIRECT_ORDER = (
    "closed",
    "draft",
    "fork",
    "checks_without_ci",
    "not_mergeable",
    "changes_requested",
    "pr_text",
    "rules_mixed",
    "rules_release",
    "merge_method",
)


@dataclass(frozen=True)
class Inputs:
    """Everything the assessment of one head reads (module docstring)."""

    repo: str
    number: int
    head_ref: str
    base_ref: str
    default_branch: str
    config: Mapping[str, Any] | None
    """The normalized trusted `.github/pr-guard.json` of the default branch; `{}` without the file, None when it did
    not read."""
    policy: Policy | None
    """The approval policy; None when it does not load."""
    facts: Facts | None
    now: datetime
    conditions: Conditions = field(default_factory=Conditions)
    unread: str | None = None
    """Why there are no facts (`agent_hub.automerge.reads.READ_REASONS`), when `facts` is None."""
    guard_pin: str | None = None
    """The revision the repository's guard workflow pins, for the provenance only."""
    release_gate: str | None = None
    """The state on the head of the release gate of the base, named by the organization's setting, and of every check
    its rulesets require (`RELEASE_GATE_STATES`); None when the hub did not read it."""
    classes: bool = False
    """The switch `finding_classes` of the hub (ADR-2294): on, a feature head also needs `merge_blockers`."""
    open_blockers: int | None = None
    """The merge blockers of the review records of Review 1 and Review 2 at exactly the assessed head, counted in the
    assessment's own statement (`engine.HEAD_BLOCKERS`); None when the hub did not read it or no review record of that
    head exists, both unknown."""
    profile: Profile | None = None
    """The profile the caller judges the head on in place of the one `profile_of` reads from `config`; None (every
    caller but one) reads it as before. Only the hub's own merge outside the core list names one, for a repository
    without a trusted `.github/pr-guard.json` whose review records stand in for the guard
    (`agent_hub.records.outside_merge.stand_in`)."""


def _outcome(code: str, facts: Facts, missing: bool) -> str:
    name = FEATURE_FIELDS.get(code)
    if missing and name is not None and getattr(facts, name) is None:
        return "unknown"
    return "fail" if missing else "pass"


def _rule(code: str, outcome: str, *, explanation: str | None = None) -> Rule:
    source, record, failing = SOURCES[code]
    if explanation is None:
        explanation = failing if outcome in ("fail", "unknown") else "Holds."
        if outcome == "not_applicable":
            explanation = "The stage asks no such rule."
    return Rule(code, outcome, source, record, explanation)


REVIEW2_FOLLOWS = "Review 2 is not there yet: it follows the merge and does not hold it."


def _feature_rules(facts: Facts, conditions: Conditions, now: datetime) -> tuple[Rule, ...]:
    """The rules of the feature stage; a missing Review 2 that follows the merge (`Conditions.review2_after`) is
    `not_applicable`, never a rule that passed. One with a defect fails as everywhere (`review2_holds`)."""
    rules = tuple(_rule(code, _outcome(code, facts, test(facts, conditions, now))) for code, test in _FEATURE_CHECKS)
    if facts.review2 == "clean" or review2_holds(facts.review2, after=conditions.review2_after):
        return rules
    follows = _rule("review2", "not_applicable", explanation=REVIEW2_FOLLOWS)
    return tuple(follows if rule.code == "review2" else rule for rule in rules)


def _open_blockers(inputs: Inputs, facts: Facts) -> int | None:
    """The merge blockers that hold the head: those of every review recorded at it (`Inputs.open_blockers`), also where
    Review 2 follows the merge. There a head without a count of its own but with a clean Review 1 (carried by the
    visual baseline, ADR-1525) has none: no review of exactly the head exists that could name one. The same holds for
    a head whose whole change is result rows of test runs (`Facts.rows_only`, `agent_hub.pulls.result_rows`): it is
    owed no review, so no record of it is no unknown count. A count the hub read always stays as it is."""
    if inputs.open_blockers is not None or facts.review1 != "clean":
        return inputs.open_blockers
    return 0 if inputs.conditions.review2_after is True or facts.rows_only is True else None


def _with_blockers(rules: tuple[Rule, ...], open_blockers: int | None) -> tuple[Rule, ...]:
    """The feature rules with `merge_blockers` right after `review2` (switch `finding_classes`, ADR-2294): it passes
    when no review record of the head names an open merge blocker, fails when one does and is `unknown` when the hub
    did not read the count. The count of open to-dos is no condition."""
    outcome = "unknown" if open_blockers is None else ("fail" if open_blockers > 0 else "pass")
    rule = _rule("merge_blockers", outcome, explanation=UNCOUNTED if outcome == "unknown" else None)
    at = next((index + 1 for index, found in enumerate(rules) if found.code == "review2"), len(rules))
    return (*rules[:at], rule, *rules[at:])


def _policy_base(policy: Policy | None, repo: str, base_ref: str) -> Any:
    if policy is None or not policy.serves(repo):
        return None
    return policy.rule.base(base_ref)


def _policy_word(policy: Policy | None, repo: str, base_ref: str) -> str:
    """The provenance word of the approval policy for the head: `unloaded`, `unserved` (the policy does not serve the
    repository), `no_base_rule` (it serves it but names no rule of the base) or `loaded`."""
    if policy is None:
        return "unloaded"
    if not policy.serves(repo):
        return "unserved"
    return "loaded" if policy.rule.base(base_ref) is not None else "no_base_rule"


POLICY_TEXTS: Mapping[str, str] = {
    "unloaded": "The approval policy does not load.",
    "unserved": "The approval policy does not serve this repository.",
    "no_base_rule": "The approval policy names no rule of this base.",
}
"""Why the policy gives no rule of the base (`_release_reviews`)."""


def _release_head(inputs: Inputs) -> Rule:
    if inputs.policy is None:
        return _rule("release_head", "unknown", explanation="The approval policy does not load.")
    base = _policy_base(inputs.policy, inputs.repo, inputs.base_ref)
    if base is None or base.heads is None or inputs.head_ref not in base.heads:
        return _rule("release_head", "fail")
    return _rule("release_head", "pass")


def _release_reviews(inputs: Inputs, facts: Facts) -> Rule:
    base = _policy_base(inputs.policy, inputs.repo, inputs.base_ref)
    if base is None:
        word = _policy_word(inputs.policy, inputs.repo, inputs.base_ref)
        return _rule("release_reviews", "unknown", explanation=POLICY_TEXTS[word])
    if base.reviews == "none":
        return _rule("release_reviews", "not_applicable")
    clean = facts.review1 == "clean" and facts.review2 == "clean"
    if clean:
        return _rule("release_reviews", "pass")
    return _rule("release_reviews", "unknown" if facts.review1 is None else "fail")


def branch_rules(inputs: Inputs) -> tuple[Rule, ...]:
    """The rules of a release that the names of the two branches and the hub's own approval policy answer without any
    facts of the head: whether the policy admits the head branch for the base, and that the base asks for no reviews
    where it asks for none. Only for a base the policy names; which bases a repository allows for its other pull
    requests stands in its trusted configuration, which comes with the facts. Shown only
    (`agent_hub.evaluation.decide.view_of`), never a part of a verdict."""
    base = _policy_base(inputs.policy, inputs.repo, inputs.base_ref)
    if base is None or base.heads is None:
        return ()
    if base.reviews == "none":
        return (_release_head(inputs), _rule("release_reviews", "not_applicable"))
    return (_release_head(inputs),)


UNREAD_GATE = "The hub did not read the release gate of the base or the checks its rulesets require."


def _release_gate(inputs: Inputs) -> Rule:
    """The release gate of the base and the checks its rulesets require (`RELEASE_GATE_STATES`): `none` (no gate
    declared or named by the organization's setting, none required) asks nothing, `success` passes, a state the
    hub did not read or does not know is `unknown`, every other one fails."""
    state = inputs.release_gate
    if state == "none":
        return _rule("release_gate", "not_applicable")
    if state == "success":
        return _rule("release_gate", "pass")
    if state in ("pending", "missing", "failure"):
        return _rule("release_gate", "fail")
    return _rule("release_gate", "unknown", explanation=UNREAD_GATE)


def _release_rules(inputs: Inputs, facts: Facts) -> tuple[Rule, ...]:
    rules: list[Rule] = []
    asked = () if facts.release_automation is True else RULES_DOCUMENTS
    for code in (*RELEASE_ORDER[:-1], *asked, RELEASE_ORDER[-1]):
        if code == "release_head":
            rules.append(_release_head(inputs))
        elif code == "release_reviews":
            rules.append(_release_reviews(inputs, facts))
        elif code == "release_gate":
            rules.append(_release_gate(inputs))
        else:
            rules.append(_rule(code, _outcome(code, facts, _BY_CODE[code](facts, inputs.conditions, inputs.now))))
    return tuple(rules)


def _main_direct_rules(inputs: Inputs, facts: Facts) -> tuple[Rule, ...]:
    rules: list[Rule] = []
    for code in MAIN_DIRECT_ORDER:
        if code == "checks_without_ci":
            rules.append(_rule(code, "pass" if facts.checks in ("success", "none") else "fail"))
        else:
            rules.append(_rule(code, _outcome(code, facts, _BY_CODE[code](facts, inputs.conditions, inputs.now))))
    return tuple(rules)


def _first(rules: tuple[Rule, ...]) -> Rule | None:
    return next((rule for rule in rules if rule.outcome in ("fail", "unknown")), None)


def _verdict(rules: tuple[Rule, ...], authorization: str) -> str:
    failing = [rule for rule in rules if rule.outcome in ("fail", "unknown")]
    if any(rule.code in PERMANENT and rule.outcome == "fail" for rule in failing):
        return "blocked"
    if failing:
        return "wait"
    return "merge" if authorization == "unattended" else "person"


def _observations(inputs: Inputs, profile: Profile, stage: str, facts: Facts | None) -> tuple[str, ...]:
    found: list[str] = []
    if facts is not None and profile.guard_source == "status" and stage == "feature":
        reviews_clean = facts.review1 == "clean" and facts.review2 == "clean"
        if (facts.guard == "success" and not reviews_clean) or (facts.guard == "failure" and reviews_clean):
            found.append("guard_divergence")
    if stage in ("release_staging", "release_main"):
        base = _policy_base(inputs.policy, inputs.repo, inputs.base_ref)
        if base is not None and base.heads is not None and inputs.head_ref not in base.heads:
            found.append("policy_path_conflict")
        if base is not None and base.merge == "agent":
            found.append("policy_merge_agent")
    if profile.kind in ("three_stage", "two_stage") and not profile.ci_required:
        found.append("no_required_ci")
    return tuple(found)


EXPLANATIONS: Mapping[str, str] = {
    "merge": "Every rule of the stage holds and the policy lets the hub merge this head unattended.",
    "person": "Every rule of the stage holds; the hub merges this head once a person orders it through the Agent.",
    "wait": "The head waits for {code}: {text}",
    "blocked": "The head can never merge as it is: {code}: {text}",
    "unknown": "The hub has no fresh facts of the head ({code}); nothing is merged.",
}


def _unattended(facts: Facts, conditions: Conditions) -> bool:
    """The hub may merge the head without a person (module docstring): an admin's merge order covers it, it comes from
    a person whose pull requests the hub merges at once (`agent_hub.automerge.owners`, `conditions.owned`), an admin of
    the repository released its rules documents at this head (`agent_hub.automerge.rulesrelease`,
    `conditions.released`), or it comes from an admin (`agent_hub.automerge.admins`) and is in a class or needs none
    (`Conditions.self_merge`)."""
    if conditions.merge_order is True or owned(facts) or released(facts):
        return True
    return facts.from_admin is True and (conditions.self_merge is True or classed(facts))


def _provenance(inputs: Inputs, profile: Profile, facts: Facts | None) -> dict[str, Any]:
    base = _policy_base(inputs.policy, inputs.repo, inputs.base_ref)
    return {
        "profile_reason": profile.reason,
        "default_branch": profile.default_branch,
        "config": "absent" if inputs.config == {} else ("unreadable" if inputs.config is None else "trusted"),
        "guard_source": profile.guard_source,
        "guard_pin": inputs.guard_pin,
        "policy": _policy_word(inputs.policy, inputs.repo, inputs.base_ref),
        "policy_merge": None if base is None else base.merge,
        "facts_key": None if facts is None else facts.facts_key,
        "facts_guard_source": None if facts is None else facts.guard_source,
        "merge_order": inputs.conditions.merge_order is True,
        "from_admin": facts is not None and facts.from_admin is True,
        "from_owner": facts is not None and owned(facts),
        "change_class": None if facts is None else facts.change_class,
        "merge_method": None if facts is None else method_of(facts),
    }


def assess(inputs: Inputs) -> Assessment:
    """The assessment of the head (module docstring)."""
    profile = inputs.profile
    if profile is None:
        profile = profile_of(inputs.config, inputs.default_branch, guard_removed=_guard_removed(inputs))
    facts = inputs.facts
    same_repo = facts is None or facts.fork is False
    stage = stage_of(profile, inputs.head_ref, inputs.base_ref, same_repo=same_repo)
    authorization = "person_order"
    ready = dispatch = False
    if facts is None:
        code = inputs.unread or "not_read_yet"
        rules: tuple[Rule, ...] = (_rule("facts", "unknown", explanation=f"No fresh facts of the head: {code}."),)
        verdict = "unknown"
    elif stage == "feature":
        rules = _feature_rules(facts, inputs.conditions, inputs.now)
        if inputs.classes:
            rules = _with_blockers(rules, _open_blockers(inputs, facts))
        if _unattended(facts, inputs.conditions):
            authorization = "unattended"
        verdict = _verdict(rules, authorization)
        legacy = first_missing(facts, inputs.conditions, inputs.now, enabled=True, account=True)
        ready = ready_wanted(facts, inputs.conditions, inputs.now, legacy)
        dispatch = dispatch_wanted(facts, beside_author(facts, inputs.conditions, inputs.now, legacy))
    elif stage in ("release_staging", "release_main"):
        rules = _release_rules(inputs, facts)
        verdict = _verdict(rules, authorization)
    elif stage == "main_direct":
        rules = _main_direct_rules(inputs, facts)
        verdict = _verdict(rules, authorization)
    else:
        # a trusted configuration that did not read is a fact that did not read: `unknown`, the head waits; every other
        # pair off the profile's path can never merge as it is
        outcome = "unknown" if inputs.config is None else "fail"
        text = f"{inputs.head_ref} into {inputs.base_ref}: {profile.reason}."
        rules = (_rule("stage", outcome, explanation=text),)
        verdict = _verdict(rules, authorization)
    first = _first(rules)
    # `merge` and `person` have no failing rule; every other verdict has one (`_verdict`, the facts and stage rules);
    # a `blocked` head is explained by the first rule it can never meet, which may come after a rule it still can
    named = next((rule for rule in rules if rule.code in PERMANENT and rule.outcome == "fail"), first)
    explanation = (
        EXPLANATIONS[verdict]
        if named is None
        else EXPLANATIONS[verdict].format(code=named.code, text=named.explanation)
    )
    return Assessment(
        repo=inputs.repo,
        number=inputs.number,
        head_sha=None if facts is None else facts.head_sha,
        base_ref=inputs.base_ref,
        head_ref=inputs.head_ref,
        profile=profile.kind,
        stage=stage,
        verdict=verdict,
        authorization=authorization,
        first_failing=None if first is None else first.code,
        ready=ready,
        dispatch=dispatch,
        rules=rules,
        explanation=explanation,
        provenance=_provenance(inputs, profile, facts),
        observations=_observations(inputs, profile, stage, facts),
    )


def _guard_removed(inputs: Inputs) -> bool:
    return inputs.policy is not None and inputs.policy.guard_removed(inputs.repo)
