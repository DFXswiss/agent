"""Every condition of the hub's merge of one pull request as a tree (contracts/changes/HUB-MERGE-REQUESTS.md, "The tree
of the merge conditions"): pure, no read, no write. `agent_hub.merging.conditions` reads what it needs.

Three levels at most and at most `WIDTH` entries per level. The first level is the points of the stage: a feature branch
into `develop`, a release into `staging` or `main`, or a direct change of `main`. A point is one condition or a group.

Nothing is judged here a second time:

- A rule of the assessment (`agent_hub.mergepolicy.assess`) has the outcome the stored decision keeps
  (`hub.core_pull_decision.rules`, written by `agent_hub.evaluation.decide` with `stored`): `pass` is met, `fail` open,
  `unknown` unknown and `not_applicable` not needed. Rules of another commit or another base than the current one count
  for nothing, and neither do their stage and their blockers (`Tree.current`).
- The outcomes come from the one view the background stored with that decision (`Source.shown_rules`, `view`): those of
  fresh facts, or, while the hub reads the facts again, those of the newest facts of exactly this head, already stored
  as running where they held (`refreshed`). The view also holds the time of these facts, the flag that they are read
  again, the checks the passed rule excused (`excused`), the number of approvals, the entries of Review 1, Review 2 and
  the reviews of a release with the time their rows were read (`reviewed`) and, with the flag, the entries of the
  workgroup's green checks and approvals. The request only reads these (KONZEPT E-101): it compares no age or time for
  them, gives an outcome its state by a fixed table (`OUTCOMES`) and finds an excused check by its kind, ID, status and
  conclusion. Without a view of this head it takes the decision's own rules where that judged fresh facts, excuses no
  check and knows no approvals of a link. What the hub never read of the head is unknown and says so (`never_read`).
- What the hub's own rows hold (open, draft, conflict, merge blockers, checks) comes from them as they are at the
  request, whatever the view says. A passed rule on the checks or the conflict is no longer met once the pull request
  changed after the decision (`Source.outdated`, `Tree.awaited`).
- The request puts these together: the groups with how many entries hold, the order and the figures of the checks, the
  time a check runs, why a required check did not start, the minutes left of a quiet time, a link's approvals against
  its setting of now, what a person's merge order lifts, the point of the hub itself, and the stage by the base alone
  while neither the view nor the decision names one (`guessed`).
- The workgroup's own constraints are judged by the executor's check itself (`constraints.kept_states`,
  `constraints.fact_states`), the extra conditions of a link by auto-merge's own predicates (`conditions.CHECKS`).
- The single checks and the merge blockers of a review are the rows the hub keeps; the rule of the decision stands
  beside them as an entry of its own, so a group is never met while the decision's rule is not.

One entry is no condition: `driver` says what the hub does or waits for to bring the pull request to its merge, and
needs nothing once every other entry holds (`Tree.driver`).

A group is met only when every entry below it is met or not needed. `PLACES` names the entry of every code the
assessment, auto-merge, the kept constraints and the executor know; `tests/platform/hub/mergepolicy/test_tree.py` fails
when a code has no place or its entry is missing in a tree.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

from agent_hub.automerge import check_details
from agent_hub.automerge.conditions import (
    CHECKS,
    METHODS,
    NOT_ADMIN,
    Conditions,
    Facts,
    class_reason,
    classed,
    method_of,
    owned,
    released,
)
from agent_hub.automerge.rules import checks as check_rules
from agent_hub.automerge.rules.paths import RULES_ONLY
from agent_hub.mergepolicy import constraints
from agent_hub.mergepolicy import kept as kept_words
from agent_hub.mergepolicy.assess import AUTHORIZING, MAIN_DIRECT_ORDER, RELEASE_ORDER, Inputs
from agent_hub.mergepolicy.contract import Assessment, Rule

WIDTH = 10
"""The most entries of one level."""
MET, OPEN, RUNNING, UNKNOWN, NOT_NEEDED = "met", "open", "running", "unknown", "not_needed"
STATES = (MET, OPEN, RUNNING, UNKNOWN, NOT_NEEDED)
DONE = frozenset({MET, NOT_NEEDED})
"""The states that count as fulfilled."""
FEATURE, STAGING, MAIN, DIRECT = "feature", "release_staging", "release_main", "main_direct"
FEATURE_RULES = (*(code for code, _test in CHECKS if code not in AUTHORIZING), "merge_blockers")
STAGE_RULES: Mapping[str, tuple[str, ...]] = {
    FEATURE: FEATURE_RULES,
    STAGING: RELEASE_ORDER,
    MAIN: RELEASE_ORDER,
    DIRECT: MAIN_DIRECT_ORDER,
}
"""The rules the assessment asks in each stage."""

PLACES: Mapping[str, str] = {
    # the pull request itself
    "closed": "open",
    "not_open": "open",
    "waits_for": "no_person_wait",
    "earlier_open": "earlier_done",
    "no_change_yet": "has_change",
    "draft": "no_draft",
    "draft_hold": "no_hold",
    "fork": "own_branch",
    "release_base": "no_release",
    "base_not_allowed": "base_allowed",
    "base_mismatch": "same_commit",
    "stage": "path",
    "release_head": "release_head",
    "not_mergeable": "no_conflict",
    "merge_method": "method",
    "pr_text": "text",
    # the reviews
    "review1": "review1_given",
    "review2": "review2_given",
    "merge_blockers": "review1_blockers",
    "guard": "verdict",
    "changes_requested": "no_changes_requested",
    "release_reviews": "release_reviews",
    # the checks and the changed files
    "checks": "all_checks",
    "checks_without_ci": "all_checks",
    "release_gate": "release_gate",
    "migrations": "migrations",
    "protected_path": "protected_paths",
    "rules_mixed": "rules_alone",
    "rules_release": "rules_released",
    "files_unread": "rules_alone",
    "not_eligible": "change_class",
    NOT_ADMIN: "by_admin",
    # the workgroup
    "merge_criteria": "criteria_kept",
    **dict.fromkeys(kept_words.BLOCKERS.values(), "criteria_kept"),
    "constraints_unjudged": "criteria_kept",
    "branch_protected": "base_free",
    "merge_verdicts_unread": "verdicts",
    "separate_duties_unread": "duties",
    "facts_unread": "green_checks",
    "checks_not_green": "green_checks",
    "approvals_missing": "github_approvals",
    "workgroup_off": "switch",
    "switch_off": "switch",
    "no_merge_account": "account",
    "opt_out": "not_set_off",
    "approvals": "extra_approvals",
    "named_checks": "extra_checks",
    "quiet_time": "extra_quiet",
    # the hub
    "frozen": "no_freeze",
    "facts": "fresh_facts",
    "facts_pending": "fresh_facts",
    "read_throttled": "fresh_facts",
    "read_failed": "fresh_facts",
    "not_tied": "fresh_facts",
    "not_core": "fresh_facts",
    "not_read_yet": "fresh_facts",
    "unread": "fresh_facts",
    "stale_head": "same_commit",
    "pull_unknown": "same_commit",
    "policy_changed": "same_policy",
    "assessment_unavailable": "assessor",
    "assessment_failed": "assessor",
    "decision_contradictory": "assessor",
    "executor_unavailable": "assessor",
    "out_of_scope": "assessor",
    "merge_request_running": "base_idle",
    "no_grant": "last_attempt",
    "rights_lost": "last_attempt",
    "grant_revoked": "last_attempt",
    "order_ended": "last_attempt",
    "task_closed": "last_attempt",
    "link_conditions": "last_attempt",
    "link_opened": "last_attempt",  # an owner's merge a link that is open again takes over (ADR-695)
    "owner_changed": "same_policy",  # a merge owner's exemption that no longer holds: assessed again (ADR-695)
    "review_rule_changed": "same_policy",  # Review 2 no longer follows the merge: assessed again (ADR-1153)
    "github_refused": "last_attempt",
    "workflows_permission_missing": "last_attempt",  # ADR-1759 section 3: GitHub's refusal of a workflow change
    # a refusal that may hide a merge waits for the hub's own facts (`merging.executor.UNCONFIRMED`, KONZEPT E-93); it
    # ends `failed` with `merge_unconfirmed` when the reader shows a merge the mirror holds no commit of
    "merge_unconfirmed": "last_attempt",
    "merge_unconfirmed_workflows": "last_attempt",
    "not_found": "last_attempt",
    "attempts_exhausted": "last_attempt",
    "unclear": "last_attempt",  # GitHub gave the merge no clear answer (`merging.executor.UNCLEAR`)
    "cancelled": "last_attempt",
    "superseded": "last_attempt",  # ended for the merge a person asked for (`merging.requests.SUPERSEDED`)
    "refused": "last_attempt",
    "outdated": "last_attempt",
    "stopped": "last_attempt",
    # the hub takes the base in before the merge (ADR-1660 section 4): it runs while the request waits, then opens
    **dict.fromkeys(("base_taking", "base_place", "base_session", "base_unread", "base_unconfirmed"), "last_attempt"),
    **dict.fromkeys(("base_rounds", "base_unwritable", "base_unverified", "base_refused"), "last_attempt"),
    **dict.fromkeys(("base_unknown", "base_occupied", "base_unsent", "base_lost"), "last_attempt"),
    # the light checks of the merge result (`merging.mergecheck`): the wait and its red end
    **dict.fromkeys(("merge_check", "merge_check_red"), "last_attempt"),
    # the GitHub approval of a release (ADR-1821 section 7): `last_attempt` runs while the request waits for it
    "github_approval_pending": "last_attempt",
    "review_not_connected": "last_attempt",
    "review_no_access": "last_attempt",
    "review_refused": "last_attempt",
    "review_stale": "last_attempt",
    "review_invalid": "last_attempt",
    "review_unreachable": "last_attempt",
    "review_facts_missing": "last_attempt",
    "review_unanswered": "last_attempt",
    # the merge of a release through the person's own account (ADR-3726, `personacts.outcomes.REFUSALS`)
    "act_not_connected": "last_attempt",
    "act_no_access": "last_attempt",
    "act_refused": "last_attempt",
    "act_stale": "last_attempt",
    "act_invalid": "last_attempt",
    "act_unclear": "last_attempt",
    "act_unanswered": "last_attempt",
    "act_unconfirmed": "last_attempt",
    # why a release was refused beside open checks (ADR-1821 section 12): each names the reason of a rule that fails,
    # so its place is the entry of that rule - the checks an exception was for, or GitHub's word on the merge
    "exception_mismatch": "all_checks",
    "exception_not_admin": "all_checks",
    "github_rules_unread": "all_checks",
    "github_requires_checks": "all_checks",
    "github_unclear": "no_conflict",
    "github_blocked": "no_conflict",
    "github_behind": "no_conflict",
    "review_missing": "no_conflict",
}
"""The entry (`Node.kind`) of every code that can hold a merge (module docstring)."""
ATTEMPT_REASONS = frozenset(
    {
        "no_grant",
        "rights_lost",
        "grant_revoked",
        "order_ended",
        "task_closed",
        "github_refused",
        "workflows_permission_missing",
        "merge_unconfirmed",
        "not_found",
        "attempts_exhausted",
        "unclear",
        "read_failed",
        "cancelled",
        "superseded",
        "review_not_connected",
        "review_no_access",
        "review_refused",
        "review_stale",
        "review_invalid",
        "review_unreachable",
        "review_facts_missing",
        "review_unanswered",
        "act_not_connected",
        "act_no_access",
        "act_refused",
        "act_stale",
        "act_invalid",
        "act_unclear",
        "act_unanswered",
        "act_unconfirmed",
        "base_rounds",
        "base_unwritable",
        "base_unverified",
        "base_refused",
        "base_unknown",
        "base_occupied",
        "base_unsent",
        "base_lost",
        "merge_check_red",
    }
)
"""The reasons of an ended merge request that say something no other entry says (`link_conditions` is none of them: it
holds no merge of auto-merge, and the entries of the extra conditions say which one of the workgroup's own links does
not hold)."""
RULE_REASON = "rule_"
"""The prefix of the reason that names a protection rule the hub does not know (`automerge.release_hold.RULE`)."""
WAIT_REASONS = frozenset(
    {
        "github_approval_pending",
        "merge_unconfirmed",
        "merge_unconfirmed_workflows",
        "base_taking",
        "base_place",
        "base_session",
        "base_unread",
        "base_unconfirmed",
        "merge_check",
    }
)
"""The reasons a queued merge request waits for that no other entry says."""
RELEASE_WAIT_REASONS = frozenset({"facts_pending"})
"""The reasons only a queued release waits for that no other entry says: `fresh_facts` is of the facts of the head,
never of those of the release itself (ADR-1821 section 5)."""
GROUPS = frozenset(
    {
        "ready",
        "target",
        "conflict",
        "review1",
        "review2",
        "reviews",
        "checks",
        "checks_open",
        "checks_running",
        "checks_passed",
        "checks_skipped",
        "files",
        "workgroup",
        "criteria",
        "extra",
        "hub",
        "more",
    }
)
"""The kinds that only gather entries; every other kind asks for something of its own."""


@dataclass(frozen=True)
class Node:
    """One entry of the tree. `kind` names its words in the client, `key` its place in the address."""

    kind: str
    state: str
    found: str
    """The code of what was found (`FOUND`)."""
    key: str = ""
    values: Mapping[str, str | int] = field(default_factory=dict)
    name: str | None = None
    """A name of its own (a check), else None."""
    read_at: datetime | None = None
    link: Mapping[str, str | int] | None = None
    children: tuple[Node, ...] = ()
    refreshing: bool = False
    """What it says is of facts the hub reads again now, as the stored view says (`Tree.refreshing`); never of a group,
    whose own flag would have to be worked out in the request."""


@dataclass(frozen=True)
class Check:
    """One check run or status of the head or of GitHub's merge commit as `hub.core_check` keeps it."""

    kind: str
    name: str
    workflow: str
    status: str
    conclusion: str | None
    github_id: int
    read_at: datetime
    started_at: datetime | None = None
    usual_seconds: float | None = None
    """How long the last successful runs of this check took, their median; None for one that does not run or a first
    run."""


@dataclass(frozen=True)
class Details:
    """What the hub keeps of the checks of the current head beside their rows (`agent_hub.automerge.check_details`)."""

    not_started: tuple[tuple[str, bool], ...] = ()
    """The required checks without a run, and whether a run of their workflow is going."""
    helpers: frozenset[str] = frozenset()
    time_limit: frozenset[int] = frozenset()
    ignores: tuple[tuple[str, str], ...] = ()
    """The rows of the list of test runs the pull request ignores and may not, each with the reason (ADR-3374)."""


@dataclass(frozen=True)
class Review:
    """The review record of one run at the head, with the harm of each of its merge blockers by position."""

    run: int
    blockers: int
    at: datetime
    harms: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class Attempt:
    """The newest merge request of the pull request."""

    head_sha: str
    origin: str
    state: str
    reason: str | None
    at: datetime


@dataclass(frozen=True)
class Driver:
    """What the hub does now to bring the pull request to its merge: the state of the coordinator that leads it at the
    current head (`agent_hub.coordinator.machine.State`)."""

    job: str | None = None
    """The kind of the job the session has or gets next (`machine.Order.kind`)."""
    reason: str | None = None
    """Why it waits (`machine.State.wait_reason`)."""
    late: str | None = None
    """Why its review job or its light checks start late, an error of the hub (`machine.State.late`)."""


@dataclass(frozen=True)
class Source:
    """What the hub keeps of one pull request and its workgroup (`agent_hub.merging.conditions`)."""

    head_sha: str
    base: str
    state: str
    mergeable: str | None
    """GitHub's answer on a conflict of this head with the base as it is now; None while the hub has none: after a move
    of the head or of the base until GitHub answered again."""
    now: datetime
    pull_read_at: datetime
    rules: Mapping[str, Any] | None = None
    """`hub.core_pull_decision.rules`, whatever commit it judged."""
    decided_head: str | None = None
    decision_blockers: tuple[str, ...] = ()
    policy_current: bool = False
    outdated: bool = False
    """The pull request or a check of its head or of GitHub's merge commit changed after the stored decision read them.
    What it says of the checks and of the conflict may be old, so no entry that rests on them is met by it alone until
    the hub decided again (`Tree.awaited`)."""
    shown_rules: Mapping[str, Any] | None = None
    """`hub.core_pull_decision.shown_rules`: the view the background stored (`view`, `refreshed`), whatever head and
    base it is of."""
    shown_at: datetime | None = None
    """When the facts behind `shown_rules` were built."""
    reviews_at: datetime | None = None
    """When the background read the rows behind the entries of the reviews in `shown_rules` (`reviewed`)."""
    draft: bool = False
    executor_ready: bool = True
    """The hub can hand a merge of the organization to its executor now (`agent_hub.merging.policy`)."""
    facts_at: datetime | None = None
    assessed_at: datetime | None = None
    checks_read: bool = False
    checks: tuple[Check, ...] = ()
    details: Details | None = None
    """None while the kept facts are those of another head or of a build without them."""
    start: str | None = None
    """The outcome of the hub's newest start of the light checks of the head (`hub.core_pull_intent_run.outcome`),
    `recorded` for one that has not run; None without a start."""
    reviews: tuple[Review, ...] = ()
    kept: tuple[tuple[str, bool | None], ...] = ()
    """`constraints.kept_states` of the workgroup."""
    kept_state: str = kept_words.CURRENT
    """What the hub keeps for the workgroup's newest settings event (`agent_hub.mergepolicy.kept`)."""
    facts: tuple[tuple[str, bool | None], ...] = ()
    """`constraints.fact_states` of the head."""
    green_asked: bool = False
    approvals_asked: int | None = 0
    """The approvals the workgroup asks for; None while the hub does not know."""
    approvals: int | None = None
    """The approvals the kept facts of exactly this head count now, the figure beside the executor's own check of the
    workgroup's constraint (`facts`); None while they say none. A link's condition reads those of the view."""
    head_at: datetime | None = None
    named_state: str = "none"
    conditions: Conditions = field(default_factory=Conditions)
    switch_on: bool = True
    account: bool = False
    set_off: bool = False
    ordered: bool = False
    """A person's merge order covers the pull request."""
    frozen: bool = False
    base_busy: bool = False
    attempt: Attempt | None = None
    driver: Driver | None = None
    """None while the hub does not lead the pull request at its current head for a task of the workgroup."""


# ---------------------------------------------------------------------------------------------- the stored outcomes


def _word(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _guard_word(facts: Facts) -> str:
    return "by_reviews" if facts.guard == "missing" and facts.guard_source == "approval" else facts.guard


def _migration_word(facts: Facts) -> str:
    untouched = facts.migrations == "undeclared" or (facts.migrations == "missing" and facts.migration_files is False)
    return "untouched" if untouched else facts.migrations


def _rules_word(facts: Facts) -> str | None:
    return None if facts.rules_files == RULES_ONLY else "untouched"


WORDS: Mapping[str, Callable[[Facts], str | None]] = {
    "review1": lambda facts: facts.review1,
    "review2": lambda facts: facts.review2,
    "guard": _guard_word,
    "checks": lambda facts: facts.checks,
    "checks_without_ci": lambda facts: facts.checks,
    "migrations": _migration_word,
    "merge_method": method_of,
    "rules_release": _rules_word,
}
"""The state word of the fact behind a rule, kept with its outcome."""
HOLD = "hold"
"""The key beside the stored rules of a decision that holds its head: the condition that does (`held`)."""
BY_OWNER = "by_owner"
"""The word kept with `not_admin` and `protected_path` of a pull request of a person whose pull requests the hub merges
at once (`agent_hub.automerge.owners`): the entry shows `from_owner`, not a free path or an admin."""
BY_RELEASE = "by_release"
"""The word kept with `not_admin` of nobody's pull request whose rules documents an admin of the repository released at
this head (`agent_hub.automerge.rulesrelease`): the entry shows `rules_released`, not an admin."""


def stored(
    found: Assessment, inputs: Inputs, head_sha: str, base: str, release: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The rules of an assessment as `hub.core_pull_decision.rules` keeps them, with the head and the base they judged:
    codes and words only (E-67). Where Review 2 follows the merge while an admin's `release` stands
    (`agent_hub.automerge.mergereleases.shown`), its level, the ID of its person and its time are kept as `release`, so
    the entry names the release the decision was taken with, never one that came later."""
    facts = inputs.facts
    rules: list[list[str | None]] = []
    for rule in found.rules:
        read = WORDS.get(rule.code)
        word = None if facts is None or read is None else _word(read(facts))
        if rule.code == "facts":
            word = inputs.unread or "not_read_yet"
        elif rule.code == "release_gate":
            word = inputs.release_gate
        if rule.code == "protected_path" and facts is not None and owned(facts) and facts.protected is not False:
            word = BY_OWNER  # a protected path holds no owner's pull request (`conditions.owned`)
        rules.append([rule.code, rule.outcome, word])
    if found.stage == FEATURE and facts is not None:
        # the class is the authorization of the feature stage, not one of its rules (`assess`); while the hub merges
        # every finished pull request by itself it holds nothing (`Conditions.self_merge`), nor for an owner's or a
        # released change of rules documents
        holds = classed(facts)
        word = facts.change_class if holds else class_reason(facts)
        free = inputs.conditions.self_merge is True or owned(facts) or released(facts)
        rules.append(["not_eligible", "pass" if holds else "not_applicable" if free else "fail", word])
        # whose pull request it is authorizes the merge as the class does (`assess.AUTHORIZING`)
        if owned(facts):
            rules.append([NOT_ADMIN, "pass", BY_OWNER])
        elif released(facts) and facts.from_admin is not True:
            rules.append([NOT_ADMIN, "pass", BY_RELEASE])
        else:
            rules.append([NOT_ADMIN, "pass" if facts.from_admin is True else "fail", None])
    kept = {"head": head_sha, "base": base, "stage": found.stage, "authorization": found.authorization, "rules": rules}
    follows = any(rule[:2] == ["review2", "not_applicable"] for rule in rules)
    return {**kept, "release": dict(release)} if release is not None and follows else kept


HELD, UNASKED = "held", "unasked"
"""The outcomes `pass` and `not_applicable` in a view whose facts the hub reads again (`refreshed`)."""
OUTCOMES: Mapping[str, str] = {
    "pass": MET,
    "fail": OPEN,
    "unknown": UNKNOWN,
    "not_applicable": NOT_NEEDED,
    HELD: RUNNING,
    UNASKED: RUNNING,
}
HOLDING = frozenset({"pass", "not_applicable", HELD, UNASKED})
"""The outcomes whose finding is that the rule holds or asks nothing."""
NOT_ASKED = frozenset({"not_applicable", UNASKED})
STILL_RUNNING = frozenset({"pending"})
"""The words of a failing rule whose fact is still on its way."""
BEFORE = "before_refresh"
"""The key of the view as it was before the hub read its facts again (`refreshed`)."""
BEFORE_FORMER = "ended"
"""The name of `BEFORE` in the views #4580 stored; read, and never written new."""
Excused = Mapping[tuple[str, int, str, str | None], tuple[str, str]]
"""The stored outcome and finding of each check a passed rule excused (`excused`), by the check's kind, GitHub ID,
status and conclusion."""


# ---------------------------------------------------------------------------------------------- the stored view


def shown(rules: Mapping[str, Any], facts: Facts) -> dict[str, Any]:
    """The outcomes `rules` (`stored`) with what else the page shows of the facts behind them: how many approvals they
    count, None while they do not say it."""
    count = facts.approvals
    return {**rules, "approvals": count if type(count) is int else None}


def checks_rule(stage: object) -> str:
    """The rule of all checks in `stage`."""
    return "checks_without_ci" if stage == DIRECT else "checks"


def excuses(rules: Mapping[str, Any]) -> bool:
    """The rule of all checks passed, so it excused every check that did not succeed."""
    return _outcomes(rules).get(checks_rule(rules.get("stage")), ("", None))[0] == "pass"


def excused(rules: Mapping[str, Any], found: Sequence[Check]) -> list[list[Any]]:
    """The checks among `found`, those the outcomes `rules` were judged with, that did not succeed and that the passed
    rule of all checks excused: `[kind, github_id, status, conclusion, outcome, finding]` of each. The page finds a
    check by its first four, so one that changed since is no longer excused."""
    kept: list[list[Any]] = []
    for check in found if excuses(rules) else ():
        state, word = _check_state(check, passed=True)
        if state != MET and check.name not in check_rules.HUB_STATUSES:
            kept.append([check.kind, check.github_id, check.status, check.conclusion, "not_applicable", word])
    return kept


def view(rules: Mapping[str, Any], base: str, excused: Sequence[Sequence[Any]] = ()) -> dict[str, Any]:
    """The view of outcomes (`stored`, `shown`) the page may show as they are, as `hub.core_pull_decision.shown_rules`
    keeps it: with the base they were judged for, the checks they excused (`excused`) and `refreshing` false. Only the
    background makes one (`agent_hub.evaluation.decide`)."""
    return {**rules, "base": base, "excused": [list(one) for one in excused], "refreshing": False}


def of_branches(rules: Sequence[Rule], head_sha: str) -> dict[str, Any]:
    """The outcomes the branches of a head alone answer (`assess.branch_rules`) in the form of `stored`, for a head the
    hub keeps no facts of: without a stage, which the trusted configuration of the repository says."""
    named = [[rule.code, rule.outcome, None] for rule in rules]
    return {"head": head_sha, "stage": None, "authorization": None, "rules": named}


def refreshed(shown: Mapping[str, Any]) -> dict[str, Any]:
    """The view `shown` while the hub reads its facts again: what held is stored as running (`HELD`, `UNASKED`), so no
    outdated value is ever shown as met, and `BEFORE` keeps the view as it was before that, which a pull request that is
    not open shows. The conflict is left out: the row of the pull request holds GitHub's own answer on it.

    With it stand the entries of the workgroup's two constraints on the facts, which the executor's check judges on
    fresh facts alone: the green checks with the outcome of the rule of all checks, and the approvals as `HELD` when the
    facts counted them. A check only the passed rule excused is stored as running (`UNASKED`), a skipped one stays. The
    entries of the reviews stay as they are: they come from the hub's own rows and not from the facts (`reviewed`)."""
    if shown["refreshing"]:
        return dict(shown)
    held = {"pass": HELD, "not_applicable": UNASKED}
    rules = [
        [code, held.get(outcome, outcome), word] for code, outcome, word in shown["rules"] if code != "not_mergeable"
    ]
    if shown["stage"] in STAGE_RULES and "stage" not in _outcomes(shown):
        rules.append(["stage", HELD, None])
    outcome, word = _outcomes({"rules": rules}).get(checks_rule(shown["stage"]), ("unknown", None))
    if outcome != "unknown":
        rules.append([constraints.NOT_GREEN, outcome, word])
    if shown.get("approvals") is not None:
        rules.append([constraints.APPROVALS, HELD, None])
    checks = [
        [*one[:4], UNASKED if one[5] == "check_ignored" else one[4], one[5]] for one in shown.get("excused", ())
    ]  # fmt: skip
    return {**shown, "refreshing": True, "rules": rules, "excused": checks, BEFORE: dict(shown)}


def before(view: Mapping[str, Any]) -> Mapping[str, Any]:
    """The view as it was before the hub read its facts again (`refreshed`), else `view` itself."""
    return cast(Mapping[str, Any], view.get(BEFORE, view.get(BEFORE_FORMER, view)))


REVIEW_ENTRIES: Mapping[str, tuple[str, str]] = {
    "clean": (MET, "review_clean"),
    "defects": (OPEN, "review_blocked"),
    "missing": (OPEN, "review_missing"),
}
"""The state and the finding of each word of a review (`review_columns.words`)."""


def reviewed(view: Mapping[str, Any], words: tuple[str, str], at: str, *, opened: bool = True) -> dict[str, Any]:
    """`view` with the entries of the reviews by the hub's own rows of the head: `words` are Review 1 and Review 2 as
    the background read them at `at`, `opened` whether the pull request is open. Each entry is a state and a finding, so
    the page combines nothing (KONZEPT E-101): `review1`, `review2`, `release_reviews` (both together, for a base whose
    rule asks for them) and the merge blockers of a review that is missing. An entry only a rule can answer is left to
    the rule: a missing Review 2 that follows the merge, and the reviews of a release into a base that asks for none or
    whose rule nobody judged. The view from before (`BEFORE`) gets its entries too."""
    rules = _outcomes(view)

    def outcome(code: str) -> str:
        return rules.get(code, ("unknown", None))[0]

    entries: dict[str, list[str]] = {}
    for run, word in enumerate(words, start=1):
        code, follows = f"review{run}", run == 2 and outcome("review2") in NOT_ASKED
        state, found = REVIEW_ENTRIES[word]
        if word == "missing":
            if outcome("merge_blockers") == "unknown":
                entries[f"{code}_blockers"] = [UNKNOWN, found]
            if follows:
                continue
            if run == 2 and outcome(code) == "unknown":  # whether it holds the merge is a setting the rule knows
                state = UNKNOWN
        elif word == "defects" and follows and not opened:  # found after the merge, repaired in a follow-up
            state, found = NOT_NEEDED, "review_found"
        entries[code] = [state, found]
    if outcome("release_reviews") not in (*NOT_ASKED, "unknown"):
        worst = next((word for word in ("defects", "missing") if word in words), "clean")
        entries["release_reviews"] = list(REVIEW_ENTRIES[worst])
    made: dict[str, Any] = {**view, "reviews": entries, "reviews_at": at}
    for key in (BEFORE, BEFORE_FORMER):
        if key in view:
            made[key] = reviewed(view[key], words, at, opened=opened)
    return made


# ---------------------------------------------------------------------------------------------- the entries

DRIVER_JOBS = (
    "quick_checks", "review_1", "review_2", "fix_review", "fix_checks", "rerun", "conflict", "closing", "ask",
    "write_back",
)  # fmt: skip
"""The jobs of the coordinator (`machine.KINDS` but the hand-back, whose pull request it leads no more)."""
DRIVER_WAITS = (
    "checks_pending", "checks_held", "light_missing", "fork_head", "auto_fix", "conflict_list", "rerun_pending",
    "turn_open", "no_change_yet", "merge_unknown", "review_running", "quick_running", "work_running", "fix_running",
    "other_job", "person_asked", "person_wait", "ready_pending", "merge_pending", "change_unread", "carry_pending",
    "review2_unread", "silent", "person_merge", "earlier_open", "heavy_queue", "base_red", "session_asked",
    "review_waits_device", "review_refused", "rounds_pause", "not_read_yet", "read_failed", "read_throttled",
)  # fmt: skip
"""The reasons of its waits (`machine.WAITS`) and of a read the hub could not make (`automerge.reads`)."""
DRIVER_LATE = ("carry_pending", "change_unread", "light_missing", "merge_unknown", "review2_unread", "silent")
"""The causes of a late start (`machine.LATE_CAUSES`)."""
DRIVER_PERSON = frozenset({"driver_waits_person_asked", "driver_waits_person_wait", "driver_waits_person_merge"})
"""What only a person ends. The job `ask` is none of it: a session gets it and looks for another way out (ADR-4700
point 7)."""

FOUND: frozenset[str] = frozenset(
    {
        "driver_none", "driver_idle", "driver_waits",
        *(f"driver_job_{job}" for job in DRIVER_JOBS), *(f"driver_waits_{reason}" for reason in DRIVER_WAITS),
        *(f"driver_late_{cause}" for cause in DRIVER_LATE),
        "unread", "never_read", "part", "more", "checks_part",
        "open", "closed", "no_draft", "draft", "not_held", "held",
        "waits_for_nobody", "waits_for_person", "none_earlier", "earlier_open",
        "change_there", "no_change",
        "own_branch", "fork", "base_allowed", "base_not_allowed", "no_release", "release", "on_path", "off_path",
        "head_allowed", "head_not_allowed",
        "no_conflict", "conflict", "conflict_unjudged", "method_merge", "method_squash", "no_method",
        "text_ok", "text_broken",
        "review_clean", "review_blocked", "review_missing", "review_follows", "review_found",
        "review_released_pull", "review_released_task",
        "reviews_not_asked", "no_blockers", "blockers", "blockers_after",
        "harm_build", "harm_regression", "harm_security", "harm_data", "harm_money", "harm_rule", "harm_false_rule",
        "verdict_ok", "verdict_by_reviews", "verdict_failed", "verdict_pending", "verdict_missing",
        "no_changes_requested", "changes_requested",
        "checks_green", "checks_failed", "checks_pending", "checks_none", "checks_not_started",
        "check_passed", "check_failed", "check_running", "check_running_since", "check_running_usual",
        "check_queued", "check_queued_since", "check_skipped", "check_cancelled", "check_timed_out", "check_ignored",
        "not_started_review1", "not_started_waits", "not_started_sent", "not_started_refused", "not_started_step",
        "ignore_unnamed", "ignore_too_far", "ignore_task_closed", "ignore_own_task", "ignore_unread",
        "notice_missing", "aggregate_foreign", "aggregate_earlier", "aggregate_unread",
        "gate_passed", "gate_failed", "gate_pending", "gate_missing", "gate_none",
        "migrations_ok", "migrations_untouched", "migrations_failed", "migrations_pending", "migrations_missing",
        "paths_free", "paths_protected",
        "rules_apart", "rules_mixed", "rules_untouched", "rules_released", "rules_not_released",
        "class_markdown", "class_tests", "class_bugfix", "class_feature_off", "class_ordered", "class_none",
        "class_unproven",
        "criteria_kept", "criteria_missing", "base_free", "base_protected", "not_asked", "verdicts_asked",
        "duties_asked", "approvals_reached", "approvals_short", "approvals_read",
        "from_admin", "from_member", "ordered_by_admin", "from_owner",
        "switch_on", "switch_off", "account_set", "account_missing", "not_set_off", "set_off",
        "quiet_over", "quiet_waits",
        "not_frozen", "frozen", "facts_fresh", "facts_waiting", "same_commit", "new_commit", "policy_current",
        "policy_changed", "assessor_ready", "assessor_unavailable", "assessor_failed", "executor_unavailable",
        "base_idle", "base_busy",
        "no_failed_attempt", "attempt_failed", "attempt_waits", "approval_given", "approval_missing",
    }
)  # fmt: skip
"""Every code of what an entry found; each has words in the client (`merge.found.<code>`)."""


def group(kind: str, children: Sequence[Node], *, link: Mapping[str, str | int] | None = None) -> Node:
    """A group: open when an entry below is, else running, else unknown, else met (module docstring)."""
    states = [child.state for child in children]
    if all(state in DONE for state in states):
        state = NOT_NEEDED if all(state == NOT_NEEDED for state in states) else MET
    else:
        state = next(state for state in (OPEN, RUNNING, UNKNOWN) if state in states)
    done = sum(state in DONE for state in states)
    return Node(
        kind, state, "part", values={"done": done, "total": len(states)}, children=tuple(children), link=link
    )  # fmt: skip


def bounded(children: Sequence[Node]) -> tuple[Node, ...]:
    """At most `WIDTH` entries: the last one stands for those left out and is met only when they all are."""
    if len(children) <= WIDTH:
        return tuple(children)
    rest = group("more", children[WIDTH - 1 :])
    return (*children[: WIDTH - 1], Node("more", rest.state, "more", values={"count": len(children) - WIDTH + 1}))


class Tree:
    """The builder of one pull request's tree on its `Source`."""

    def __init__(self, source: Source) -> None:
        self.source = source
        rules = source.rules if isinstance(source.rules, Mapping) else {}
        shown = source.shown_rules if isinstance(source.shown_rules, Mapping) else {}
        # a decision from before its rules named their base has it in its view; one with neither counts only for a pull
        # request that is not open, whose base nobody moves any more
        base = rules.get("base", shown.get("base"))
        same_base = source.state != "open" if base is None else base == source.base
        judged = rules.get("head") == source.head_sha and source.decided_head == source.head_sha
        self.current = judged and same_base
        """The stored rules judged exactly the current commit for the current base."""
        fresh = self.current and "facts" not in _outcomes(rules) and bool(rules.get("rules"))
        # a row of the hub from before the flag holds no view: its decision alone counts until the next one is stored
        kept = shown.get("head") == source.head_sha and shown.get("base") == source.base and "refreshing" in shown
        # a view without a time beside judged facts: the background found them built for another base, or could not
        # build the view and not rule that out (`agent_hub.evaluation.decide.view_of`, `page_view`), so nothing they say
        # is shown, also not the stage
        elsewhere = fresh and kept and source.shown_at is None
        self.fresh = fresh and not elsewhere
        """The decision judged fresh facts of the current commit for the current base."""
        found = shown if kept else (rules if fresh else {})
        self.refreshing = found.get("refreshing") is True
        """The hub reads the facts behind `rules` again, as the background stored it."""
        self.rules: dict[str, tuple[str, str | None]] = _outcomes(found)
        release = found.get("release")
        self.release: Mapping[str, Any] | None = release if isinstance(release, Mapping) else None
        """The admin's release the shown outcomes were taken with (`stored`): None without one, then the setting of the
        repository and base says that Review 2 follows."""
        self.excused: Excused = {
            (kind, ident, status, conclusion): (outcome, word)
            for kind, ident, status, conclusion, outcome, word in found.get("excused", ())
        }
        """The checks the passed rule of all checks excused, as the background stored them; none without a view."""
        self.approvals: int | None = found.get("approvals")
        """The approvals the facts of the view counted; None without a view of this head."""
        self.reviews: Mapping[str, Sequence[str]] = found.get("reviews") or {}
        """The entries of the reviews, as the background stored them (`reviewed`); none without a view."""
        self.facts_at = source.shown_at if kept else (source.facts_at if fresh else None)
        """When the facts behind `rules` were built; None while the hub never read any of this head for this base."""
        self.path_known = self.facts_at is not None and found.get("stage") in STAGE_RULES
        judged_stage = rules.get("stage") if self.current and not elsewhere else None
        stage = found.get("stage") if self.path_known else judged_stage
        self.stage = str(stage) if stage in STAGE_RULES else guessed(source.base)

    def own(self, code: str, holds: bool, met: str, missing: str, **values: str | int) -> Node:
        """The entry of a rule as the reader's row of the pull request says it now, without the decision."""
        state, found = (MET, met) if holds else (OPEN, missing)
        return Node(PLACES[code], state, found, values=values, read_at=self.source.pull_read_at, link=PULL)

    # ---- one rule of the decision

    def rule(
        self,
        code: str,
        met: str,
        missing: str,
        *,
        words: Mapping[str, str] | None = None,
        values: Mapping[str, str | int] | None = None,
        link: Mapping[str, str | int] | None = None,
        kind: str | None = None,
    ) -> Node:
        """The entry of a rule: `met` or `missing` is what was found, `words` the finding of the fact's own word."""
        outcome, word = self.rules.get(code, ("unknown", None))
        state = OUTCOMES.get(outcome, UNKNOWN)
        if state == OPEN and word in STILL_RUNNING:
            state = RUNNING
        held = met if outcome in HOLDING else missing
        found = self.unread() if state == UNKNOWN else (words or {}).get(word or "", held)
        return Node(
            kind or PLACES[code],
            state,
            found,
            values=values or {},
            read_at=self.facts_at,
            link=link,
            refreshing=self.refreshing,
        )

    def unread(self) -> str:
        """The finding of an entry the hub has no answer for: its facts of the head did not say it, or it never read
        any of this head for this base."""
        return "never_read" if self.facts_at is None else "unread"

    def given(self, code: str, kind: str, link: Mapping[str, str | int] | None) -> Node | None:
        """The stored entry `code` of the reviews (`reviewed`) with the time their rows were read, None without one."""
        entry = self.reviews.get(code)
        if entry is None:
            return None
        state, found = entry
        return Node(kind, state, found, read_at=self.source.reviews_at, link=link)

    def awaited(self, node: Node) -> Node:
        """`node`, an entry of a rule that rests on checks or on GitHub's answer; not met while the decision is
        outdated: the hub reads again what it rests on."""
        if self.source.outdated and node.state == MET:
            return replace(node, state=RUNNING, found="facts_waiting")
        return node

    # ---- the points

    def ready(self) -> Node:
        found = [
            self.own("closed", self.source.state == "open", "open", "closed"),
            self.own("draft", not self.source.draft, "no_draft", "draft"),
        ]
        if self.stage == FEATURE:
            found.append(self.rule("draft_hold", "not_held", "held", link=PULL))
            found.append(self.rule("waits_for", "waits_for_nobody", "waits_for_person", link=PULL))
            found.append(self.rule("earlier_open", "none_earlier", "earlier_open", link=PULL))
            found.append(self.rule("no_change_yet", "change_there", "no_change", link=PULL))
        return group("ready", found)

    def target(self) -> Node:
        base = {"base": self.source.base}
        found = [self.rule("fork", "own_branch", "fork", link=PULL)]
        if self.stage == FEATURE:
            found.append(self.rule("base_not_allowed", "base_allowed", "base_not_allowed", values=base))
            found.append(self.rule("release_base", "no_release", "release", values=base))
        elif self.stage != DIRECT:
            found.append(self.rule("release_head", "head_allowed", "head_not_allowed", values=base))
        found.append(self.path())
        return group("target", found)

    def path(self) -> Node:
        if "stage" in self.rules:
            return self.rule("stage", "on_path", "off_path", values={"base": self.source.base})
        state, found = (MET, "on_path") if self.path_known else (UNKNOWN, self.unread())
        return Node("path", state, found, values={"base": self.source.base}, read_at=self.facts_at)

    def conflict(self) -> Node:
        base = {"base": self.source.base}
        clean = self.rule("not_mergeable", "no_conflict", "conflict", values=base, link=PULL)
        if "not_mergeable" not in self.rules:
            # no rule on fresh facts: GitHub's answer for the current base stands in the row of the pull request
            clean = self.own("not_mergeable", self.source.mergeable == "clean", "no_conflict", "conflict", **base)
            if self.source.mergeable not in ("clean", "conflict"):
                clean = replace(clean, state=UNKNOWN, found="conflict_unjudged")
        elif clean.state == OPEN and self.source.mergeable != "conflict":
            clean = Node(clean.kind, UNKNOWN, "conflict_unjudged", values=base, read_at=clean.read_at, link=PULL)
        elif self.source.outdated and clean.state == MET and self.source.mergeable == "conflict":
            # the row of the pull request is newer than the decision and names the conflict itself
            clean = replace(clean, state=OPEN, found="conflict", read_at=self.source.pull_read_at)
        elif self.source.mergeable != "clean":
            clean = self.awaited(clean)
        methods = {method: f"method_{method}" for method in METHODS}
        return group("conflict", [clean, self.rule("merge_method", "method_merge", "no_method", words=methods)])

    def text(self) -> Node:
        return self.rule("pr_text", "text_ok", "text_broken", link=PULL)

    def review(self, run: int) -> Node:
        link = self.record(run)
        words = {"clean": "review_clean", "defects": "review_blocked"}
        given = self.given(f"review{run}", PLACES[f"review{run}"], link)
        if given is None:  # the records do not decide, or only the rule can say it (`reviewed`)
            given = self.rule(f"review{run}", "review_clean", "review_missing", words=words, link=link)
            if self.rules.get(f"review{run}", ("", None))[0] in NOT_ASKED:  # it follows the merge
                blocked = given.found == "review_blocked"  # (`Conditions.review2_after`)
                release = self.release
                if blocked or release is None:
                    given = replace(given, found="review_found" if blocked else "review_follows")
                else:  # an admin's release is why, with who set it and when, as the decision was taken (`stored`)
                    named = {"by": release["set_by"], "at": release["set_at"]}
                    given = replace(given, found=f"review_released_{release['level']}", values=named)
        found = [given]
        if "merge_blockers" in self.rules or "review1" not in self.rules:  # not while its switch leaves the rule out
            found.append(self.blockers(run))
        if run == 1:
            found.append(self.verdict())
        else:
            found.append(self.changes())
        return group(f"review{run}", found)

    def record(self, run: int) -> Mapping[str, str | int] | None:
        """The link to the review record of `run`, None while the head has none."""
        return {"kind": "review", "run": run} if any(review.run == run for review in self.source.reviews) else None

    def blockers(self, run: int) -> Node:
        """The merge blockers the record of `run` names. The decision counts those of both runs in one rule; a failing
        one is open at the run whose record names a blocker."""
        kind, link = f"review{run}_blockers", self.record(run)
        named_here = any(review.run == run and review.blockers for review in self.source.reviews)
        outcome = self.rules.get("review2", ("", None))[0]
        follows = run == 2 and outcome in NOT_ASKED
        if follows and not (named_here and self.source.state == "open"):
            # Review 2 follows the merge: one that is not there holds nothing, and what it named after the merge is
            # repaired in a follow-up; a blocker it names while the pull request is open holds the merge
            after = sum(review.blockers for review in self.source.reviews if review.run == run)
            found = "blockers_after" if after else "review_follows"
            entry = Node(kind, OUTCOMES[outcome], found, values={"count": after}, read_at=self.facts_at, link=link)
            return replace(entry, refreshing=self.refreshing)
        record = next((review for review in self.source.reviews if review.run == run), None)
        if record is None:
            missing = self.given(kind, kind, link)
            if missing is not None:
                return missing
            state = self.rule("merge_blockers", "no_blockers", "blockers", kind=kind, link=link)
            if state.state == OPEN:  # of the other run, or of a record that is gone
                return Node(kind, UNKNOWN, "unread", read_at=state.read_at, link=link)
            return state
        return self.recorded(kind, record, link)

    def recorded(self, kind: str, record: Review, link: Mapping[str, str | int] | None) -> Node:
        """The merge blockers of one review record of the head, with the time of the record."""
        if record.blockers == 0:  # the record of the head says it, whatever the rule found before
            return Node(kind, MET, "no_blockers", read_at=record.at, link=link)
        entries = [
            Node("blocker", OPEN, f"harm_{harm}", values={"position": position}, read_at=record.at, link=link)
            for position, harm in record.harms
        ]
        named = Node(kind, OPEN, "blockers", values={"count": record.blockers}, read_at=record.at, link=link)
        if not entries:
            return named
        return Node(kind, OPEN, "blockers", values=named.values, link=link, children=bounded(entries))

    def verdict(self) -> Node:
        words = {
            "by_reviews": "verdict_by_reviews",
            "failure": "verdict_failed",
            "pending": "verdict_pending",
            "missing": "verdict_missing",
        }
        found = self.rule("guard", "verdict_ok", "verdict_failed", words=words, link=PULL)
        if found.found != "verdict_by_reviews" or found.refreshing:
            return self.awaited(found)
        # the repository has no guard of its own: the hub counts both reviews itself
        return replace(found, state=NOT_NEEDED)

    def changes(self) -> Node:
        return self.rule("changes_requested", "no_changes_requested", "changes_requested", link=PULL)

    def release_reviews(self) -> Node:
        """The reviews a release needs: the entry the background stored of both together (`reviewed`), else the
        rule's."""
        code, link = "release_reviews", self.record(1)
        given = self.given(code, PLACES[code], link)
        if given is None:
            given = self.rule(code, "review_clean", "review_missing", link=link)
            if self.rules.get(code, ("", None))[0] in NOT_ASKED:
                given = replace(given, found="reviews_not_asked", link=None)
        return group("reviews", [given, self.changes()])

    def checks(self) -> Node:
        code = checks_rule(self.stage)
        words = {
            "success": "checks_green",
            "failure": "checks_failed",
            "pending": "checks_pending",
            "none": "checks_none",
            "missing": "checks_none",
        }
        overall = self.rule(code, "checks_green", "checks_failed", words=words, link=CHECKS_TAB)
        if self.source.outdated and overall.state in DONE:
            # something changed since: the rule's word is of before
            overall = replace(overall, state=RUNNING, found="facts_waiting")
        missing = self.not_started()
        alone = check_nodes(
            self.source.checks,
            excused=self.excused,
            now=self.source.now,
            details=self.source.details,
            missing=[*missing, *self.ignores()],
        )
        if overall.state == RUNNING and missing and not any(node.found.startswith(GOING) for node in alone):
            # the rule's word for a required check without a run is "pending", but nothing runs
            overall = replace(overall, state=OPEN, found="checks_not_started")
        point = group("checks", (overall, *grouped(alone)))
        green = sum(node.state == MET for node in alone)
        counted = sum(node.state != NOT_NEEDED for node in alone)
        if counted and (green == counted) == (point.state == MET):
            # the figures of the checks themselves say more than those of their groups
            return replace(point, found="checks_part", values={"done": green, "total": counted})
        return point

    def not_started(self) -> list[Node]:
        """The required checks without a run, each with the reason: its workflow runs and has not reached it, Review 1
        of the head is not clean (the light checks start on its record), or how far the hub's own start is."""
        source = self.source
        if source.details is None:
            return []
        outcome = source.start or "recorded"
        by_rule = OUTCOMES.get(self.rules.get("review1", ("unknown", None))[0])
        given = self.given("review1", PLACES["review1"], None)
        if self.stage == FEATURE and (by_rule if given is None else given.state) == OPEN:
            reason = "not_started_review1"
        elif outcome in ("claimed", "done"):
            reason = "not_started_sent"
        elif outcome == "failed" or outcome.startswith("refused"):
            reason = "not_started_refused"
        else:
            reason = "not_started_waits"
        return [
            Node(
                "check",
                OPEN,
                "not_started_step" if waits else reason,
                key=_slug("not_started", "", name),
                name=MATRIX_VALUE.sub("…", name),
                read_at=self.facts_at,
                link=CHECKS_TAB,
                refreshing=self.refreshing,
            )
            for name, waits in source.details.not_started
            # not one that has started since the facts were built
            if not any(check_rules.check_matches(check.name, name) for check in source.checks)
        ]

    def ignores(self) -> list[Node]:
        """What holds the head among the checks by the facts' list of refused rows (`agent_hub.automerge.ignores`):
        the rows of the list of test runs the pull request ignores and may not, linked to its files, and what the build
        holds the head for itself (`check_details.HELD`), linked by its stored reason (`HELD_LINKS`): a missing notice
        of a database change to the pull request's text, an aggregate of the light checks that does not count to its
        checks. A fixed lookup of the stored word: nothing is counted, ordered or judged in the request (E-101)."""
        details = self.source.details
        return [
            Node(
                "check",
                OPEN,
                reason if reason in FOUND else "check_failed",
                key=_slug("ignored", "", name),
                name=name,
                read_at=self.facts_at,
                link=HELD_LINKS.get(reason, FILES),
                refreshing=self.refreshing,
            )
            for name, reason in (() if details is None else details.ignores)
        ]

    def gate(self) -> Node:
        words = {"none": "gate_none", "pending": "gate_pending", "missing": "gate_missing", "failure": "gate_failed"}
        found = self.rule("release_gate", "gate_passed", "gate_failed", words=words, link=CHECKS_TAB)
        return found if found.found == "gate_none" else self.awaited(found)

    def migrations(self) -> Node:
        words = {
            "untouched": "migrations_untouched",
            "failure": "migrations_failed",
            "pending": "migrations_pending",
            "missing": "migrations_missing",
        }
        found = self.rule("migrations", "migrations_ok", "migrations_failed", words=words, link=FILES)
        if found.found != "migrations_untouched" or found.refreshing:
            return self.awaited(found)
        return replace(found, state=NOT_NEEDED)

    def files(self) -> Node:
        found = [self.migrations()]
        if self.stage == FEATURE:
            owner = {BY_OWNER: "from_owner"}
            found.append(self.rule("protected_path", "paths_free", "paths_protected", words=owner, link=FILES))
        if self.stage in (FEATURE, DIRECT):
            found.extend(self.rules_documents())
        if self.stage == FEATURE:
            found.append(self.change_class())
        return group("files", found)

    def rules_documents(self) -> list[Node]:
        """The two entries on the repository's rules documents (ADR-4767, `agent_hub.automerge.rulesrelease`)."""
        released = self.rule(
            "rules_release",
            "rules_released",
            "rules_not_released",
            words={"untouched": "rules_untouched"},
            link=FILES,
        )
        if released.found == "rules_untouched":
            released = replace(released, state=NOT_NEEDED)
        return [self.rule("rules_mixed", "rules_apart", "rules_mixed", link=FILES), released]

    def change_class(self) -> Node:
        words = {
            **{name: f"class_{name}" for name in ("markdown", "tests", "bugfix", "feature_off")},
            "no_class": "class_none",
        }
        found = self.rule("not_eligible", "class_tests", "class_unproven", words=words, link=FILES)
        outcome, word = self.rules.get("not_eligible", ("unknown", None))
        if outcome in NOT_ASKED and word not in words:
            found = replace(found, found="class_unproven")  # a class that does not hold is still told
        if found.state == OPEN and self.source.ordered:
            return Node(found.kind, MET, "class_ordered", read_at=self.source.now)
        return found

    # ---- the workgroup

    def judged(self, code: str, met: str, missing: str, *, asked: bool = True, **values: str | int) -> Node:
        """The entry of one of the workgroup's own constraints, by the executor's check (`constraints`); while the hub
        reads the facts of the head again, that of a constraint on them as the stored view has it (`refreshed`)."""
        holds = dict((*self.source.kept, *self.source.facts)).get(code)
        if not asked:
            return Node(PLACES[code], NOT_NEEDED, "not_asked", read_at=self.source.now, link=SETTINGS)
        viewed = self.refreshing and self.source.approvals_asked is not None and code in self.rules
        if viewed and code == constraints.NOT_GREEN:
            words = {"pending": "checks_pending", "none": "checks_none"}
            return self.rule(code, met, missing, words=words, link=SETTINGS)
        if viewed and code == constraints.APPROVALS:
            values = {**values, "count": self.approvals or 0}
            return self.rule(code, "approvals_read", "approvals_read", values=values, link=SETTINGS)
        state = UNKNOWN if holds is None else (MET if holds else OPEN)
        of_facts = code in (constraints.UNREAD, constraints.NOT_GREEN, constraints.APPROVALS)
        unread = self.unread() if of_facts else "unread"
        found = unread if holds is None else (met if holds else missing)
        return Node(PLACES[code], state, found, values=values, read_at=self.source.now, link=SETTINGS)

    def criteria(self) -> list[Node]:
        source = self.source
        kept = self.judged(constraints.CRITERIA, "criteria_kept", "criteria_missing")
        if constraints.CRITERIA in source.decision_blockers and self.current:
            # the hub-wide gate of the decision, or the rule of the same name
            kept = Node(kept.kind, OPEN, "criteria_missing", read_at=source.assessed_at, link=SETTINGS)
        if kept.state == OPEN and source.kept_state in kept_words.REPAIRS:
            kept = replace(kept, values={"state": source.kept_state})  # why, which names what repairs it
        verdicts = self.judged(constraints.VERDICTS, "not_asked", "verdicts_asked")
        duties = self.judged(constraints.DUTIES, "not_asked", "duties_asked")
        return [
            kept,
            self.judged(constraints.PROTECTED, "base_free", "base_protected", base=source.base),
            _none_asked(verdicts),
            _none_asked(duties),
            self.judged(constraints.NOT_GREEN, "checks_green", "checks_failed", asked=source.green_asked),
            self.judged(
                constraints.APPROVALS,
                "approvals_reached",
                "approvals_short",
                asked=source.approvals_asked != 0,
                count=source.approvals or 0,
                needed=source.approvals_asked or 0,
            ),
        ]

    def extra(self) -> Node:
        """The extra conditions of the pull request's links, by auto-merge's own predicates. The approvals are the count
        of the stored view with the time of its facts: not judged while the hub reads these again, and unknown without
        a view of this head. The named checks are the rows of now, and the quiet time counts from the commit itself."""
        source, wanted = self.source, self.source.conditions
        facts = cast(
            Facts,
            SimpleNamespace(
                approvals=self.approvals,
                named_checks=source.named_state,
                head_at=source.head_at or source.now,
            ),
        )
        tests = dict(CHECKS)
        minutes = wanted.quiet_minutes
        approvals = {"count": self.approvals or 0, "needed": wanted.github_approvals}
        named = "checks_pending" if source.named_state in ("pending", "missing") else "checks_failed"
        left = 0
        if minutes and source.head_at is not None:
            left = max(0, -((source.now - source.head_at - timedelta(minutes=minutes)) // timedelta(minutes=1)))
        rows: tuple[tuple[str, bool, str, str, Mapping[str, str | int]], ...] = (
            ("approvals", wanted.github_approvals > 0, "approvals_reached", "approvals_short", approvals),
            ("named_checks", bool(wanted.checks), "checks_green", named, {}),
            ("quiet_time", minutes > 0, "quiet_over", "quiet_waits", {"minutes": left}),
        )
        entries = []
        for code, asked, met, missing, values in rows:
            if not asked:
                entries.append(Node(PLACES[code], NOT_NEEDED, "not_asked", read_at=source.now))
                continue
            if code == "approvals" and (self.refreshing or self.approvals is None):
                read = "approvals_read"
                entries.append(self.rule(constraints.APPROVALS, read, read, values=values, kind=PLACES[code]))
                continue
            misses = tests[code](facts, wanted, source.now)
            waits = missing in ("checks_pending", "quiet_waits")
            state = (RUNNING if waits else OPEN) if misses else MET
            at = self.facts_at if code == "approvals" else source.now
            entries.append(Node(PLACES[code], state, missing if misses else met, values=values, read_at=at))
        return group("extra", entries)

    def author(self) -> Node:
        """Whether the pull request comes from an admin (`agent_hub.automerge.admins`) or from a person whose pull
        requests the hub merges at once (`from_owner`, `agent_hub.automerge.owners`), an admin of the repository
        released its rules documents at this head (`rules_released`, `agent_hub.automerge.rulesrelease`), or an admin's
        merge order covers it; without any of them a person merges it."""
        words = {BY_OWNER: "from_owner", BY_RELEASE: "rules_released"}
        found = self.rule(NOT_ADMIN, "from_admin", "from_member", words=words)
        if found.state == OPEN and self.source.ordered:
            return Node(found.kind, MET, "ordered_by_admin", read_at=self.source.now)
        return found

    def workgroup(self) -> Node:
        source = self.source
        if self.stage != FEATURE:
            # a person orders these merges: the switches of the automatic merge do not hold them
            return group("workgroup", self.criteria(), link=SETTINGS)
        return group(
            "workgroup",
            [
                group("criteria", self.criteria(), link=SETTINGS),
                self.author(),
                self.flag("switch", source.switch_on, "switch_on", "switch_off", link=SETTINGS),
                self.flag("account", source.account, "account_set", "account_missing", link=SETTINGS),
                self.flag("not_set_off", not source.set_off, "not_set_off", "set_off"),
                self.extra(),
            ],
        )

    # ---- the hub

    def flag(
        self, kind: str, holds: bool, met: str, missing: str, *, open_state: str = OPEN, link: Any = None
    ) -> Node:  # fmt: skip
        return Node(
            kind, MET if holds else open_state, met if holds else missing, read_at=self.source.now, link=link
        )  # fmt: skip

    def hub(self, others: Sequence[Node]) -> Node:
        """The point of the hub itself; `others` are the points before it (`driver`)."""
        source = self.source
        # the view says with its flag that its facts decide no more, before the next decision does
        fresh = self.fresh and not self.refreshing and not source.outdated
        found = [
            self.flag("no_freeze", not source.frozen, "not_frozen", "frozen"),
            self.flag("fresh_facts", fresh, "facts_fresh", "facts_waiting", open_state=RUNNING),
            self.flag(
                "same_commit",
                source.decided_head == source.head_sha,
                "same_commit",
                "new_commit",
                open_state=RUNNING,
            ),
            self.flag("same_policy", source.policy_current, "policy_current", "policy_changed", open_state=RUNNING),
            self.assessor(),
            self.flag("base_idle", not source.base_busy, "base_idle", "base_busy", open_state=RUNNING),
            self.last_attempt(),
        ]
        finished = all(node.state in DONE for node in (*others, *found))
        return group("hub", [*found, self.driver(finished=finished)])

    def driver(self, *, finished: bool) -> Node:
        """What the hub does or waits for to bring the pull request to its merge (`Driver`). It is no condition of the
        merge: once every other one holds (`finished`) it needs nothing, so it never holds a pull request. A late start
        is open: nothing works on the pull request."""
        driver = self.source.driver
        if driver is None:
            return Node("driver", NOT_NEEDED, "driver_none", read_at=self.source.now)
        if driver.late in DRIVER_LATE:
            late = NOT_NEEDED if finished else OPEN
            return Node("driver", late, f"driver_late_{driver.late}", read_at=self.source.now)
        if driver.reason is not None:
            found = f"driver_waits_{driver.reason}" if driver.reason in DRIVER_WAITS else "driver_waits"
        else:
            found = f"driver_job_{driver.job}" if driver.job in DRIVER_JOBS else "driver_idle"
        state = OPEN if found in DRIVER_PERSON else RUNNING
        if finished or found == "driver_idle":
            state = NOT_NEEDED
        return Node("driver", state, found, read_at=self.source.now)

    def assessor(self) -> Node:
        source = self.source
        if source.decided_head is None:
            return Node("assessor", UNKNOWN, "unread", read_at=source.now)
        blockers = source.decision_blockers
        if "assessment_unavailable" in blockers:
            return Node("assessor", OPEN, "assessor_unavailable", read_at=source.assessed_at)
        if "assessment_failed" in blockers or "decision_contradictory" in blockers:
            return Node("assessor", OPEN, "assessor_failed", read_at=source.assessed_at)
        if not source.executor_ready:
            return Node("assessor", OPEN, "executor_unavailable", read_at=source.now)
        return Node("assessor", MET, "assessor_ready", read_at=source.assessed_at)

    def last_attempt(self) -> Node:
        attempt = self.source.attempt
        if attempt is not None and attempt.head_sha == self.source.head_sha:
            stopped = attempt.state == "cancelled" and attempt.reason != "superseded"  # which names its own reason
            reason = "cancelled" if stopped else attempt.reason
            named = reason is not None and (reason in ATTEMPT_REASONS or reason.startswith(RULE_REASON))
            if attempt.state in ("refused", "failed", "cancelled") and reason is not None and named:
                return Node("last_attempt", OPEN, "attempt_failed", values={"reason": reason}, read_at=attempt.at)
            waits = WAIT_REASONS | (RELEASE_WAIT_REASONS if attempt.origin == "release" else frozenset())
            if attempt.state == "queued" and reason in waits:
                return Node("last_attempt", RUNNING, "attempt_waits", values={"reason": reason}, read_at=attempt.at)
        return Node("last_attempt", MET, "no_failed_attempt", read_at=self.source.now)

    def approval(self) -> Node:
        """The word of a person every merge into `main` needs: a request a person started for this commit. A release
        into `staging` needs none (contracts/changes/HUB-MERGE-REQUESTS.md)."""
        attempt = self.source.attempt
        given = (
            attempt is not None
            and attempt.head_sha == self.source.head_sha
            and attempt.origin in ("api", "release")
            and attempt.state in ("queued", "running", "merged")
        )
        return self.flag("approval", given, "approval_given", "approval_missing")

    def points(self) -> tuple[Node, ...]:
        if self.stage == FEATURE:
            points = [
                self.ready(),
                self.target(),
                self.conflict(),
                self.text(),
                self.review(1),
                self.review(2),
                self.checks(),
                self.files(),
                self.workgroup(),
            ]
        elif self.stage == DIRECT:
            points = [
                self.ready(),
                self.target(),
                self.conflict(),
                self.text(),
                group("reviews", [self.changes()]),
                self.checks(),
                group("files", self.rules_documents()),
                self.workgroup(),
            ]
        else:
            points = [
                self.ready(),
                self.target(),
                self.conflict(),
                self.release_reviews(),
                self.checks(),
                self.gate(),
                self.files(),
                self.workgroup(),
            ]
        points.append(self.hub(points))
        if self.stage in (DIRECT, MAIN):
            points.append(self.approval())
        return tuple(points)


PULL: Mapping[str, str | int] = {"kind": "pull"}
FILES: Mapping[str, str | int] = {"kind": "files"}
CHECKS_TAB: Mapping[str, str | int] = {"kind": "checks"}
SETTINGS: Mapping[str, str | int] = {"kind": "settings"}
HELD_LINKS: Mapping[str, Mapping[str, str | int]] = {
    "notice_missing": PULL,
    "aggregate_foreign": CHECKS_TAB,
    "aggregate_earlier": CHECKS_TAB,
    "aggregate_unread": CHECKS_TAB,
}
"""Where a reason the build holds the head for itself leads (`Tree.ignores`): the notice of a database change is a line
of the pull request's text, the aggregate a status among its checks; every other entry is a row of the list of test
runs, a file of the pull request."""


def _outcomes(rules: Mapping[str, Any]) -> dict[str, tuple[str, str | None]]:
    """The outcome and the word of every rule of stored outcomes (`stored`), by its code."""
    return {str(code): (str(outcome), _word(word)) for code, outcome, word in rules.get("rules", ())}


def _none_asked(node: Node) -> Node:
    """A constraint the workgroup does not ask for needs nothing."""
    if node.state != MET:
        return node
    return Node(node.kind, NOT_NEEDED, "not_asked", read_at=node.read_at, link=node.link)


def guessed(base: str) -> str:
    """The stage of a pull request the hub has not judged yet, by its base alone."""
    return {"main": MAIN, "staging": STAGING}.get(base.lower(), FEATURE)


# ---------------------------------------------------------------------------------------------- the checks


def _check_state(check: Check, *, passed: bool) -> tuple[str, str]:
    """The state and the finding of one check, by the words of the merge's own rule (`rules.checks`). A check that did
    not pass is not needed where it is a documented skip or the rule of all checks passed without it (a workflow the
    trusted configuration ignores)."""
    if check.kind == "status":
        word = "pending" if check.status == "pending" else str(check.conclusion)
        state = check_rules.status_state({"state": word})
    else:
        run = {"name": check.name, "status": check.status, "conclusion": check.conclusion}
        idle = check.status == "completed" and check.conclusion in ("skipped", "neutral")
        if idle and (passed or check_rules.documented_skip(run, frozenset())):
            return NOT_NEEDED, "check_skipped"
        state = check_rules.run_state(run)
    if state == "success":
        return MET, "check_passed"
    if passed:
        return NOT_NEEDED, "check_ignored"
    if state == "pending":
        return RUNNING, "check_running"
    return OPEN, {
        "skipped": "check_skipped",
        "neutral": "check_skipped",
        "cancelled": "check_cancelled",
        "timed_out": "check_timed_out",
    }.get(str(check.conclusion), "check_failed")


MATRIX_VALUE = re.compile(r"\$\{\{.*?\}\}")
"""The value a workflow fills in when a matrix job starts, shown as `…` while the job has no run."""
GOING = ("check_running", "check_queued")
"""How the findings of a check begin that has a run on its way."""
ORDER = (OPEN, RUNNING, MET, NOT_NEEDED)
CHECK_GROUPS: Mapping[str, str] = {
    OPEN: "checks_open",
    RUNNING: "checks_running",
    MET: "checks_passed",
    NOT_NEEDED: "checks_skipped",
}


def _slug(kind: str, workflow: str, name: str) -> str:
    return "check-" + hashlib.sha256(f"{kind}\n{workflow}\n{name}".encode()).hexdigest()[:10]


def _no_check(check: Check, details: Details | None, *, passed: bool) -> bool:
    """The hub's own statuses and the helper jobs, which are no checks and are not shown (`check_details`). Without the
    details only the documented skips are known; one the decision's rule still counts as failed stays visible."""
    if check.name in check_rules.HUB_STATUSES:
        return True
    if check.kind != "check_run":
        return False
    if details is not None and check.name in details.helpers:
        return True
    run = {"name": check.name, "status": check.status, "conclusion": check.conclusion}
    return (passed or details is None) and check_rules.documented_skip(run, frozenset())


def _minutes(seconds: float) -> int:
    return max(0, round(seconds / 60))


def _progress(check: Check, now: datetime) -> tuple[str, dict[str, str | int]]:
    """What a check that has not ended says: that it waits for a runner or runs, since when, and how long it usually
    takes."""
    word = "check_running" if check.status in ("in_progress", "pending") else "check_queued"
    if check.started_at is None:
        return word, {}
    values: dict[str, str | int] = {"minutes": _minutes((now - check.started_at).total_seconds())}
    if word == "check_running" and check.usual_seconds is not None:
        return "check_running_usual", {**values, "usual": max(1, _minutes(check.usual_seconds))}
    return f"{word}_since", values


def check_nodes(
    found: Sequence[Check],
    *,
    excused: Excused,
    now: datetime,
    details: Details | None = None,
    missing: Sequence[Node] = (),
) -> list[Node]:
    """Every check of the head and of GitHub's merge commit, open and running ones first, with the required ones that
    never started (`missing`). A check of both commits is one entry with the worse state. One of `excused` has the
    stored outcome and finding: not needed, or running with the mark while the hub reads the facts of the rule that
    excused it again. Every other check says what its own row says."""
    entries: dict[str, Node] = {node.key: node for node in missing}
    for check in found:
        stored = excused.get((check.kind, check.github_id, check.status, check.conclusion))
        if _no_check(check, details, passed=stored is not None):
            continue
        state, word = _check_state(check, passed=False) if stored is None else (OUTCOMES[stored[0]], stored[1])
        values: Mapping[str, str | int] = {}
        if word == "check_running":
            word, values = _progress(check, now)
        elif state == OPEN and details is not None and check.github_id in details.time_limit:
            word = "check_timed_out"
        link: Mapping[str, str | int] = CHECKS_TAB
        if check.kind == "check_run":
            link = {"kind": "run", "id": check.github_id}
        key = _slug(check.kind, check.workflow, check.name)
        node = Node("check", state, word, key=key, values=values, name=check.name, read_at=check.read_at, link=link)
        node = replace(node, refreshing=stored is not None and stored[0] == UNASKED)
        known = entries.get(key)
        if known is None or ORDER.index(state) < ORDER.index(known.state):
            entries[key] = node
    return sorted(entries.values(), key=lambda node: (ORDER.index(node.state), node.name or "", node.key))


def grouped(ordered: Sequence[Node]) -> tuple[Node, ...]:
    """The entries of `check_nodes` beside the entry of the rule: at most `WIDTH - 1` stand alone; more are grouped by
    state, at most `WIDTH` a group."""
    if len(ordered) < WIDTH:
        return tuple(ordered)
    groups: list[Node] = []
    for state in ORDER:
        own = [node for node in ordered if node.state == state]
        parts = [own[at : at + WIDTH] for at in range(0, len(own), WIDTH)]
        for index, part in enumerate(parts):
            made = group(CHECK_GROUPS[state], part)
            values = {**made.values, "from": index * WIDTH + 1, "to": index * WIDTH + len(part), "of": len(own)}
            groups.append(Node(made.kind, made.state, made.found, values=values, children=made.children))
    return bounded_checks(groups)


def bounded_checks(groups: Sequence[Node]) -> tuple[Node, ...]:
    """The groups beside the entry of the rule, at most `WIDTH - 1`: the last one stands for those left out."""
    if len(groups) < WIDTH:
        return tuple(groups)
    rest = groups[WIDTH - 2 :]
    values = {"count": sum(len(node.children) for node in rest)}
    return (*groups[: WIDTH - 2], Node("more", group("more", rest).state, "more", values=values, link=CHECKS_TAB))


# ---------------------------------------------------------------------------------------------- the answer


def _answer(node: Node, key: str, format_time: Callable[[datetime], str]) -> dict[str, Any]:
    keys = _keys(node.children)
    return {
        "key": key,
        "kind": node.kind,
        "state": node.state,
        "name": node.name,
        "found": {"code": node.found, "values": dict(node.values)},
        "read_at": None if node.read_at is None else format_time(node.read_at),
        "refreshing": node.refreshing,
        "link": None if node.link is None else dict(node.link),
        "children": [_answer(child, own, format_time) for child, own in zip(node.children, keys, strict=True)],
    }


def _keys(nodes: Sequence[Node]) -> list[str]:
    """One key per entry of a level, stable while the level holds the same entries: its own, else its kind, numbered
    from the second one on."""
    seen: dict[str, int] = {}
    keys = []
    for node in nodes:
        base = node.key or node.kind
        seen[base] = seen.get(base, 0) + 1
        keys.append(base if seen[base] == 1 else f"{base}-{seen[base]}")
    return keys


def build(source: Source) -> Tree:
    return Tree(source)


def details_of(kept: Any) -> Details | None:
    """The kept details of the checks (`agent_hub.automerge.check_details`); None for a build without them."""
    if not isinstance(kept, dict):
        return None
    return Details(
        not_started=tuple((str(name), waits is True) for name, waits in kept["not_started"]),
        helpers=frozenset(kept["helpers"]),
        time_limit=frozenset(kept["time_limit"]),
        ignores=tuple((str(row), str(reason)) for row, reason in kept.get(check_details.HELD, ())),
    )


def _entries(nodes: Sequence[Node]) -> Iterator[Node]:
    for node in nodes:
        yield node
        yield from _entries(node.children)


def held(
    rules: Mapping[str, Any],
    blockers: Sequence[str],
    *,
    base: str,
    now: datetime,
    facts_at: datetime | None = None,
    details: Details | None = None,
    count: int | None = None,
) -> dict[str, Any] | None:
    """The condition that holds a head, kept with the decision under `HOLD` so that a page names it without judging
    (`agent_hub.evaluation.hold`): the entry of the first of the decision's `blockers` in the tree of the
    same `rules` (`stored`), its `kind` and what was `found`, in the words the tree itself shows. `facts_at` is the time
    of the facts the decision read, so a rule these did not answer is `unread` here as in the tree, and `never_read`
    only without any. For the checks it is what the hub holds the head for itself where there is such a reason
    (`Tree.ignores`), for the merge blockers their `count` at the head. None without a blocker."""
    if not blockers:
        return None
    code = blockers[0]
    kind = PLACES.get(code, "assessor")
    tree = build(
        Source(
            head_sha=str(rules["head"]),
            base=base,
            # the tree reads these two from the pull request's row (`Tree.ready`), so the decision says them here
            state="closed" if {"closed", "not_open"}.intersection(blockers) else "open",
            draft="draft" in blockers,
            mergeable=None,
            now=now,
            pull_read_at=now,
            rules=rules,
            decided_head=str(rules["head"]),
            decision_blockers=tuple(blockers),
            policy_current=True,
            facts_at=facts_at,
            details=details,
            frozen="frozen" in blockers,
        )
    )
    if code == "merge_blockers":
        node = tree.rule(code, "no_blockers", "blockers", values={"count": count or 0})
    else:
        open_entries = (node for node in _entries(tree.points()) if node.kind == kind and node.state not in DONE)
        node = next(open_entries, Node(kind, UNKNOWN, "unread"))
        if kind == "all_checks":
            node = replace(node, found=next((own.found for own in tree.ignores()), node.found))
    return {"kind": node.kind, "found": {"code": node.found, "values": dict(node.values)}}


def answer(source: Source, format_time: Callable[[datetime], str]) -> dict[str, Any]:
    """The tree as the route answers it: the stage, whether the hub judged the current commit, when, the time of the
    facts of this head it shows (None while the hub never read any), whether the hub reads them again now, both as the
    background stored them, how many points hold, and the points."""
    tree = build(source)
    points = tree.points()
    entries = [_answer(point, key, format_time) for point, key in zip(points, _keys(points), strict=True)]
    return {
        "head_sha": source.head_sha,
        "base": source.base,
        "state": source.state,
        "stage": tree.stage,
        "judged": tree.current,
        "assessed_at": None if source.assessed_at is None else format_time(source.assessed_at),
        "facts_built_at": None if tree.facts_at is None else format_time(tree.facts_at),
        "facts_outdated": tree.refreshing,
        "done": sum(point.state in DONE for point in points),
        "points": entries,
    }
