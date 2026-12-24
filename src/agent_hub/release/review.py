"""The GitHub approval a release approval orders (ADR-1821 section 7): the hub's side of the device request
`github.release_review`.

GitHub's ruleset of `main` asks for one approving review. The person who approves a release with their approval passkey
gives it with the same act: the browser seals a request to the central executor (ADR-538) and hands it in with the
approval (`POST /v1/workgroups/{wg}/release-approvals`, `review`). The hub never sees the review's content and never
holds the person's GitHub token; the central executor checks everything itself and submits the review through the
person's own connected account (`agent_runner.github.release_review`). No other device takes the request, neither of the
platform nor of an organization (`requests.store.CENTRAL_ONLY`).

- `release`: stores the request and thereby releases it to the executor, in the transaction in which the approval was
  verified and only when that approval orders the merge. `POST /v1/device-requests` refuses the kind
  (`requests.store.APPROVAL_ONLY`), so no other route creates one. A refused approval stores nothing. The request is
  created before the first audit row of the approval: every other path locks request rows before the audit chain.
- `keep`: ties the request to the release and the merge request it belongs to (`hub.release_review`).
- `record`: the executor's outcome, a plain code beside its sealed answer, before the answer's audit row. `given` moves
  the pull request's `changed_at`, so the reader builds its facts anew (a live merge request makes them due first).
- `of_merge`: what the merge waits for (`agent_hub.merging.executor`); `views`: what the release page shows.

A request that ended or expired without an outcome is `review_unanswered`: nobody knows whether a review was written,
and the person may still approve at GitHub by hand, so the bounded wait of the merge goes on. The same holds when the
approval ordered no review (an older browser, no central executor online).

**Again after a failure.** A merge request that was refused for want of the review (`RENEWABLE`) does not use the
release request up: while the text is valid and nothing moved, the person fixes the cause and approves the same text
again with a new gesture (`approvals.approve`). That approval orders a new merge request, and `keep` puts its review in
the place of the last one; the row history keeps the earlier one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.automerge import release_hold
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.merging.policy import APPROVALS_MISSING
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
"""Why the central executor wrote no review, definitely (`hub.release_review.outcome`)."""
OUTCOMES = FAILURES | {GIVEN}
UNANSWERED = "review_unanswered"
"""The request ended or expired without an outcome (module docstring); never stored."""
RENEWABLE = FAILURES | {UNANSWERED, APPROVALS_MISSING}
"""The reasons of a refused merge request after which the same release text may be approved again (module docstring)."""
RENEWS = "SELECT 1 FROM hub.merge_request WHERE id = %s AND state = 'refused' AND reason = ANY(%s)"
OF_MERGE = (
    "SELECT v.release_id IS NOT NULL, v.outcome, v.outcome_at, coalesce((f.facts ->> 'approvals')::integer > 0, false),"
    f" f.facts ->> '{release_hold.KEY}'"
    " FROM hub.merge_request m LEFT JOIN hub.release_review v ON v.merge_request_id = m.id"
    " LEFT JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo AND r.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = m.number AND f.head_sha = m.head_sha"
    " WHERE m.id = %s"
)
"""The review of a merge request, and what the kept facts of its head say about the approval: unique keys only."""
VIEWS = (
    "SELECT v.release_id, v.outcome, v.outcome_at, d.state, d.expires_at FROM hub.release_review v"
    " JOIN hub.release_request q ON q.id = v.release_id AND q.merge_request_id = v.merge_request_id"
    " JOIN hub.device_request d ON d.id = v.request_id WHERE v.release_id = ANY(%s)"
)
"""The reviews of the releases' present merge requests: an approval given again without one shows none."""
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
    """The review a merge request waits for: whether its approval ordered one, its outcome (None: none yet),
    its time, whether the facts of the head count an approval at GitHub, whoever gave it, and what those facts say about
    GitHub's hold (`agent_hub.automerge.release_hold`, None: nothing of the review)."""

    ordered: bool
    outcome: str | None
    at: datetime | None
    approved: bool
    hold: str | None

    @property
    def failure(self) -> str | None:
        """Why no review came, None once it was given or somebody approved at GitHub."""
        if self.approved or self.outcome == GIVEN:
            return None
        return self.outcome or (UNANSWERED if self.ordered else APPROVALS_MISSING)


def release(
    connection: Connection, user: UUID, envelope: dict[str, Any], now: datetime, *, slot: UUID, root_key: bytes
) -> store.RequestRow:
    """Store the sealed request of the approving person and release it to the central executor it is sealed to (module
    docstring; any other device is refused, `requests.store.require_central`, judged by the platform root key
    `root_key`); `slot` is the release request, so the reviews of two releases never replace each other. A request
    stored before is refused (`id_conflict`): it belongs to another approval."""
    created = store.create_request(
        connection, user, envelope, now, slot=slot, root_key=root_key, kinds=store.APPROVAL_ONLY
    )
    if created.replayed:
        raise HubError("id_conflict")
    if created.row.follows:
        raise HubError("params_invalid", detail={"pointers": ["/review/header/follows"]})
    return created.row


def keep(connection: Connection, row: tuple[Any, ...], request: store.RequestRow, now: datetime) -> None:
    """The review of the ordered release request `row` (`approvals._COLUMNS`), in the place of the one of a merge
    request that was refused for want of its review (module docstring)."""
    connection.execute(
        "INSERT INTO hub.release_review (release_id, org_id, wg_id, request_id, merge_request_id, person_id, device_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (release_id) DO UPDATE SET"
        " request_id = EXCLUDED.request_id, merge_request_id = EXCLUDED.merge_request_id,"
        " person_id = EXCLUDED.person_id, device_id = EXCLUDED.device_id, outcome = NULL, outcome_at = NULL,"
        " created_at = EXCLUDED.created_at",
        (row[0], row[2], row[3], request.id, row[7], request.user_id, request.device_id, now),
    )


def record(connection: Connection, request: UUID, outcome: str, now: datetime) -> None:
    """The executor's outcome of the request (module docstring); the first one stays."""
    found = connection.execute(RECORD, (outcome, now, request)).fetchone()
    if found is not None and outcome == GIVEN:
        reread(connection, found[0], found[1], now)


def reread(connection: Connection, org: UUID, number: int, now: datetime) -> None:
    """Make the reader build the facts of the release pull request anew: it changed at `now` as far as the hub knows."""
    connection.execute(MOVED, {"at": now, "org": org, "repo": REPO, "number": number})


def renews(connection: Connection, merge_request: UUID) -> bool:
    """Whether the merge request ended refused for want of the review, so the release may be approved again (module
    docstring)."""
    return connection.execute(RENEWS, (merge_request, sorted(RENEWABLE))).fetchone() is not None


def of_merge(connection: Connection, merge_request: UUID) -> Review:
    """The review the merge request of origin `release` waits for, also when its approval ordered none."""
    return Review(*cast(tuple[Any, ...], connection.execute(OF_MERGE, (merge_request,)).fetchone()))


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
