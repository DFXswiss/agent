"""What GitHub itself requires on `main`, the checks and the approving reviews, read in the background (ADR-1821 section
12, amendment of 2026-12-24).

An exception for checks that did not pass is neither stricter nor looser than GitHub: it lifts only what the hub asks on
top of GitHub, never a check GitHub requires, since GitHub would refuse the write of the hub's App, which is on no
bypass list. So the hub has to know what GitHub requires:

- **Read** (`read`, in the job `release.overview`, every pass while a release pull request is open): every page of the
  rules of the branch (`GET /repos/{r}/rules/branches/main`, the rulesets) and the branch itself
  (`GET /repos/{r}/branches/main`, whose `protection` names the contexts of the classic branch protection, which the
  first answer leaves out). Both take the hub's reader App with the permissions it has, as conditional requests.
- **Strict** (`classic`): an answer that does not say what the classic protection requires is no answer
  (`invalid_answer`), also a branch GitHub calls protected while neither a rule nor the protection explains it. The
  bypass lists need an administration permission the App does not have; they are never read and never assumed.
- **Reviews** (`approvals`): the most approving reviews a ruleset asks for. The answer of the branch does not name those
  of a classic protection, so a merge only that one blocks is `github_blocked` (`release.merge_word`).
- **Kept** (`hub.release_overview.required`, `approvals_required`, `rules_read_at`): the names and the count with the
  time they were read; a failed read keeps its code and leaves them to age out, as the release facts do.
- **Used** (`kept`): only within `facts.MAX_AGE` of the read; without them no exception holds (`github_rules_unread`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.mergepolicy.inputs import RULE_PAGES, required_contexts
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.release import facts
from agent_hub.release.text import BRANCH, REPO

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.release")
RULES_PATH = f"/repos/{REPO}/rules/branches/{BRANCH}"
BRANCH_PATH = f"/repos/{REPO}/branches/{BRANCH}"
OFF = "off"
"""The enforcement level of a classic protection that requires no check; every other one requires its contexts of the
App, also `non_admins`, since the App is no administrator."""
INVALID = "invalid_answer"
REVIEW_RULE = "pull_request"
"""The type of a ruleset's rule that asks for approving reviews."""
_KEEP = (
    "INSERT INTO hub.release_overview (org_id, number, required, approvals_required, rules_read_at) VALUES (%(org)s,"
    " %(number)s, %(required)s::text[], %(approvals)s, %(now)s) ON CONFLICT (org_id, number) DO UPDATE SET"
    " required = EXCLUDED.required, approvals_required = EXCLUDED.approvals_required,"
    " rules_read_at = EXCLUDED.rules_read_at, rules_error = NULL, rules_error_at = NULL"
)
_FAILED = (
    "INSERT INTO hub.release_overview (org_id, number, rules_error, rules_error_at) VALUES (%(org)s, %(number)s,"
    " %(code)s, %(now)s) ON CONFLICT (org_id, number) DO UPDATE SET rules_error = EXCLUDED.rules_error,"
    " rules_error_at = EXCLUDED.rules_error_at"
)
KEPT = (
    "SELECT required, approvals_required, rules_read_at FROM hub.release_overview WHERE org_id = %s AND number = %s"
)
"""What is kept of one release pull request, by the primary key."""


@dataclass(frozen=True)
class Rules:
    """The names of the checks GitHub requires on `main` (contexts, sorted), how many approving reviews its rulesets ask
    for, and when the hub read them."""

    required: tuple[str, ...]
    approvals: int
    read_at: datetime


def _names(values: object) -> set[str]:
    if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
        raise ValueError("contexts out of form")
    return set(values)


def classic(branch: object, *, ruled: bool) -> tuple[str, ...]:
    """The contexts the classic protection of the branch requires, from GitHub's answer of the branch; `ruled`: a
    ruleset has a rule for it. `ValueError` for an answer that does not tell (module docstring)."""
    if not isinstance(branch, dict) or branch.get("name") != BRANCH or type(branch.get("protected")) is not bool:
        raise ValueError("branch out of form")
    protection = branch.get("protection")
    checks = protection.get("required_status_checks") if isinstance(protection, dict) else None
    if not isinstance(protection, dict) or type(protection.get("enabled")) is not bool or not isinstance(checks, dict):
        raise ValueError("protection out of form")
    if branch["protected"] and not protection["enabled"] and not ruled:
        raise ValueError("a protection that is not shown")
    level, listed = checks.get("enforcement_level"), checks.get("checks", [])
    if not isinstance(level, str) or not level or not isinstance(listed, list):
        raise ValueError("required checks out of form")
    named = _names([item.get("context") if isinstance(item, dict) else None for item in listed])
    found = _names(checks.get("contexts")) | named
    return () if level == OFF else tuple(sorted(found))


def approvals(rules: Sequence[Any]) -> int:
    """The most approving reviews a rule `REVIEW_RULE` of `rules` asks for, 0 without one; `ValueError` for a rule that
    does not name its number."""
    most = 0
    for rule in rules:
        if isinstance(rule, dict) and rule.get("type") == REVIEW_RULE:
            parameters = rule.get("parameters")
            count = parameters.get("required_approving_review_count") if isinstance(parameters, dict) else None
            if type(count) is not int or count < 0:
                raise ValueError("required reviews out of form")
            most = max(most, count)
    return most


async def read(github: Any) -> tuple[tuple[str, ...], int]:
    """The names of every check GitHub requires on `main` now and the number of approving reviews (module docstring),
    with the hub's REST read `github` (`automerge.hubfacts.AppRead`); `GitHubAppError` when an answer does not read or
    is out of form."""
    rules = await github.items(RULES_PATH, max_pages=RULE_PAGES)
    branch = await github.get(BRANCH_PATH)
    found: tuple[tuple[str, ...], int] | None = None
    try:
        names = {*required_contexts(rules), *classic(branch, ruled=bool(rules))}
        found = tuple(sorted(names)), approvals(rules)
    except ValueError:
        LOG.warning("release.overview: GitHub's rules of the release branch are out of form")
    if found is None:
        raise GitHubAppError(INVALID)
    return found


def kept(connection: Connection, org: UUID, number: int, now: datetime) -> Rules | None:
    """What GitHub requires as the hub holds it, None without a read within `facts.MAX_AGE`."""
    row = connection.execute(KEPT, (org, number)).fetchone()
    if row is None or row[2] is None or row[2] < now - facts.MAX_AGE:
        return None
    return Rules(tuple(row[0]), int(row[1]), row[2])


def run_pass(
    pool: Any,
    clock: Callable[[], datetime],
    guard: Any,
    github: Any,
    pulls: Sequence[tuple[UUID, int]],
    *,
    run: Callable[[Any], tuple[tuple[str, ...], int]],
) -> int:
    """Read the rules once and keep them for every release pull request of `pulls`; the number kept. Nothing is asked
    while the App's budget is low: the names age out, and no exception holds until the next read."""
    if not pulls or guard.state(clock().timestamp()) != "ok":
        return 0
    asked = clock()  # the age counts from before the request, never from its answer
    try:
        required, reviews = run(read(github))
    except GitHubAppError as error:
        for org, number in pulls:
            with transaction(pool) as connection:
                connection.execute(_FAILED, {"org": org, "number": number, "code": error.code, "now": clock()})
        LOG.warning("release.overview: the rules of the release branch did not read code=%s", error.code)
        return 0
    for org, number in pulls:
        with transaction(pool) as connection:
            kept_now = {"required": list(required), "approvals": reviews, "now": asked}
            connection.execute(_KEEP, {"org": org, "number": number, **kept_now})
    return len(pulls)
