"""GitHub's pull request reviews for auto-merge (ADR-1316 P5): copies of `agent_runner.github.automerge.
changes_requested`, `agent_runner.reviews.criteria.approvals_of` and the reading of one review of
`agent_runner.github.merge._review`, compared by `tests/platform/hub/automerge/rules/test_reviews_parity.py`.

A review is `(author, state, commit_id)`, oldest first.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

DECISIVE = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
"""The review states that replace an author's earlier one; `COMMENTED` and `PENDING` change nothing."""
MAX_APPROVALS = 100
WRITE_ROLES = frozenset({"admin", "maintain", "write"})
STATE_RE = re.compile(r"^[A-Z_]{1,32}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}(\[bot\])?$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
TIME_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?Z$"
)
MAX_GITHUB_ID = 9_007_199_254_740_991

Review = tuple[str | None, str, str | None]


def changes_requested(reviews: Iterable[Review]) -> bool:
    """A `CHANGES_REQUESTED` that is still its author's newest decisive review; an author GitHub names none counts on
    its own."""
    newest: dict[str, str] = {}
    for author, state, _commit in reviews:
        if state in DECISIVE:
            newest[author or ""] = state
    return "CHANGES_REQUESTED" in newest.values()


def approvals_of(reviews: Iterable[Review], head_sha: str) -> frozenset[str]:
    """The accounts whose newest review of `head_sha` approved it."""
    newest: dict[str, str] = {}
    for author, state, commit in reviews:
        if author is not None and commit == head_sha:
            newest[author] = state
    return frozenset(author for author, state in newest.items() if state == "APPROVED")


def _text(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("out of form")
    return value


def review_of(raw: object) -> Review | None:
    """One review of `GET /pulls/{n}/reviews` as `(author, state, commit_id)` (`merge._review`): None for a review any
    field of which is out of form - a user that is no object, a login, state, commit, submission time or ID out of
    form; a review without a user, commit or submission time keeps None for it."""
    if not isinstance(raw, dict):
        return None
    try:
        user = raw.get("user")
        if user is not None and not isinstance(user, dict):
            raise ValueError("user")
        login = user.get("login") if isinstance(user, dict) else None
        author = None if login is None else _text(login, LOGIN_RE)
        state = _text(raw.get("state"), STATE_RE)
        commit = None if raw.get("commit_id") is None else _text(raw.get("commit_id"), SHA_RE)
        if raw.get("submitted_at") is not None:
            _text(raw.get("submitted_at"), TIME_RE)
        ident = raw.get("id")
        if not isinstance(ident, int) or isinstance(ident, bool) or not 1 <= ident <= MAX_GITHUB_ID:
            raise ValueError("id")
    except ValueError:
        return None
    return author, state, commit


def writes(permission: object) -> bool:
    """Whether an answer of `GET /collaborators/{login}/permission` names write, maintain or admin."""
    data: Mapping[str, Any] = permission if isinstance(permission, Mapping) else {}
    return data.get("role_name") in WRITE_ROLES or data.get("permission") in WRITE_ROLES
