"""The kept facts of a head across a review record the hub stored itself (ADR-695, addendum of 2027-01-02: the hub
merges in the moment the last merge condition is met).

Incident of 2027-01-02 (DFXswiss/backend#7637): Review 2 was recorded at 19:24:43 UTC as the last condition and the
merge was written at 19:35:04. The record's row of `hub.core_review` moves `hub.core_pull.changed_at`
(`agent_hub.records.store.decide_review`), so the kept facts of the head were older than its newest change
(`hubfacts.fresh`) and every decision answered `not_read_yet` until the reader had read the pull request at GitHub
and built them anew - while GitHub's rate budget was low, for minutes. Yet a review record changes nothing a build
reads: while the switch `records_decide` is on, Review 1, Review 2, the confirmed class and the end of a person's
draft hold are read from the review columns and the records at each decision (`review_columns.reviews_of`), never from
the facts. So the facts of the head are as true after the record as before it.

- **Seen in the record's transaction** (`seen`, one statement by the pull request's key, its row locked as the caller
  holds it already): the row's `changed_at` right before the review row is written, and a digest of what the hub holds
  of the pull request and of the checks of its head (`STATE`).
- **Carried after the commit** (`carry`, in the job `automerge.record_decide`, never in the request): under the lock of
  the head's commit (`sync.lock_head`, which every writer of a check of the head holds for its whole transaction) and
  the pull request's row, in the one lock order of `agent_hub.pulls.locks`, the facts take the row's `changed_at` as
  the time they are built after (`CARRY`) only when each of these holds; else nothing is written and the build decides
  as before:
  - the facts are of exactly the record's head, without a failure, and knew the row's `changed_at` right before the
    record (`before`): nothing older waits for a build;
  - the row's `changed_at` is the time of the record's own review row: nothing moved it since;
  - the digest is the one the record's transaction saw. A writer that read its time before the record and committed
    after it moves no `changed_at` (its time is the older one), but it changes what the digest covers: a check of the
    head, or the pull request's state, draft, head, base, merge state, CI, title or labels. The two locks make sure
    such a writer has committed when the digest is read again.

Nothing is decided here and no condition of a merge is read here: the decision that follows is the one every other
path takes (`hubdecide.decide_finished`), on the same facts and the same review columns.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.pulls.sync import lock_head

Connection = Any
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)

STATE: LiteralString = (
    "SELECT p.changed_at, md5(concat_ws('|', p.state, p.draft::text, p.head_sha, p.base, coalesce(p.mergeable, '-'),"
    " coalesce(p.mergeable_current::text, '-'), coalesce(p.ci, '-'), md5(coalesce(p.title, '')),"
    " md5(coalesce(p.labels::text, '')),"
    " (SELECT coalesce(string_agg(concat_ws(':', c.kind, c.workflow, c.name, c.status, coalesce(c.conclusion, '-')),"
    " ',' ORDER BY c.kind, c.workflow, c.name), '') FROM hub.core_check c"
    " WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha)))"
    " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s FOR NO KEY UPDATE OF p"
)
"""The row's `changed_at` and the digest of what the hub holds of the pull request and of the checks of its head
(module docstring): the row by its key (`core_pull_repo_id_number_key`), the checks of the head by one range of their
unique key. The review columns, the class and `merge_ready` are left out: the record itself writes them."""
CARRY: LiteralString = (
    "UPDATE hub.core_pull_facts f SET source_read_at = p.changed_at FROM hub.core_pull p"
    " WHERE p.repo_id = f.repo_id AND p.number = f.number AND f.repo_id = %(repo)s AND f.number = %(number)s"
    " AND p.state = 'open' AND p.head_sha = %(head)s AND f.head_sha = p.head_sha AND f.failure IS NULL"
    " AND f.source_read_at >= %(before)s AND f.source_read_at < p.changed_at"
    " AND EXISTS (SELECT 1 FROM hub.core_review v WHERE v.record_id = %(record)s AND v.read_at = p.changed_at)"
)
"""The facts of the record's head are built after the row's newest change, which is the record's own review row
(module docstring); both rows by their keys, the review row by `core_review_record`."""


@dataclass(frozen=True)
class Seen:
    """What the transaction of a review record saw of its pull request right before it wrote the review row."""

    record: UUID
    head: str
    before: datetime
    """The row's `changed_at` then."""
    digest: str
    """`STATE`'s digest then."""

    def ids(self) -> dict[str, UUID | int | str]:
        """The values as identifiers of a signal (`agent_hub.signals`: UUIDs, integers and identifier text)."""
        return {
            "record": self.record,
            "head": self.head,
            "before_us": (self.before - _EPOCH) // _US,
            "digest": self.digest,
        }


def of_ids(ids: Any) -> Seen | None:
    """`Seen` of the identifiers of a signal (`Seen.ids`); None when it carries none or they are out of form."""
    try:
        before = _EPOCH + int(ids["before_us"]) * _US
        return Seen(UUID(str(ids["record"])), str(ids["head"]), before, str(ids["digest"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def seen(connection: Connection, repo: UUID, number: int, record: UUID, head: str) -> Seen | None:
    """What the record's transaction sees of the pull request before it writes the review row (`STATE`); None for a
    pull request the hub does not keep. A row nothing changed yet has no `changed_at`: no facts are older than that, so
    it counts as the beginning of time."""
    row = connection.execute(STATE, (repo, number)).fetchone()
    if row is None:
        return None
    return Seen(record, head, row[0] or _EPOCH, str(row[1]))


def carry(connection: Connection, repo: UUID, number: int, found: Seen) -> bool:
    """Keep the facts of the record's head for the time of the record (module docstring, "Carried after the commit"),
    in the caller's transaction, which is no request's; whether they were kept."""
    lock_head(connection, repo, found.head)
    row = connection.execute(STATE, (repo, number)).fetchone()
    if row is None or str(row[1]) != found.digest:
        return False
    values = {"repo": repo, "number": number, "head": found.head, "before": found.before, "record": found.record}
    return bool(connection.execute(CARRY, values).rowcount)
