"""The mirror's fact tables and their order rules (ADR-2032 S3a; github-request-inventory.md section 4.1).

`apply(connection, facts, delivery, now)` writes the facts of one stored delivery (`agent_hub.ghmirror.facts.Facts`) in
the caller's transaction, with a fixed number of statements per kind of fact, each by GitHub's identifier through a
primary key or a unique index (`STATEMENTS`). A row's `written_at` is the delivery's `received_at`, so the same
deliveries in the same order write the same rows (`agent_hub.ghmirror.projections` rebuilds them so):

- a repository, a pull request and a comment are read with their order key (`FIND_*`, `FOR UPDATE`) and written
  (`WRITE_*`) only when `decide` says so and no guard refuses the fact; a write of a new row or of a newer fact closes
  the open reasons of the object (`CLOSE`), and a tie or a refusal reads them (`FIND_OPEN`) to open its reason only
  once; a comment's write also writes its A38 review record (`WRITE_REVIEW`) or ends one it no longer holds
  (`END_REVIEW`);
- a pull request event is inserted once (`ADD_EVENT`, the unique index `gh_pull_event_once` makes a second hook's
  copy nothing - and so an identical action of the same actor in the same second is one row);
- the labels a pull request or a `label` `created` names are inserted when they are new (`ADD_LABELS`, one statement
  for all of them); a `label` `edited` or `deleted` is read and written like a repository (`FIND_LABEL`,
  `WRITE_LABEL`), in the order of the deliveries, since a label object carries no time: of two renames of one label
  delivered out of order the later delivery wins, which only the import of S3c and the anchor of S7 correct.

**Order rules** (`decide`): a comment or label marked deleted is final and a delivery that deletes one wins over
every other one; a repository follows its time alone - GitHub restores a deleted repository under the same ID, so a
newer fact that is no deletion opens it again, and at the same time a deletion wins. Else the newer `as_of` wins and an
older one changes nothing; at the same `as_of` the same digest is the same fact (two hooks, a redelivery) and writes
nothing, and a different digest is a tie: the larger digest is kept, so every order of the deliveries ends in the same
row, and the object gets the reason `tie` in `hub.gh_sync_reason`, which a newer fact closes (the synchronizer of later
packages reads such an object once).

**Guards** (`_refusal`): every hooked owner's deliveries are projected, and GitHub's IDs are global, so a fact that
would write a row is refused, with a reason for its object instead of the row, when

- its `as_of` lies more than `FUTURE_MARGIN` after the delivery's `received_at` (cause `future`): such a time would
  block the row against every true fact;
- the stored row of a pull request, a comment or a label names another repository (cause `foreign`, detail
  `repository_id`);
- it names another owner of a stored repository and the delivery is no `repository` `transferred` (cause `foreign`,
  detail `owner_id`);
- it deletes and the delivery came through no `owner` hook of the row's repository's owner (`hub.github_hook`; an
  `app` hook speaks for every owner that installed its App, and its `owner` names the App's account; cause `foreign`,
  detail `hook`).

The first fact of an object the mirror does not hold yet has no stored row to be compared with and is taken as it
comes; the labels a pull request names are inserted only when its fact is not refused.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.ghmirror.facts import CommentFact, Facts, LabelFact, PullFact, RepoFact, fact_digest

INSERT, REPLACE, SKIP, TIE_KEPT, TIE_WRITTEN = "insert", "replace", "skip", "tie_kept", "tie_written"
"""The decisions of `decide`: a new row, a newer fact over an older one, nothing, and a tie whose kept row stays or is
replaced by the larger digest."""
WRITES = frozenset({INSERT, REPLACE, TIE_WRITTEN})
TIES = frozenset({TIE_KEPT, TIE_WRITTEN})
FUTURE_MARGIN = timedelta(minutes=5)
"""How far a fact's time may lie after its delivery's arrival (GitHub's clock against the hub's) before it is
refused."""


@dataclass(frozen=True)
class Found:
    """The order key of a stored row: its `as_of` (None for a label, ordered by its delivery), digest and deletion, the
    repository it belongs to, and for a repository its owner."""

    as_of: datetime | None
    digest: bytes
    deleted: bool
    repository_id: int
    owner_id: int | None = None
    owner_login: str | None = None


@dataclass(frozen=True)
class Delivery:
    """The stored delivery whose facts are applied: its `seq`, its arrival (`received_at`, the rows' `written_at`) and
    the owner of the `owner` hook it came through (`hub.github_hook.owner`; None for an `app` hook or a hook the hub
    does not hold)."""

    seq: int
    received_at: datetime
    hook_owner: str | None


def decide(found: Found | None, as_of: datetime | None, digest: bytes, deleted: bool, *, reopens: bool = False) -> str:
    """The order rule of the module docstring for an incoming fact against the stored row `found`; `reopens` for a
    repository, which a newer fact opens again."""
    if found is None:
        return INSERT
    newer = None if found.as_of is None or as_of is None or as_of == found.as_of else as_of > found.as_of
    if newer is not None and (reopens or not (found.deleted or deleted)):
        return REPLACE if newer else SKIP
    if found.deleted or deleted:
        return SKIP if found.deleted else REPLACE
    if digest == found.digest:
        return SKIP
    if found.as_of is None:
        return REPLACE  # a label: the later delivery
    return TIE_WRITTEN if digest > found.digest else TIE_KEPT


FIND_REPO = "SELECT as_of, fact_digest, deleted, id, owner_id, owner_login FROM hub.gh_repo WHERE id = %s FOR UPDATE"
WRITE_REPO = (
    "INSERT INTO hub.gh_repo (id, owner_id, owner_login, full_name, private, fork, archived, default_ref, deleted,"
    " fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " 'delivery') ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id, owner_login = EXCLUDED.owner_login,"
    " full_name = EXCLUDED.full_name, private = EXCLUDED.private, fork = EXCLUDED.fork, archived = EXCLUDED.archived,"
    " default_ref = EXCLUDED.default_ref, deleted = EXCLUDED.deleted, fact_digest = EXCLUDED.fact_digest,"
    " seq = EXCLUDED.seq, as_of = EXCLUDED.as_of, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
FIND_PULL = "SELECT as_of, fact_digest, false, repository_id FROM hub.gh_pull WHERE id = %s FOR UPDATE"
WRITE_PULL = (
    "INSERT INTO hub.gh_pull (id, repository_id, number, state, merged, draft, author_id, author_login, head_ref,"
    " head_sha, head_repository_id, base_ref, base_sha, label_ids, labels, created_at, closed_at, merged_at, merged_by,"
    " merge_sha, auto_merge, declared_class, declared_switches, text_seq, text_digest, fact_digest, seq, as_of,"
    " written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " %s, %s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id) DO UPDATE SET repository_id ="
    " EXCLUDED.repository_id, number = EXCLUDED.number, state = EXCLUDED.state, merged = EXCLUDED.merged, draft ="
    " EXCLUDED.draft, author_id = EXCLUDED.author_id, author_login = EXCLUDED.author_login, head_ref ="
    " EXCLUDED.head_ref, head_sha = EXCLUDED.head_sha, head_repository_id = EXCLUDED.head_repository_id, base_ref ="
    " EXCLUDED.base_ref, base_sha = EXCLUDED.base_sha, label_ids = EXCLUDED.label_ids, labels = EXCLUDED.labels,"
    " created_at = EXCLUDED.created_at, closed_at = EXCLUDED.closed_at, merged_at = EXCLUDED.merged_at, merged_by ="
    " EXCLUDED.merged_by, merge_sha = EXCLUDED.merge_sha, auto_merge = EXCLUDED.auto_merge, declared_class ="
    " EXCLUDED.declared_class, declared_switches = EXCLUDED.declared_switches, text_seq = EXCLUDED.text_seq,"
    " text_digest = EXCLUDED.text_digest, fact_digest = EXCLUDED.fact_digest, seq = EXCLUDED.seq, as_of ="
    " EXCLUDED.as_of, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
ADD_EVENT = (
    "INSERT INTO hub.gh_pull_event (id, pull_id, repository_id, number, action, at, actor_id, actor_login, detail,"
    " seq, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'delivery')"
    " ON CONFLICT (pull_id, action, at, actor_id, detail) DO NOTHING"
)
ADD_LABELS = (
    "INSERT INTO hub.gh_label (id, repository_id, name, color, deleted, fact_digest, seq, written_at, source)"
    " SELECT t.id, %s, t.name, t.color, false, t.digest, %s, %s, 'delivery'"
    " FROM unnest(%s::bigint[], %s::text[], %s::text[], %s::bytea[]) AS t(id, name, color, digest)"
    " ON CONFLICT (id) DO NOTHING"
)
FIND_LABEL = "SELECT NULL::timestamptz, fact_digest, deleted, repository_id FROM hub.gh_label WHERE id = %s FOR UPDATE"
WRITE_LABEL = (
    "INSERT INTO hub.gh_label (id, repository_id, name, color, deleted, fact_digest, seq, written_at, source)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id) DO UPDATE SET repository_id ="
    " EXCLUDED.repository_id, name = EXCLUDED.name, color = EXCLUDED.color, deleted = EXCLUDED.deleted, fact_digest ="
    " EXCLUDED.fact_digest, seq = EXCLUDED.seq, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
FIND_COMMENT = "SELECT as_of, fact_digest, deleted, repository_id FROM hub.gh_comment WHERE id = %s FOR UPDATE"
WRITE_COMMENT = (
    "INSERT INTO hub.gh_comment (id, repository_id, number, target, author_id, author_login, created_at, deleted,"
    " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id) DO UPDATE SET repository_id = EXCLUDED.repository_id, number ="
    " EXCLUDED.number, target = EXCLUDED.target, author_id = EXCLUDED.author_id, author_login ="
    " EXCLUDED.author_login, created_at = EXCLUDED.created_at, deleted = EXCLUDED.deleted, text_seq ="
    " EXCLUDED.text_seq, text_digest = EXCLUDED.text_digest, fact_digest = EXCLUDED.fact_digest, seq = EXCLUDED.seq,"
    " as_of = EXCLUDED.as_of, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
WRITE_REVIEW = (
    "INSERT INTO hub.gh_a38_review (id, repository_id, number, run, head_sha, outcome, defects, model, blocks_merge,"
    " author_login, at, ended, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " false, %s, %s, %s, 'delivery') ON CONFLICT (id) DO UPDATE SET repository_id = EXCLUDED.repository_id, number ="
    " EXCLUDED.number, run = EXCLUDED.run, head_sha = EXCLUDED.head_sha, outcome = EXCLUDED.outcome, defects ="
    " EXCLUDED.defects, model = EXCLUDED.model, blocks_merge = EXCLUDED.blocks_merge, author_login ="
    " EXCLUDED.author_login, at = EXCLUDED.at, ended = false, seq = EXCLUDED.seq, as_of = EXCLUDED.as_of, written_at ="
    " EXCLUDED.written_at, source = EXCLUDED.source"
)
END_REVIEW = (
    "UPDATE hub.gh_a38_review SET ended = true, seq = %s, as_of = %s, written_at = %s, source = 'delivery'"
    " WHERE id = %s AND NOT ended"
)
CLOSE = (
    "UPDATE hub.gh_sync_reason SET closed_at = %s, closed_seq = %s"
    " WHERE kind = %s AND object_id = %s AND closed_at IS NULL"
)
OPEN = (
    "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, detail, seq, opened_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)
FIND_OPEN = "SELECT cause FROM hub.gh_sync_reason WHERE kind = %s AND object_id = %s AND closed_at IS NULL"
RECORD = (
    "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, detail, seq, opened_at, closed_at,"
    " closed_seq) VALUES (%s, 'delivery', %s, %s, %s, %s, %s, %s, %s, %s)"
)
STATEMENTS = (
    FIND_REPO,
    WRITE_REPO,
    FIND_PULL,
    WRITE_PULL,
    ADD_EVENT,
    ADD_LABELS,
    FIND_LABEL,
    WRITE_LABEL,
    FIND_COMMENT,
    WRITE_COMMENT,
    WRITE_REVIEW,
    END_REVIEW,
    CLOSE,
    OPEN,
    FIND_OPEN,
    RECORD,
)
"""Every statement of the projector's writes; `tests/platform/hub/ghmirror/test_timing.py` times each of them."""


@dataclass(frozen=True)
class Subject:
    """The object a reason names: its kind, GitHub's identifier (None for a delivery) and its repository."""

    kind: str
    object_id: int | None = None
    repository_id: int | None = None


def open_reason(
    connection: Any, subject: Subject, cause: str, seq: int, now: datetime, *, detail: str | None = None
) -> None:
    """Record a reason of `hub.gh_sync_reason` (appended; closed once by a newer fact, `CLOSE`)."""
    reason = UUID(uuid7(int(now.timestamp() * 1000)))
    connection.execute(OPEN, (reason, subject.kind, subject.object_id, subject.repository_id, cause, detail, seq, now))


def record_reason(
    connection: Any, subject: Subject, cause: str, seq: int, now: datetime, *, detail: str | None = None
) -> None:
    """Record the reason of a delivery whose object cannot be read (kind `delivery`): an event, closed as it is
    recorded, so it is in no gauge of open reasons and nothing closes it later; it is counted with the delivery's
    outcome in `hub.gh_count`."""
    reason = UUID(uuid7(int(now.timestamp() * 1000)))
    connection.execute(RECORD, (reason, subject.object_id, subject.repository_id, cause, detail, seq, now, now, seq))


def note_reason(
    connection: Any, subject: Subject, cause: str, seq: int, now: datetime, *, detail: str | None = None
) -> None:
    """The reason of a delivery the projector could not apply: recorded closed for a delivery whose object cannot be
    read (`record_reason`), else opened for the object unless it has an open one of the same cause."""
    if subject.kind == "delivery":
        record_reason(connection, subject, cause, seq, now, detail=detail)
    elif cause not in open_causes(connection, subject):
        open_reason(connection, subject, cause, seq, now, detail=detail)


@dataclass
class Applied:
    """What `apply` did: the tables in which it opened a tie's reason (counted `tie` by table)."""

    ties: list[str] = field(default_factory=list)


def _row(connection: Any, statement: str, key: int) -> Found | None:
    found = connection.execute(statement, (key,)).fetchone()
    if found is None:
        return None
    return Found(found[0], bytes(found[1]), bool(found[2]), int(found[3]), *found[4:])


TABLES = {"repository": "gh_repo", "pull": "gh_pull", "label": "gh_label", "comment": "gh_comment"}
"""The table of each kind of object a tie is counted by (`hub.gh_count`, outcome `tie`)."""


def open_causes(connection: Any, subject: Subject) -> set[str]:
    """The causes of the open reasons of an object (`FIND_OPEN`, the partial index `gh_sync_reason_open`)."""
    return {str(row[0]) for row in connection.execute(FIND_OPEN, (subject.kind, subject.object_id)).fetchall()}


@dataclass(frozen=True)
class _Step:
    """The context of one fact's write: the connection, the delivery, the time of the reasons and what was done."""

    connection: Any
    delivery: Delivery
    now: datetime
    applied: Applied
    record: bool
    """False for the rebuild (`agent_hub.ghmirror.projections`): the rows only, no reason, event or count."""

    def open_once(self, subject: Subject, cause: str, detail: str | None = None) -> bool:
        """Open a reason of `cause` unless the object has an open one; whether it opened one."""
        if not self.record or cause in open_causes(self.connection, subject):
            return False
        open_reason(self.connection, subject, cause, self.delivery.seq, self.now, detail=detail)
        return True

    def settle(self, subject: Subject, decision: str) -> None:
        """The reasons of one decision: a tie opens one - none while the object has an open one, so a second hook's
        copy of the losing fact neither opens nor counts a second -, and a fact written as new or newer closes the
        open ones of the object."""
        if decision in TIES:
            if self.open_once(subject, "tie"):
                self.applied.ties.append(TABLES[subject.kind])
        elif decision in (INSERT, REPLACE) and self.record:
            self.connection.execute(CLOSE, (self.now, self.delivery.seq, subject.kind, subject.object_id))


def _refusal(
    step: _Step,
    found: Found | None,
    as_of: datetime | None,
    repository_id: int,
    *,
    deleted: bool = False,
    owner: str | None = None,
) -> tuple[str, str] | None:
    """The guard of the module docstring that refuses a fact (cause and detail), None when none does; `owner` is the
    login of the owner of the row's repository a deletion is checked against."""
    if as_of is not None and as_of > step.delivery.received_at + FUTURE_MARGIN:
        return "future", "as_of"
    if found is not None and found.repository_id != repository_id:
        return "foreign", "repository_id"
    if deleted and (owner is None or step.delivery.hook_owner != owner):
        return "foreign", "hook"
    return None


def _guarded(step: _Step, subject: Subject, decision: str, refusal: tuple[str, str] | None) -> bool:
    """Whether the fact is written: a refused one opens its reason instead (once), a skipped one does nothing."""
    if decision == SKIP:
        return False
    if refusal is not None:
        step.open_once(subject, *refusal)
        return False
    return True


def _repo(step: _Step, repo: RepoFact, transferred: bool) -> str | None:
    """Write a repository's fact; the login of its owner as the mirror holds it after the fact."""
    digest = fact_digest(repo)
    found = _row(step.connection, FIND_REPO, repo.id)
    decision = decide(found, repo.as_of, digest, repo.deleted, reopens=True)
    held = repo.owner_login if found is None else found.owner_login
    refusal = _refusal(step, found, repo.as_of, repo.id, deleted=repo.deleted, owner=held)
    if refusal is None and found is not None and found.owner_id != repo.owner_id and not transferred:
        refusal = ("foreign", "owner_id")
    subject = Subject("repository", repo.id, repo.id)
    if not _guarded(step, subject, decision, refusal):
        return held
    if decision in WRITES:
        step.connection.execute(
            WRITE_REPO,
            (
                repo.id,
                repo.owner_id,
                repo.owner_login,
                repo.full_name,
                repo.private,
                repo.fork,
                repo.archived,
                repo.default_ref,
                repo.deleted,
                digest,
                step.delivery.seq,
                repo.as_of,
                step.delivery.received_at,
            ),
        )
    step.settle(subject, decision)
    return repo.owner_login if decision in WRITES else held


def _pull(step: _Step, pull: PullFact) -> bool:
    """Write a pull request's fact; whether a guard refuses it (then neither its event nor its labels are kept)."""
    digest = fact_digest(pull)
    found = _row(step.connection, FIND_PULL, pull.id)
    decision = decide(found, pull.as_of, digest, False)
    subject = Subject("pull", pull.id, pull.repository_id)
    refusal = _refusal(step, found, pull.as_of, pull.repository_id)
    if not _guarded(step, subject, decision, refusal):
        return refusal is not None
    seq = step.delivery.seq
    if decision in WRITES:
        step.connection.execute(
            WRITE_PULL,
            (
                pull.id,
                pull.repository_id,
                pull.number,
                pull.state,
                pull.merged,
                pull.draft,
                pull.author_id,
                pull.author_login,
                pull.head_ref,
                pull.head_sha,
                pull.head_repository_id,
                pull.base_ref,
                pull.base_sha,
                list(pull.label_ids),
                list(pull.labels),
                pull.created_at,
                pull.closed_at,
                pull.merged_at,
                pull.merged_by,
                pull.merge_sha,
                pull.auto_merge,
                pull.declared_class,
                list(pull.declared_switches),
                seq,
                pull.text_digest,
                digest,
                seq,
                pull.as_of,
                step.delivery.received_at,
            ),
        )
    step.settle(subject, decision)
    return False


def _labels(step: _Step, labels: tuple[LabelFact, ...]) -> None:
    """The labels a pull request or a `label` `created` names, inserted when new (their changes come with `label`
    `edited` and `deleted`)."""
    step.connection.execute(
        ADD_LABELS,
        (
            labels[0].repository_id,
            step.delivery.seq,
            step.delivery.received_at,
            [entry.id for entry in labels],
            [entry.name for entry in labels],
            [entry.color for entry in labels],
            [fact_digest(entry) for entry in labels],
        ),
    )


def _label(step: _Step, entry: LabelFact, owner: str | None) -> None:
    digest = fact_digest(entry)
    found = _row(step.connection, FIND_LABEL, entry.id)
    decision = decide(found, None, digest, entry.deleted)
    subject = Subject("label", entry.id, entry.repository_id)
    refusal = _refusal(step, found, None, entry.repository_id, deleted=entry.deleted, owner=owner)
    if not _guarded(step, subject, decision, refusal):
        return
    # a label has no time, so it knows no tie: a decision that is no skip writes (`decide`)
    step.connection.execute(
        WRITE_LABEL,
        (
            entry.id,
            entry.repository_id,
            entry.name,
            entry.color,
            entry.deleted,
            digest,
            step.delivery.seq,
            step.delivery.received_at,
        ),
    )
    step.settle(subject, decision)


def _comment(step: _Step, comment: CommentFact, owner: str | None) -> None:
    digest = fact_digest(comment)
    found = _row(step.connection, FIND_COMMENT, comment.id)
    decision = decide(found, comment.as_of, digest, comment.deleted)
    subject = Subject("comment", comment.id, comment.repository_id)
    refusal = _refusal(step, found, comment.as_of, comment.repository_id, deleted=comment.deleted, owner=owner)
    if not _guarded(step, subject, decision, refusal):
        return
    seq, written = step.delivery.seq, step.delivery.received_at
    if decision in WRITES:
        step.connection.execute(
            WRITE_COMMENT,
            (
                comment.id,
                comment.repository_id,
                comment.number,
                comment.target,
                comment.author_id,
                comment.author_login,
                comment.created_at,
                comment.deleted,
                seq,
                comment.text_digest,
                digest,
                seq,
                comment.as_of,
                written,
            ),
        )
        review = comment.review
        if review is None:
            step.connection.execute(END_REVIEW, (seq, comment.as_of, written, comment.id))
        else:
            step.connection.execute(
                WRITE_REVIEW,
                (
                    comment.id,
                    comment.repository_id,
                    comment.number,
                    review.run,
                    review.head_sha,
                    review.outcome,
                    review.defects,
                    review.model,
                    review.blocks_merge,
                    comment.author_login,
                    comment.created_at,
                    seq,
                    comment.as_of,
                    written,
                ),
            )
    step.settle(subject, decision)


def apply(connection: Any, found: Facts, delivery: Delivery, now: datetime, *, record: bool = True) -> Applied:
    """Write the facts of `delivery` (module docstring); `now` is the time of the reasons it opens or closes. Without
    `record` (the rebuild) only the rows of the class `projection` are written: no reason, no event, no tie counted."""
    step = _Step(connection, delivery, now, Applied(), record)
    owner = None if found.repo is None else _repo(step, found.repo, found.transferred)
    refused = found.pull is not None and _pull(step, found.pull)
    if found.labels and not refused:
        _labels(step, found.labels)
    if found.label is not None:
        _label(step, found.label, owner)
    if found.pull_event is not None and not refused and record:
        event = found.pull_event
        connection.execute(
            ADD_EVENT,
            (
                UUID(uuid7(int(now.timestamp() * 1000))),
                event.pull_id,
                event.repository_id,
                event.number,
                event.action,
                event.at,
                event.actor_id,
                event.actor_login,
                event.detail,
                delivery.seq,
                delivery.received_at,
            ),
        )
    if found.comment is not None:
        _comment(step, found.comment, owner)
    return step.applied
