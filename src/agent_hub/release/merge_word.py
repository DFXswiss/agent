"""Why GitHub does not merge the head of the release pull request, in the hub's own reasons (ADR-1821 section 12).

The merge assessment knows one rule here, `not_mergeable`: GitHub does not call the head `clean`. For the governed
release the hub keeps GitHub's two answers apart (`hubfacts.GITHUB_MERGE`), and `reasons` tells what they mean, so the
page, the approval route and the merge executor never claim a conflict that does not exist:

- `mergeable` false, or the word `dirty`: a conflict (`not_mergeable`).
- `mergeable` null, no kept answer or a word the hub does not know: unknown (`github_unclear`).
- `clean` and `unstable`: GitHub merges the head. `unstable` says that a check it does not require did not pass; the
  checks themselves are judged by `release.exception`.
- `blocked`: a rule of GitHub holds the merge. The hub names what it can prove: the missing approving review
  (`review_missing`), a check GitHub requires that did not pass (the checks' own refusal says it,
  `github_requires_checks`), a review that asks for changes or a draft (blockers of their own); else `github_blocked`.
- `behind`: GitHub wants the head brought up to date with `main` first (`github_behind`); `draft`: a draft.

Nothing here lifts a reason; `review_missing` is one condition of its own.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from agent_hub.automerge.hubfacts import GITHUB_MERGE
from agent_hub.release.rules import Rules

CONFLICT = "not_mergeable"
UNCLEAR = "github_unclear"
BLOCKED = "github_blocked"
BEHIND = "github_behind"
DRAFT = "draft"
CHANGES = "changes_requested"
REVIEW = "review_missing"
MERGES = frozenset({"clean", "unstable"})
"""GitHub's words for a head it merges."""


def review_missing(facts: Mapping[str, Any], rules: Rules | None) -> bool:
    """The head has fewer approving reviews of people who may write the repository (the kept fact `approvals`, of
    exactly this head) than GitHub requires on `main`; false without a fresh read of its rules."""
    given = facts.get("approvals")
    return rules is not None and (given if type(given) is int else 0) < rules.approvals


def _blocked(facts: Mapping[str, Any], others: Collection[str], checks: bool, rules: Rules | None) -> tuple[str, ...]:
    if review_missing(facts, rules):
        return (REVIEW,)
    return () if checks or {CHANGES, DRAFT} & set(others) else (BLOCKED,)


def reasons(
    facts: Mapping[str, Any], *, others: Collection[str], checks: bool, rules: Rules | None
) -> tuple[str, ...]:
    """Why GitHub does not merge the head (module docstring), empty when it does or when another reason says it already:
    `others` are the failing rules of the assessment, `checks` that a check GitHub requires did not pass."""
    kept = facts.get(GITHUB_MERGE)
    answer = kept if isinstance(kept, Mapping) else {}
    mergeable, state = answer.get("mergeable"), answer.get("state")
    if mergeable is False or state == "dirty":
        return (CONFLICT,)
    if mergeable is not True:
        return (UNCLEAR,)
    if state == "blocked":
        return _blocked(facts, others, checks, rules)
    named = {"behind": BEHIND, "draft": DRAFT}
    return () if state in MERGES else (named.get(str(state), UNCLEAR),)
