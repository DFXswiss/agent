"""Why GitHub does not report the release pull request as cleanly mergeable while only its required approving review is
missing (ADR-1821 section 7).

GitHub answers `mergeable_state` `blocked` for every unmet rule of the base - a missing review, a missing or red
required check, any other protection - and the kept fact `mergeable` is true only for `clean` and for an `unstable` the
hub's own statuses alone cause (`agent_hub.automerge.hubfacts._mergeable`), never for `blocked`. So a release pull
request without its review is `not_mergeable` for the merge assessment, exactly as one that is held by something else.
The build keeps beside it, under `KEY` and only for `BASES`, what the merge executor needs to tell the missing review
apart (`agent_hub.merging.executor._review_wait`):

- `REVIEW`: GitHub computed a merge without a conflict and answers `blocked`, every rule of the base is of a type
  this module knows (`KNOWN_RULES`), and fewer approvals of the head count than the rules require.
- `RULE` and the type: a rule of the base is of a type this module does not know, so nobody knows what it asks: the
  release is refused, with this value as the reason, and never waits for its review.
- `SETTLING`: GitHub has not computed the merge yet (`mergeable` null), or an approval of the head is younger than
  `SETTLE_SECONDS` and GitHub still answers `blocked`: it may not have taken the approval into account yet.

Nothing else is kept: a conflict (`dirty`, `mergeable` false), `behind`, rules that do not read, and a head that stays
`blocked` although its approvals count (an unresolved conversation, for example) refuse as before, each with its true
reason (`agent_hub.release.merge_word`). `unstable` holds no merge of GitHub; the checks behind it are judged by
`agent_hub.release.exception`. The state of the required checks is no part of this fact: a missing, pending
or red one fails the assessment's own rules `checks` and `release_gate`.

The fact changes no other decision: `hubfacts.facts_of` leaves it out of auto-merge's facts and key. Besides a merge
request of origin `release` only the release page and the approval route read it, to name the missing review
(`agent_hub.release.merge_word`)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from agent_hub.automerge.rules.read import is_holding
from agent_hub.mergepolicy.inputs import RULE_PAGES
from agent_hub.pulls.github_app import GitHubAppError

KEY = "review_hold"
"""The key of the fact in the kept facts of a head (`hub.core_pull_facts.facts`)."""
BASES = frozenset({("dfxswiss/agent", "main")})
"""The bases a release approval merges into (`agent_hub.release.text`), by repository (lower case) and base."""
REVIEW = "review"
SETTLING = "settling"
OWN = frozenset({REVIEW, SETTLING})
"""The values that say the review alone holds the merge."""
RULE = "rule_"
"""The prefix of the value that names a rule type the hub does not know; the value is the reason of the refused merge
request (`hub.merge_request.reason`: lower-case letters and `_`, at most 40)."""
SETTLE_SECONDS = 120
"""How long after an approval GitHub may still answer `blocked` without another protection holding the merge."""
REVIEW_RULE = "pull_request"
KNOWN_RULES = frozenset({"creation", "deletion", "non_fast_forward", REVIEW_RULE, "required_status_checks"})
"""The rule types whose effect on this merge the hub knows: the first three hold no merge of a pull request, the last
one is judged by `release_gate`. A rule of any other type may be what blocks the merge."""


def unknown_rule(rules: list[Any]) -> str | None:
    """The first rule type of the base, by name, that the hub does not know, as `RULE` and the type; None without one
    (a rule that names no type is out of form, `required_approvals`)."""
    kinds = {rule.get("type") for rule in rules if isinstance(rule, dict)}
    unknown = sorted(kind for kind in kinds - KNOWN_RULES if isinstance(kind, str))
    return (RULE + re.sub(r"[^a-z_]", "_", unknown[0].lower()))[:40] if unknown else None


def required_approvals(rules: list[Any]) -> int | None:
    """The most approving reviews a rule of the base requires; None when a rule is out of form or of another type."""
    found = 0
    for rule in rules:
        kind = rule.get("type") if isinstance(rule, dict) else None
        if kind not in KNOWN_RULES:
            return None
        if kind == REVIEW_RULE:
            parameters = rule.get("parameters")
            count = parameters.get("required_approving_review_count") if isinstance(parameters, dict) else None
            if type(count) is not int:
                return None
            found = max(found, count)
    return found


def _recent(reviews: list[Any], head: str, since: datetime) -> bool:
    """Whether an approval of `head` was submitted after `since`."""
    for review in reviews:
        if isinstance(review, dict) and (review.get("state"), review.get("commit_id")) == ("APPROVED", head):
            try:
                if datetime.fromisoformat(str(review.get("submitted_at"))) > since:
                    return True
            except (TypeError, ValueError):  # no time, or one without a zone
                continue
    return False


async def hold(
    read: Any, repo: str, number: int, pull: Mapping[str, Any], head: str, *, base: str, approvals: int, now: datetime
) -> str | None:
    """The fact `KEY` of the pull request (module docstring), None when there is none; `approvals` are the counted
    approvals of the head (`hubfacts.build`)."""
    mergeable, state = pull.get("mergeable"), pull.get("mergeable_state")
    if (repo.lower(), base) not in BASES or mergeable is False:
        return None
    if mergeable is None or state == "unknown":
        return SETTLING
    if state != "blocked":
        return None
    return await _blocked(read, repo, number, head, base=base, approvals=approvals, now=now)


async def _blocked(
    read: Any, repo: str, number: int, head: str, *, base: str, approvals: int, now: datetime
) -> str | None:
    """What holds a merge without a conflict that GitHub answers `blocked` for (`hold`)."""
    try:
        rules = await read.items(f"/repos/{repo}/rules/branches/{base}", max_pages=RULE_PAGES)
        unknown = unknown_rule(rules)
        if unknown is not None:
            return unknown
        required = required_approvals(rules)
        if required is None:
            return None
        if approvals < required:
            return REVIEW
        reviews = await read.items(f"/repos/{repo}/pulls/{number}/reviews")
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    return SETTLING if _recent(reviews, head, now - timedelta(seconds=SETTLE_SECONDS)) else None


async def fact(
    read: Any,
    repo: str,
    number: int,
    pull: Mapping[str, Any],
    head: str,
    *,
    base: str,
    facts: Mapping[str, Any],
    now: datetime,
) -> dict[str, str]:
    """The fact `KEY` to keep beside `facts` (`mergeable`, `approvals` of the same build), empty when there is none."""
    if facts["mergeable"]:
        return {}
    found = await hold(read, repo, number, pull, head, base=base, approvals=facts["approvals"], now=now)
    return {} if found is None else {KEY: found}
