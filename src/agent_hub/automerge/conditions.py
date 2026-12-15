"""The conditions of auto-merge on the facts of one head (ADR-695 sections 2-4 and 10 point 4).

`first_missing` is a pure function: the workgroup switch, the merge account, the facts the watching device reported
(`Facts`, null when it could not read them), the extra conditions of the link (`Conditions`, decision D1) and the
hub's time in, the first condition that is not met out - or None when every condition holds and the hub may order the
merge. The order is the order of `REASONS` (contracts/changes/ADR-695.md, `enums/auto-merge-reasons.json`), so the
link shows the first missing condition in the guard's words.

It fails closed: a value it does not know never passes. Every flag must be exactly `True` (or `False`) to pass, every
state exactly one of the passing words; anything else - an unknown word, a missing fact, a count of the wrong type - is
the condition's reason.

- `release_base`: the base is one of the release branches the hub names (`base_release`), a base of `a38.exclude`
  (`base_excluded`), a base of a release rule (`base_release_rule`), or the repository's default branch while the
  trusted `.github/pr-guard.json` does not list it in `auto_merge.bases` (`base_default` without `base_listed`: a
  default branch that is no allowed base is a release branch, ADR-695 section 2). A listed default branch such as
  `develop` is allowed.
- `base_not_allowed`: the base is not listed in `auto_merge.bases` (default `["develop"]`).
- `review2`: only `clean` (a second run with defects 0) passes; `defects`, `missing` and `waived` (the word of an older
  runner for an opener of `one_review_authors` without a second run) do not - `one_review_authors` waives no Review 2
  for a merge (ADR-1153).
- `migrations`: `success` and `undeclared` (a repository without `.agent/migrations.json`) pass.
- `named_checks`: only when the link names checks; then only `success` passes.
- `quiet_time`: only when the link sets a quiet time; it passes once at least that many minutes have passed since the
  head's commit.

`classed` is the class of the head (ADR-695 addendum of 2026-12-14, ADR-1276, `agent_hub.automerge.store` "Classes"):
it holds only for a `change_class` of `CLASSES` - `markdown`, `tests`, `feature_off` or `bugfix` - and fails closed for
`none`, a class the device did not report (None) and any other value. Since ADR-1276 it is a condition of every
candidate, also of one its setting `on` or its task's mode wants: `not_eligible` is missing while the head is in no
class. It is checked twice: right after `unread` for every reason the device names (`class_reason`) but `unconfirmed`,
so a head that can never merge shows why at once, and right after `review2` for a head whose class only the reviews
have not confirmed yet, so a head that waits for its reviews shows `guard` or `review2` first. A link only the classes
make a candidate never reaches `first_missing` with a head in no class (`agent_hub.automerge.store._facts`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

REASONS = (
    "workgroup_off",
    "no_merge_account",
    "unread",
    "not_eligible",
    "closed",
    "draft",
    "fork",
    "release_base",
    "base_not_allowed",
    "draft_hold",
    "guard",
    "review2",
    "checks",
    "migrations",
    "not_mergeable",
    "changes_requested",
    "merge_criteria",
    "protected_path",
    "approvals",
    "named_checks",
    "quiet_time",
)
"""The conditions in the order they are checked (contracts/changes/ADR-695.md, "Reasons")."""
OUTCOMES = ("refused", "outdated", "stopped")
"""The reasons after an attempt (`refused`, `outdated`) and after three refusals of one head (`stopped`)."""
CLASSES = ("markdown", "tests", "feature_off", "bugfix")
"""The classes of a head that may merge automatically (module docstring, ADR-1276): only tests, a feature behind a
switch that is off in production, or a bug fix - and the Markdown documents of the tests class's records."""
CLASS_REASONS = (
    "unread",
    "no_classes",
    "undeclared",
    "declaration_invalid",
    "paths",
    "flag_missing",
    "flag_on",
    "features_changed",
    "flag_unused",
    "no_regression_test",
    "unconfirmed",
)
"""Why the device found a head in no class (`Facts.class_reason`, contracts/changes/ADR-1276.md); shown after
`not_eligible`."""
UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class Facts:
    """The facts of the current head the device reported (contracts/api/objects.json `auto_merge_facts`)."""

    head_key: str
    facts_key: str
    open: bool
    draft: bool
    fork: bool
    draft_hold: str
    base_listed: bool
    base_release: bool
    base_default: bool
    base_excluded: bool
    base_release_rule: bool
    guard: str
    review2: str
    checks: str
    migrations: str
    mergeable: bool
    changes_requested: bool
    criteria: bool
    protected: bool
    approvals: int
    named_checks: str
    head_at: datetime
    change_class: str | None = None
    """The class of the head (`markdown`, `tests`, `feature_off`, `bugfix`, `none`); None when the report carried none
    (a runner before the classes)."""
    class_reason: str | None = None
    """Why the head is in no class (`CLASS_REASONS`), only with `change_class` `none`; None otherwise or from a runner
    before ADR-1276."""


def classed(facts: Facts) -> bool:
    """The head falls in one of `CLASSES` (module docstring); anything else fails closed."""
    return facts.change_class in CLASSES


def class_reason(facts: Facts) -> str:
    """The reason shown after `not_eligible` for a head in no class: the device's word when it is one of
    `CLASS_REASONS`, else `unread` (no class reported, or a word the hub does not know)."""
    found = facts.class_reason
    return found if found is not None and found in CLASS_REASONS else "unread"


def _ineligible(facts: Facts) -> bool:
    """The head is in no class for a reason that no review can change (module docstring)."""
    return not classed(facts) and class_reason(facts) != UNCONFIRMED


@dataclass(frozen=True)
class Conditions:
    """The extra conditions of a link (decision D1); the defaults add nothing."""

    github_approvals: int = 0
    checks: tuple[str, ...] = ()
    quiet_minutes: int = 0


def _release(facts: Facts) -> bool:
    """The base is a release branch (module docstring); an unknown value counts as one."""
    default_release = facts.base_default is not False and facts.base_listed is not True
    flags = (facts.base_release, facts.base_excluded, facts.base_release_rule)
    return default_release or any(flag is not False for flag in flags)


def _count(value: object) -> int | None:
    """An integer that is no bool, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _approvals(facts: Facts, conditions: Conditions) -> bool:
    """Fewer GitHub approvals of the head than the link asks for (a count of the wrong type is too few)."""
    approvals, needed = _count(facts.approvals), _count(conditions.github_approvals)
    return approvals is None or needed is None or approvals < needed


def _quiet(facts: Facts, conditions: Conditions, now: datetime) -> bool:
    """The link sets a quiet time that has not passed since the head's commit."""
    return bool(conditions.quiet_minutes) and now - facts.head_at < timedelta(minutes=conditions.quiet_minutes)


Missing = Callable[[Facts, Conditions, datetime], bool]
CHECKS: tuple[tuple[str, Missing], ...] = (
    ("not_eligible", lambda facts, _conditions, _now: _ineligible(facts)),
    ("closed", lambda facts, _conditions, _now: facts.open is not True),
    ("draft", lambda facts, _conditions, _now: facts.draft is not False),
    ("fork", lambda facts, _conditions, _now: facts.fork is not False),
    ("release_base", lambda facts, _conditions, _now: _release(facts)),
    ("base_not_allowed", lambda facts, _conditions, _now: facts.base_listed is not True),
    ("draft_hold", lambda facts, _conditions, _now: facts.draft_hold != "none"),
    ("guard", lambda facts, _conditions, _now: facts.guard != "success"),
    ("review2", lambda facts, _conditions, _now: facts.review2 != "clean"),
    ("not_eligible", lambda facts, _conditions, _now: not classed(facts)),  # the reviews have not confirmed it yet
    ("checks", lambda facts, _conditions, _now: facts.checks != "success"),
    ("migrations", lambda facts, _conditions, _now: facts.migrations not in ("success", "undeclared")),
    ("not_mergeable", lambda facts, _conditions, _now: facts.mergeable is not True),
    ("changes_requested", lambda facts, _conditions, _now: facts.changes_requested is not False),
    ("merge_criteria", lambda facts, _conditions, _now: facts.criteria is not True),
    ("protected_path", lambda facts, _conditions, _now: facts.protected is not False),
    ("approvals", lambda facts, conditions, _now: _approvals(facts, conditions)),
    ("named_checks", lambda facts, conditions, _now: bool(conditions.checks) and facts.named_checks != "success"),
    ("quiet_time", _quiet),
)
"""The conditions on the facts, in the order of `REASONS` after `unread` (`not_eligible` twice, module docstring): each
predicate is true while its condition is missing."""


def first_missing(
    facts: Facts | None, conditions: Conditions, now: datetime, *, enabled: bool, account: bool
) -> str | None:
    """The first condition of `REASONS` that is not met, None when the hub may order the merge (module docstring)."""
    if enabled is not True:
        return "workgroup_off"
    if account is not True:
        return "no_merge_account"
    if facts is None:
        return "unread"
    return next((reason for reason, missing in CHECKS if missing(facts, conditions, now)), None)
