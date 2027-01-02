"""What a stored webhook delivery says of a pull request of a covered repository (ADR-4518).

The relay (`agent_hub.webhooks.relay`) hands every delivery of an owner webhook on, after the core repositories took
theirs. `from_delivery` stores what it carries and makes the pull request due for a full read where it does not carry
all of it:

- `pull_request`: the fields of the payload, so an opened, closed or moved pull request shows at once. A new head has no
  check, no merge state and no review yet. One the hub does not hold is added as well, also an ended one: its first
  full read may be on its way with an older answer, which then finds the row and its `generation` and writes nothing
  (`store.write_read`). Every such write gives the row a new `generation`, the next turn of the area (`store.turn`),
  so a read and a list of GitHub can tell whether a delivery wrote the row since they were asked for. One the hub does
  not hold is never added in a repository of which the hub keeps only what the platform created
  (`agent_hub.pulls.covered.created`).
- a review, a review comment, a comment of a pull request, a check or a status: only the mark for the next read.
- a push needs none: a new head comes with its own `pull_request` delivery, and the reconciliation compares the merge
  states after the base moved.
- `repository` with the action `archived` or `unarchived` (`repository_told`): the repository's rows take GitHub's word
  at once - an archived one is read and counted no more, one that is no longer archived is read anew - and with them
  what the page says of the repositories outside its figures (`shown.keep_outside`). The relay then tells the browsers
  (`agent_hub.webhooks.relay`). The minute job `pulls.covered_repos` compares the same against the list of what the
  installations reach and stays the safety net for a delivery that never came.

A delivery older than what is stored changes nothing. The delivery itself writes to no other table.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.pulls import handoff, shown
from agent_hub.pulls.covered import store
from agent_hub.webhooks.deliveries import MAX_BIGINT, action_of, repo_of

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
    if before is None and repo.only_created:
        return
    if before is not None and before["updated_at"] > fields["updated_at"]:
        return
    values: dict[str, Any] = {name: fields[name] for name in _FIELDS}
    values["generation"] = store.turn(connection)
    if before is not None and before["head_sha"] != fields["head_sha"]:
        values |= store.NO_CHECKS
    elif before is not None and before["base"] != fields["base"]:
        values["mergeable_current"] = False
    values["due_at"] = store.soon(before, now)
    store.put(connection, repo, number, values, before=before, now=now)


def from_delivery(connection: Any, event: str, payload: Mapping[str, Any], now: datetime) -> None:
    """Take over the delivery of `event` in the caller's transaction (module docstring). A name is not the repository:
    a row that keeps GitHub's ID of its repository takes only a delivery of that ID (`store.NAMED`), so a late delivery
    of a repository that had the name before writes no pull request of the one that has it now."""
    full_name = repo_of(payload)
    if full_name is None or event not in {"pull_request", "issue_comment", *READS, *CHECKS}:
        return
    for repo in store.named(connection, full_name, _github_id(payload)):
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


# ------------------------------------------------------------------------------------- a repository GitHub (un)archived

ARCHIVE_ACTIONS: Mapping[str, bool] = {"archived": True, "unarchived": False}
"""The actions of a `repository` delivery that say whether the repository is archived, each with what it says."""
TOLD: LiteralString = (
    "WITH old AS (SELECT c.id, c.state, CASE WHEN %(archived)s AND c.state IN ('covered', 'forbidden') THEN 'archived'"
    " WHEN NOT %(archived)s AND c.state = 'archived' THEN 'covered' ELSE c.state END AS next"
    " FROM hub.covered_repo c WHERE c.full_name = %(name)s"
    " AND (%(github_id)s::bigint IS NULL OR c.github_id IS NULL OR c.github_id = %(github_id)s::bigint)"
    " AND (c.archive_told_at IS NULL OR c.archive_told_at <= %(at)s) ORDER BY c.org_id FOR NO KEY UPDATE)"
    " UPDATE hub.covered_repo c SET archived = %(archived)s, archive_told_at = %(at)s, state = old.next,"
    " due_at = CASE WHEN old.next = old.state THEN c.due_at ELSE %(now)s END,"
    " reconciled_at = CASE WHEN old.next = old.state THEN c.reconciled_at END,"
    " incomplete_since = CASE WHEN old.next = old.state THEN c.incomplete_since END,"
    " read_error = CASE WHEN old.next = old.state THEN c.read_error END,"
    " read_failure = CASE WHEN old.next = old.state THEN c.read_failure END"
    " FROM old WHERE c.id = old.id RETURNING c.org_id, old.next <> old.state"
)
"""GitHub's word of the delivery received at `at` on every row of the repository, one per organization that knows it,
unless a later delivery was taken over already. A row that is read (`covered`, `forbidden`) becomes `archived`, and an
`archived` one `covered`, which starts anew as in `repos.KEEP`: due at once, and counted only after its next complete
reconciliation. A row of another state (`not_installed`, `retired`) keeps it and takes the word for the pass that covers
it again (`repos._state`). `archive_told_at` holds the word against an older list of the installations
(`repos._with`).

The rows are held in the order of their organizations, the one order in which every writer takes the rows of several
repositories: by the organization, then by the name (`created.KEEP_REPO`), and a name has one row per organization. By
the rows' IDs the statement could hold the row of a later organization and wait for that of an earlier one, which a
statement of the job `pulls.covered_created` holds while it waits for the later one (`created.REVIVED`).

They are held with the lock an update takes, not the one of a key change: the statement
changes no key, and the transaction goes on to store the row of the repositories outside the figures
(`shown.keep_outside`). The insert of a pull request, by a delivery or by the registration of a release pull request
(`created.keep`, a request), only needs the row of its repository to stay and so waits for none of this (`store.HOLD`).

A name is not the repository: GitHub gives a renamed or deleted repository's name to another one, and a delivery can
arrive late. So a row that keeps GitHub's ID of its repository takes the word only of a delivery of that ID; a row
without one yet, and a delivery that names none, go by the name."""


def _github_id(payload: Mapping[str, Any]) -> int | None:
    """GitHub's ID of the delivery's repository; None where the payload names none a row could keep."""
    repository = payload.get("repository")
    found = repository.get("id") if isinstance(repository, dict) else None
    return found if type(found) is int and 0 < found <= MAX_BIGINT else None


def repository_told(
    connection: Any, action: str | None, payload: Mapping[str, Any], received: datetime, now: datetime
) -> list[UUID]:
    """Take over a `repository` delivery the hub received at `received`, in the caller's transaction (module docstring):
    the organizations of which a repository changed its state, each with its stored row of the repositories outside the
    figures brought up to date in the same transaction. None for another action, a repository no row names, or one
    whose row keeps another GitHub ID than the delivery's (`TOLD`)."""
    full_name = repo_of(payload)
    archived = ARCHIVE_ACTIONS.get(action or "")
    if full_name is None or archived is None:
        return []
    asked = {"name": full_name, "github_id": _github_id(payload), "archived": archived, "at": received, "now": now}
    rows = connection.execute(TOLD, asked).fetchall()
    changed = sorted({UUID(str(org)) for org, moved in rows if moved}, key=str)
    for org in changed:
        shown.keep_outside(connection, org)
    return changed


def repository_told_safely(
    connection: Any, event: str, payload: Mapping[str, Any], at: datetime, now: datetime
) -> list[UUID]:
    """`repository_told` for a delivery of `event`, in a savepoint: a failure rolls back what it wrote alone and is
    logged, and the job `pulls.covered_repos` brings what the delivery said with the next list of the installations."""
    if event != "repository":
        return []
    try:
        with connection.transaction():
            return repository_told(connection, action_of(payload), payload, at, now)
    except Exception as exc:
        LOG.warning("pulls.covered event=repository failed (%s)", type(exc).__name__)
        return []
