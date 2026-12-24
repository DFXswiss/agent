"""The GitHub approval a release approval orders (ADR-1821 section 7): the hub's side of the device request
`github.release_review`.

GitHub's ruleset of `main` asks for one approving review. The person who approves a release with their approval passkey
gives it with the same act: the browser seals a request to a device that holds the person's credential key and hands it
in with the approval (`POST /v1/workgroups/{wg}/release-approvals`, `review`). The hub never sees the review's content
and never holds the person's GitHub token; the device checks everything itself and submits the review through the
person's own connected account (`agent_runner.github.release_review`).

- `release`: stores the request and thereby releases it to its device, in the transaction in which the approval was
  verified and only when that approval orders the merge. `POST /v1/device-requests` refuses the kind
  (`requests.store.APPROVAL_ONLY`), so no other route creates one. A refused approval stores nothing. The request is
  created before the first audit row of the approval: every other path locks request rows before the audit chain.
- `keep`: ties the request to the release and the merge request it belongs to (`hub.release_review`).
- `record`: the device's outcome, a plain code beside its sealed answer, before the answer's audit row. `given` moves
  the pull request's `changed_at`, so the reader builds its facts anew (a live merge request makes them due first).
- `of_merge`: what the executor waits for (`agent_hub.merging.executor`); `views`: what the release page shows.

A request that ended or expired without an outcome is `review_unanswered`: nobody knows whether a review was written,
and the person may still approve at GitHub by hand, so the executor's bounded wait goes on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.release.text import REPO
from agent_hub.requests import store

Connection = psycopg.Connection[Any]
KIND = store.RELEASE_REVIEW
GIVEN = "given"
FAILURES = frozenset(
    {
        "review_not_connected",
        "review_no_access",
        "review_refused",
        "review_stale",
        "review_invalid",
        "review_unreachable",
    }
)
"""Why the device wrote no review, definitely (`hub.release_review.outcome`)."""
OUTCOMES = FAILURES | {GIVEN}
UNANSWERED = "review_unanswered"
"""No device answered the request in its lifetime (module docstring); never stored."""
OF_MERGE = (
    "SELECT v.outcome, v.outcome_at, coalesce((SELECT (f.facts ->> 'approvals')::integer > 0 FROM hub.core_repo r"
    " JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = m.number AND f.head_sha = m.head_sha"
    " WHERE r.org_id = m.org_id AND r.full_name = m.repo AND r.unlisted_at IS NULL), false)"
    " FROM hub.release_review v JOIN hub.merge_request m ON m.id = v.merge_request_id WHERE v.merge_request_id = %s"
)
"""The review of a merge request and whether the kept facts of its head count an approval: unique keys only."""
VIEWS = (
    "SELECT v.release_id, v.outcome, v.outcome_at, d.state, d.expires_at FROM hub.release_review v"
    " JOIN hub.device_request d ON d.id = v.request_id WHERE v.release_id = ANY(%s)"
)
RECORD = (
    "UPDATE hub.release_review v SET outcome = %s, outcome_at = %s FROM hub.release_request q"
    " WHERE v.request_id = %s AND v.outcome IS NULL AND q.id = v.release_id RETURNING q.org_id, q.number"
)
MOVED = (
    "UPDATE hub.core_pull p SET changed_at = %(at)s FROM hub.core_repo r WHERE r.org_id = %(org)s"
    " AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND p.repo_id = r.id AND p.number = %(number)s"
    " AND (p.changed_at IS NULL OR p.changed_at < %(at)s)"
)


@dataclass(frozen=True)
class Review:
    """The review a merge request waits for: the device's outcome (None: none yet), its time, and whether the facts of
    the head count an approval at GitHub, whoever gave it."""

    outcome: str | None
    at: datetime | None
    approved: bool

    @property
    def failure(self) -> str | None:
        """Why no review came of the request, None once it was given or somebody approved at GitHub."""
        if self.approved or self.outcome == GIVEN:
            return None
        return self.outcome or UNANSWERED


def release(
    connection: Connection, user: UUID, envelope: dict[str, Any], now: datetime, *, slot: UUID
) -> store.RequestRow:
    """Store the sealed request of the approving person and release it to its device (module docstring); `slot` is the
    release request, so the reviews of two releases never replace each other. A request stored before is refused
    (`id_conflict`): it belongs to another approval."""
    created = store.create_request(connection, user, envelope, now, slot=slot, kinds=store.APPROVAL_ONLY)
    if created.replayed:
        raise HubError("id_conflict")
    if created.row.follows:
        raise HubError("params_invalid", detail={"pointers": ["/review/header/follows"]})
    return created.row


def keep(connection: Connection, row: tuple[Any, ...], request: store.RequestRow, now: datetime) -> None:
    """The review of the ordered release request `row` (`approvals._COLUMNS`)."""
    connection.execute(
        "INSERT INTO hub.release_review (release_id, org_id, wg_id, request_id, merge_request_id, person_id, device_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (row[0], row[2], row[3], request.id, row[7], request.user_id, request.device_id, now),
    )


def record(connection: Connection, request: UUID, outcome: str, now: datetime) -> None:
    """The device's outcome of the request (module docstring); the first one stays."""
    found = connection.execute(RECORD, (outcome, now, request)).fetchone()
    if found is not None and outcome == GIVEN:
        connection.execute(MOVED, {"at": now, "org": found[0], "repo": REPO, "number": found[1]})


def of_merge(connection: Connection, merge_request: UUID) -> Review | None:
    """The review the merge request waits for; None when its approval ordered none."""
    row = connection.execute(OF_MERGE, (merge_request,)).fetchone()
    return None if row is None else Review(row[0], row[1], bool(row[2]))


def _state(outcome: str | None, at: datetime | None, state: str, expires: datetime, now: datetime) -> dict[str, Any]:
    if outcome is None:
        if state in store.ACTIVE and expires > now:
            return {"state": "waiting", "reason": None, "at": None}
        return {"state": "refused", "reason": UNANSWERED, "at": None}
    given = outcome == GIVEN
    return {
        "state": GIVEN if given else "refused",
        "reason": None if given else outcome,
        "at": format_time(cast(datetime, at)),
    }


def views(connection: Connection, releases: list[UUID], now: datetime) -> dict[UUID, dict[str, Any]]:
    """The state of the GitHub approval of each release request that ordered one (`github_approval`)."""
    rows = connection.execute(VIEWS, (releases,)).fetchall() if releases else []
    return {row[0]: _state(row[1], row[2], row[3], row[4], now) for row in rows}
