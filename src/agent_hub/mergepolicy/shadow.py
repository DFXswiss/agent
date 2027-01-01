"""The shadow comparison of the assessment with the decisions of today (ADR-1658 decision 6): pure, no read, no write.

The legacy decision (`legacy_of`) is the decision of auto-merge on the same facts with the workgroup's switch and
merge account given (`agent_hub.automerge.conditions.first_missing`, `ready_wanted`, `dispatch_wanted`): the
workgroup's own switches decide whether the hub acts, never what a head is, so the comparison leaves them out.

`compare` gives one of three kinds:

- `agree`: both say the same. On the stage `feature` that is exact: the legacy reason is `not_eligible` exactly when
  the assessment's authorization is `person_order`, else it is the assessment's first failing rule (None for
  `merge`), and the wishes to mark ready and to start the light checks are equal. While the changed files of the head
  are not known, auto-merge names a rule of `conditions.BY_FILES` `files_unread` (ADR-4767): the same hold by its true
  name. Without facts both name no merge: the verdict is `unknown` and the legacy reason one of the reasons without
  facts.
- `explained`: the two differ in a way the catalogue `EXPLAINED` names with its record - only where the assessment is
  the stricter or the same in effect (it never merges where the legacy decision refuses).
- `unexplained`: every other difference, and every case in which the assessment would merge a head the legacy
  decision refuses or the legacy decision would merge a head the assessment does not. Enforcement of the assessment
  needs zero of them over the golden corpus and over the shadow records of production (`enforceable`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from agent_hub.automerge.conditions import (
    BY_FILES,
    FILES_UNREAD,
    NOT_ADMIN,
    Conditions,
    Facts,
    beside_author,
    dispatch_wanted,
    first_missing,
    ready_wanted,
)
from agent_hub.mergepolicy.contract import ADR, Assessment

KINDS = ("agree", "explained", "unexplained")
EXPLAINED: Mapping[str, tuple[str, str]] = {
    "release_flow": (
        f"{ADR} decision 4",
        "A release pull request: auto-merge never merges it (release_base); the assessment judges its rules and leaves"
        " the authorization to a person's order.",
    ),
    "main_direct_profile": (
        f"{ADR} decision 5",
        "A pull request into main of a repository without staging, CI or guard: auto-merge never merges it; the"
        " assessment judges it without CI and leaves the authorization to a person's order.",
    ),
    "stage_outside_path": (
        f"{ADR} decision 2",
        "The pair of branches is on no release path of the profile: auto-merge does not merge it either.",
    ),
    "config_unreadable": (
        f"{ADR} decision 2",
        "The trusted .github/pr-guard.json did not read: the assessment waits until it reads; auto-merge does not merge"
        " either, since the hub builds no facts without it.",
    ),
}
"""The differences that are explained, each with the record that decides it and one sentence (module docstring)."""


@dataclass(frozen=True)
class Legacy:
    """The decision of today on the same facts (module docstring)."""

    reason: str | None
    ready: bool
    dispatch: bool


@dataclass(frozen=True)
class Comparison:
    """The comparison of one assessment with the legacy decision: its `kind` (`KINDS`), the code of an explained
    difference (`EXPLAINED`) or `mismatch`, and both sides in short."""

    kind: str
    code: str | None
    verdict: str
    legacy_reason: str | None
    expected_reason: str | None

    def to_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "code": self.code,
            "verdict": self.verdict,
            "legacy_reason": self.legacy_reason,
            "expected_reason": self.expected_reason,
            "record": EXPLAINED[self.code][0] if self.code is not None and self.code in EXPLAINED else None,
        }


def legacy_of(facts: Facts | None, conditions: Conditions, now: datetime, *, unread: str | None = None) -> Legacy:
    """The legacy decision (module docstring); without facts the reason why (`unread`, else `not_read_yet`)."""
    if facts is None:
        return Legacy(unread or "not_read_yet", False, False)
    reason = first_missing(facts, conditions, now, enabled=True, account=True)
    beside = beside_author(facts, conditions, now, reason)
    return Legacy(reason, ready_wanted(facts, conditions, now, reason), dispatch_wanted(facts, beside))


def expected_reason(assessment: Assessment) -> str | None:
    """The legacy reason the assessment of a `feature` head implies (module docstring, `agree`)."""
    if assessment.authorization == "person_order":
        return "not_eligible" if assessment.provenance.get("from_admin") is True else NOT_ADMIN
    unread = any(rule.code == "rules_mixed" and rule.outcome == "unknown" for rule in assessment.rules)
    return FILES_UNREAD if unread and assessment.first_failing in BY_FILES else assessment.first_failing


def _explained(assessment: Assessment, legacy: Legacy) -> str | None:
    """The code of `EXPLAINED` for a difference outside the stage `feature`, None when none fits."""
    if legacy.reason is None or assessment.verdict == "merge":
        return None  # one side would merge and the other not: never explained
    if assessment.stage in ("release_staging", "release_main"):
        return "release_flow"
    if assessment.stage == "main_direct":
        return "main_direct_profile"
    unreadable = assessment.provenance.get("config") == "unreadable"
    if assessment.stage == "unknown" and assessment.verdict == "blocked" and not unreadable:
        return "stage_outside_path"
    if assessment.stage == "unknown" and assessment.verdict == "wait" and unreadable:
        return "config_unreadable"
    return None


def compare(assessment: Assessment, legacy: Legacy) -> Comparison:
    """The comparison of one assessment with the legacy decision on the same facts (module docstring)."""
    if assessment.verdict == "unknown":
        agrees = legacy.reason is not None and not legacy.ready and not legacy.dispatch
        kind = "agree" if agrees else "unexplained"
        return Comparison(kind, None if agrees else "mismatch", "unknown", legacy.reason, legacy.reason)
    if assessment.stage == "feature":
        expected = expected_reason(assessment)
        same = (expected, assessment.ready, assessment.dispatch) == (legacy.reason, legacy.ready, legacy.dispatch)
        kind = "agree" if same else "unexplained"
        return Comparison(kind, None if same else "mismatch", assessment.verdict, legacy.reason, expected)
    code = _explained(assessment, legacy)
    if code is None or legacy.ready or legacy.dispatch:
        return Comparison("unexplained", "mismatch", assessment.verdict, legacy.reason, None)
    return Comparison("explained", code, assessment.verdict, legacy.reason, None)


def summary(comparisons: Iterable[Comparison]) -> dict[str, int]:
    """The count of each kind and of each explained code (`explained:<code>`), for a report."""
    counts: Counter[str] = Counter()
    for comparison in comparisons:
        counts[comparison.kind] += 1
        if comparison.kind == "explained":
            counts[f"explained:{comparison.code}"] += 1
    return dict(sorted(counts.items()))


def enforceable(comparisons: Iterable[Comparison]) -> bool:
    """Whether the assessment may be enforced on these comparisons: at least one, and none `unexplained`."""
    seen = list(comparisons)
    return bool(seen) and all(comparison.kind != "unexplained" for comparison in seen)
