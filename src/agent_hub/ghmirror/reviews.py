"""What a stored delivery of a pull request review, a review comment or a review thread says to the mirror (ADR-2032
S3b; plan section 4.1). Pure functions, no database.

`read(event, payload)` gives the one fact of a delivery of `EVENTS` beside S3a's repository fact
(`agent_hub.ghmirror.facts.Facts`), for the actions `ACTIONS` names, while the switch `github_mirror` is on; any other
action is skipped and counted by its name, as S3a counts it. Only the fields a reader of the hub reads of today are
kept; a text, a line, a diff and every URL are no facts:

- **`pull_request_review`** `submitted`, `edited` and `dismissed` (`PullReviewFact`, `hub.gh_review`): the review's
  ID, its pull request (by its repository and number: these events carry a reduced pull request, webhook-facts.md cap
  13), its author, its state as GitHub's list of a pull request's reviews names it (upper case), the
  commit it reviewed and its submission time - what `agent_hub.automerge.rules.reviews.review_of` and
  `agent_runner.github.merge._review` read of a review. Its order is the submission time, and a dismissal is final
  (`agent_hub.ghmirror.store.decide`, as a deletion), since GitHub keeps the submission time of a dismissed review;
  the state of a `dismissed` is its action, whatever its state field holds.
- **`pull_request_review_comment`** `created`, `edited` and `deleted` and **`pull_request_review_thread`** `resolved`
  and `unresolved` (`ThreadFact`, `hub.gh_review_thread`): the review thread the comment or the thread names, by the ID
  of its first comment - a comment's own ID when it answers none, else the comment it answers (`in_reply_to_id`, which
  GitHub sets to the thread's first comment) -, its pull request and, of a thread event, its resolution, which is the
  action (webhook-facts.md cap 14: a thread payload carries no time of it): what the
  guard's rule of open review threads (`agent_cli.a38_review.unresolved_thread_reasons`) needs to know of a thread
  before it reads its comments.

A payload of these events that lacks a field the mirror needs raises `Missing` with the field's path, for the object it
names (`named`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.ghmirror.facts import ACTION_RE, Facts, _id, _need, _number, _obj, _sha, _text, _time, repository

ACTIONS: Mapping[str, frozenset[str]] = {
    "pull_request_review": frozenset({"submitted", "edited", "dismissed"}),
    "pull_request_review_comment": frozenset({"created", "edited", "deleted"}),
    "pull_request_review_thread": frozenset({"resolved", "unresolved"}),
}
"""The events of the reviews and their documented actions (webhook-facts.md section B)."""
EVENTS = frozenset(ACTIONS)
REVIEW, THREAD = "pull_review", "review_thread"
"""The kinds of object of the reviews' reasons (`hub.gh_sync_reason.kind`)."""
LOGIN_BYTES = 100
STATE_RE = re.compile(r"[A-Z_]{1,32}")
"""A review's state as GitHub's list of a pull request's reviews names it (`APPROVED`, `CHANGES_REQUESTED`,
`COMMENTED`, `DISMISSED`, `PENDING`)."""
DISMISSED = "DISMISSED"


@dataclass(frozen=True)
class PullReviewFact:
    """An ordinary review of a pull request (`hub.gh_review`)."""

    id: int
    repository_id: int
    number: int
    author_id: int | None
    author_login: str | None
    state: str
    commit_id: str | None
    as_of: datetime
    """The submission time (`submitted_at`), the order of the review's facts."""

    @property
    def dismissed(self) -> bool:
        return self.state == DISMISSED


@dataclass(frozen=True)
class ThreadFact:
    """A review thread (`hub.gh_review_thread`), by the ID of its first comment."""

    id: int
    repository_id: int
    number: int
    resolution: str | None
    """`resolved` or `unresolved` of a thread event; None of a review comment, which tells only that the thread
    exists."""


def _state(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    upper = value.upper()
    return upper if STATE_RE.fullmatch(upper) else None


def _root(entry: object) -> int | None:
    """The thread a review comment belongs to: its own ID when it answers none, else the comment it answers."""
    item = _obj(entry)
    answered = item.get("in_reply_to_id")
    return _id(item.get("id")) if answered is None else _id(answered)


def _thread_root(payload: Mapping[str, Any]) -> int | None:
    """The thread a `pull_request_review_thread` names: the one thread all its comments belong to, else None."""
    comments = _obj(payload.get("thread")).get("comments")
    roots = {_root(entry) for entry in comments} if isinstance(comments, list) else set()
    return roots.pop() if len(roots) == 1 else None


def _number_of(payload: Mapping[str, Any], kind: str, object_id: int) -> int:
    """The number of the pull request a payload names; the reduced pull request of these events (webhook-facts.md cap
    13) is named by its repository and number."""
    return int(_need(_number(_obj(payload.get("pull_request")).get("number")), "pull_request.number", kind, object_id))


def _review(payload: Mapping[str, Any], repository_id: int, action: str) -> PullReviewFact:
    item = _obj(payload.get("review"))
    review_id = int(_need(_id(item.get("id")), "review.id"))

    def need(value: Any, field: str) -> Any:
        return _need(value, f"review.{field}", REVIEW, review_id)

    user, commit = _obj(item.get("user")), item.get("commit_id")
    # a dismissal's state is its action, as a thread event's resolution is (`_thread`): no state field turns it into
    # another state, and one that cannot be read still dismisses the review
    state = DISMISSED if action == "dismissed" else need(_state(item.get("state")), "state")
    return PullReviewFact(
        review_id,
        repository_id,
        _number_of(payload, REVIEW, review_id),
        _id(user.get("id")),
        _text(user.get("login"), LOGIN_BYTES),
        state,
        None if commit is None else need(_sha(commit), "commit_id"),
        need(_time(item.get("submitted_at")), "submitted_at"),
    )


def _comment_thread(payload: Mapping[str, Any], repository_id: int) -> ThreadFact:
    item = _obj(payload.get("comment"))
    _need(_id(item.get("id")), "comment.id")
    root = int(_need(_root(item), "comment.in_reply_to_id"))
    return ThreadFact(root, repository_id, _number_of(payload, THREAD, root), None)


def _thread(payload: Mapping[str, Any], repository_id: int, action: str) -> ThreadFact:
    root = int(_need(_thread_root(payload), "thread.comments"))
    return ThreadFact(root, repository_id, _number_of(payload, THREAD, root), action)


def named(event: str, payload: Mapping[str, Any]) -> tuple[str, int | None, int | None]:
    """What a delivery of `EVENTS` names as far as its payload can be read (`agent_hub.ghmirror.facts.named`): the kind
    and ID of its object (`delivery` and None when it names none readable) and its repository's ID."""
    repository_id = _id(_obj(payload.get("repository")).get("id"))
    if event == "pull_request_review":
        found, kind = _id(_obj(payload.get("review")).get("id")), REVIEW
    elif event == "pull_request_review_comment":
        found, kind = _root(payload.get("comment")), THREAD
    else:
        found, kind = _thread_root(payload), THREAD
    return (kind, found, repository_id) if found is not None else ("delivery", None, repository_id)


def read(event: str, payload: Mapping[str, Any]) -> Facts:
    """The facts of one delivery of `EVENTS` (module docstring); `Missing` for a payload without a field it needs."""
    action = payload.get("action")
    repo = repository(payload)
    if not isinstance(action, str) or action not in ACTIONS[event]:
        name = action if isinstance(action, str) and ACTION_RE.fullmatch(action) else "unknown"
        return Facts(repo=repo, skipped=f"{event}.{name}")
    found = _need(repo, "repository")
    if event == "pull_request_review":
        return Facts(repo=found, pull_review=_review(payload, found.id, action), edited=action == "edited")
    if event == "pull_request_review_comment":
        return Facts(repo=found, thread=_comment_thread(payload, found.id))
    return Facts(repo=found, thread=_thread(payload, found.id, action))
