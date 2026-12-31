"""What a stored webhook delivery says of a pull request of a covered repository (ADR-4518).

The relay (`agent_hub.webhooks.relay`) hands every delivery of an owner webhook on, after the core repositories took
theirs. `from_delivery` stores what it carries and makes the pull request due for a full read where it does not carry
all of it:

- `pull_request`: the fields of the payload, so an opened, closed or moved pull request shows at once. A new head has no
  check, no merge state and no review yet. One the hub does not hold is added only while it is open, and never in a
  repository of which the hub keeps only what the platform created (`agent_hub.pulls.covered.created`).
- a review, a review comment, a comment of a pull request, a check or a status: only the mark for the next read.
- a push needs none: a new head comes with its own `pull_request` delivery, and the reconciliation compares the merge
  states after the base moved.

A delivery older than what is stored changes nothing. The delivery itself writes to no other table.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from agent_hub.pulls import handoff
from agent_hub.pulls.covered import store
from agent_hub.webhooks.deliveries import repo_of

LOG = logging.getLogger("agent_hub.pulls")
CHECKS = frozenset({"check_run", "check_suite", "status"})
READS = frozenset({"pull_request_review", "pull_request_review_comment"})
_FIELDS = (
    "title",
    "author",
    "draft",
    "labels",
    "state",
    "base",
    "head",
    "head_sha",
    "created_at",
    "updated_at",
    "merged_at",
    "closed_at",
)


def _commented(payload: Mapping[str, Any]) -> int | None:
    """The number of the pull request an `issue_comment` is of; None for a comment of an issue."""
    issue = payload.get("issue")
    if not isinstance(issue, dict) or not issue.get("pull_request"):
        return None
    return handoff.pull_number({"pull_request": issue})


def _pull_request(connection: Any, repo: store.Repo, payload: Mapping[str, Any], now: datetime) -> None:
    number, fields = handoff.pull_number(payload), handoff.pull_fields(payload)
    if number is None:
        return
    if fields is None:  # a field is missing or no value the row keeps: the read brings the whole pull request
        store.mark(connection, repo, [number], now)
        return
    before = store.found(connection, repo, number)
    if before is None and (fields["state"] != "open" or repo.only_created):
        return
    if before is not None and before["updated_at"] > fields["updated_at"]:
        return
    values: dict[str, Any] = {name: fields[name] for name in _FIELDS}
    if before is not None and before["head_sha"] != fields["head_sha"]:
        values |= store.NO_CHECKS
    elif before is not None and before["base"] != fields["base"]:
        values["mergeable_current"] = False
    values["due_at"] = store.soon(before, now)
    store.put(connection, repo, number, values, before=before, now=now)


def from_delivery(connection: Any, event: str, payload: Mapping[str, Any], now: datetime) -> None:
    """Take over the delivery of `event` in the caller's transaction (module docstring)."""
    full_name = repo_of(payload)
    if full_name is None or event not in {"pull_request", "issue_comment", *READS, *CHECKS}:
        return
    for repo in store.named(connection, full_name):
        if event == "pull_request":
            _pull_request(connection, repo, payload, now)
        elif event in CHECKS:
            check = handoff.check_of(event, payload)
            if check is not None:
                store.mark_head(connection, repo, check.head_sha, now)
        else:
            number = _commented(payload) if event == "issue_comment" else handoff.pull_number(payload)
            if number is not None:
                store.mark(connection, repo, [number], now)


def from_delivery_safely(connection: Any, event: str, payload: Mapping[str, Any], seq: int, now: datetime) -> None:
    """`from_delivery` in a savepoint: a failure rolls back what it wrote alone and is logged. The delivery stays
    stored and handed on, and the reconciliation brings what it said."""
    try:
        with connection.transaction():
            from_delivery(connection, event, payload, now)
    except Exception as exc:
        LOG.warning("pulls.covered event=%s seq=%d failed (%s)", event, seq, type(exc).__name__)
