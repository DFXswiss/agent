"""The mirror's fact tables and their order rules (ADR-2032 S3a; github-request-inventory.md section 4.1).

`apply(connection, facts, seq, now)` writes the facts of one delivery (`agent_hub.ghmirror.facts.Facts`) in the
caller's transaction, with a fixed number of statements per kind of fact, each by GitHub's identifier through a primary
key or a unique index (`STATEMENTS`):

- a repository, a pull request and a comment are read with their order key (`FIND_*`, `FOR UPDATE`) and written
  (`WRITE_*`) only when `decide` says so; a write of a new row or of a newer fact closes the open reasons of the
  object (`CLOSE`), and a tie reads them (`FIND_OPEN`) to open its reason only once; a comment's write also writes
  its A38 review record (`WRITE_REVIEW`) or ends one it no longer holds (`END_REVIEW`);
- a pull request event is inserted once (`ADD_EVENT`, the unique index `gh_pull_event_once` makes a second hook's
  copy nothing);
- the labels a pull request or a `label` `created` names are inserted when they are new (`ADD_LABELS`, one statement
  for all of them); a `label` `edited` or `deleted` is read and written like a repository (`FIND_LABEL`,
  `WRITE_LABEL`), in the order of the deliveries, since a label object carries no time: of two renames of one label
  delivered out of order the later delivery wins, which only the import of S3c and the anchor of S7 correct.

**Order rules** (`decide`): a row marked deleted is final; a delivery that deletes wins over every other one; else the
newer `as_of` wins and an older one changes nothing; at the same `as_of` the same digest is the same fact (two hooks,
a redelivery) and writes nothing, and a different digest is a tie: the larger digest is kept, so every order of the
deliveries ends in the same row, and the object gets the reason `tie` in `hub.gh_sync_reason`, which a newer fact
closes (the synchronizer of later packages reads such an object once).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.ghmirror.facts import CommentFact, Facts, LabelFact, PullFact, RepoFact, fact_digest

INSERT, REPLACE, SKIP, TIE_KEPT, TIE_WRITTEN = "insert", "replace", "skip", "tie_kept", "tie_written"
"""The decisions of `decide`: a new row, a newer fact over an older one, nothing, and a tie whose kept row stays or is
replaced by the larger digest."""
WRITES = frozenset({INSERT, REPLACE, TIE_WRITTEN})
TIES = frozenset({TIE_KEPT, TIE_WRITTEN})


@dataclass(frozen=True)
class Found:
    """The order key of a stored row: its `as_of` (None for a label, ordered by its delivery), digest and deletion."""

    as_of: datetime | None
    digest: bytes
    deleted: bool


def decide(found: Found | None, as_of: datetime | None, digest: bytes, deleted: bool) -> str:
    """The order rule of the module docstring for an incoming fact against the stored row `found`."""
    if found is None:
        return INSERT
    if found.deleted or deleted:
        return SKIP if found.deleted else REPLACE
    if found.as_of is not None and as_of is not None and as_of != found.as_of:
        return REPLACE if as_of > found.as_of else SKIP
    if digest == found.digest:
        return SKIP
    if found.as_of is None:
        return REPLACE  # a label: the later delivery
    return TIE_WRITTEN if digest > found.digest else TIE_KEPT


FIND_REPO = "SELECT as_of, fact_digest, deleted FROM hub.gh_repo WHERE id = %s FOR UPDATE"
WRITE_REPO = (
    "INSERT INTO hub.gh_repo (id, owner_id, owner_login, full_name, private, fork, archived, default_ref, deleted,"
    " fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " 'delivery') ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id, owner_login = EXCLUDED.owner_login,"
    " full_name = EXCLUDED.full_name, private = EXCLUDED.private, fork = EXCLUDED.fork, archived = EXCLUDED.archived,"
    " default_ref = EXCLUDED.default_ref, deleted = EXCLUDED.deleted, fact_digest = EXCLUDED.fact_digest,"
    " seq = EXCLUDED.seq, as_of = EXCLUDED.as_of, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
FIND_PULL = "SELECT as_of, fact_digest, false FROM hub.gh_pull WHERE id = %s FOR UPDATE"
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
FIND_LABEL = "SELECT NULL::timestamptz, fact_digest, deleted FROM hub.gh_label WHERE id = %s FOR UPDATE"
WRITE_LABEL = (
    "INSERT INTO hub.gh_label (id, repository_id, name, color, deleted, fact_digest, seq, written_at, source)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id) DO UPDATE SET repository_id ="
    " EXCLUDED.repository_id, name = EXCLUDED.name, color = EXCLUDED.color, deleted = EXCLUDED.deleted, fact_digest ="
    " EXCLUDED.fact_digest, seq = EXCLUDED.seq, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
FIND_COMMENT = "SELECT as_of, fact_digest, deleted FROM hub.gh_comment WHERE id = %s FOR UPDATE"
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


@dataclass
class Applied:
    """What `apply` did: the tables in which it settled a tie (counted `tie` by table)."""

    ties: list[str]


def _row(connection: Any, statement: str, key: int) -> Found | None:
    found = connection.execute(statement, (key,)).fetchone()
    return None if found is None else Found(found[0], bytes(found[1]), bool(found[2]))


TABLES = {"repository": "gh_repo", "pull": "gh_pull", "label": "gh_label", "comment": "gh_comment"}
"""The table of each kind of object a tie is counted by (`hub.gh_count`, outcome `tie`)."""


def open_causes(connection: Any, subject: Subject) -> set[str]:
    """The causes of the open reasons of an object (`FIND_OPEN`, the partial index `gh_sync_reason_open`)."""
    return {str(row[0]) for row in connection.execute(FIND_OPEN, (subject.kind, subject.object_id)).fetchall()}


def _settle(connection: Any, applied: Applied, subject: Subject, decision: str, at: tuple[int, datetime]) -> None:
    """The reasons of one decision: a tie opens one - none while the object has an open one, so a second hook's copy
    of the losing fact neither opens nor counts a second -, and a fact that is written as new or newer closes the open
    ones of the object."""
    seq, now = at
    if decision in TIES:
        if "tie" not in open_causes(connection, subject):
            applied.ties.append(TABLES[subject.kind])
            open_reason(connection, subject, "tie", seq, now)
    elif decision in (INSERT, REPLACE):
        connection.execute(CLOSE, (now, seq, subject.kind, subject.object_id))


def _repo(connection: Any, applied: Applied, repo: RepoFact, seq: int, now: datetime) -> None:
    digest = fact_digest(repo)
    decision = decide(_row(connection, FIND_REPO, repo.id), repo.as_of, digest, repo.deleted)
    if decision in WRITES:
        connection.execute(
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
                seq,
                repo.as_of,
                now,
            ),
        )
    _settle(connection, applied, Subject("repository", repo.id, repo.id), decision, (seq, now))


def _pull(connection: Any, applied: Applied, pull: PullFact, seq: int, now: datetime) -> None:
    digest = fact_digest(pull)
    decision = decide(_row(connection, FIND_PULL, pull.id), pull.as_of, digest, False)
    if decision in WRITES:
        connection.execute(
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
                now,
            ),
        )
    _settle(connection, applied, Subject("pull", pull.id, pull.repository_id), decision, (seq, now))


def _labels(connection: Any, labels: tuple[LabelFact, ...], seq: int, now: datetime) -> None:
    """The labels a pull request or a `label` `created` names, inserted when new (their changes come with `label`
    `edited` and `deleted`)."""
    connection.execute(
        ADD_LABELS,
        (
            labels[0].repository_id,
            seq,
            now,
            [entry.id for entry in labels],
            [entry.name for entry in labels],
            [entry.color for entry in labels],
            [fact_digest(entry) for entry in labels],
        ),
    )


def _label(connection: Any, applied: Applied, entry: LabelFact, seq: int, now: datetime) -> None:
    digest = fact_digest(entry)
    decision = decide(_row(connection, FIND_LABEL, entry.id), None, digest, entry.deleted)
    if decision in WRITES:
        connection.execute(
            WRITE_LABEL,
            (entry.id, entry.repository_id, entry.name, entry.color, entry.deleted, digest, seq, now),
        )
    subject = Subject("label", entry.id, entry.repository_id)
    _settle(connection, applied, subject, decision, (seq, now))


def _comment(connection: Any, applied: Applied, comment: CommentFact, seq: int, now: datetime) -> None:
    digest = fact_digest(comment)
    decision = decide(_row(connection, FIND_COMMENT, comment.id), comment.as_of, digest, comment.deleted)
    if decision in WRITES:
        connection.execute(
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
                now,
            ),
        )
        review = comment.review
        if review is None:
            connection.execute(END_REVIEW, (seq, comment.as_of, now, comment.id))
        else:
            connection.execute(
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
                    now,
                ),
            )
    subject = Subject("comment", comment.id, comment.repository_id)
    _settle(connection, applied, subject, decision, (seq, now))


def apply(connection: Any, found: Facts, seq: int, now: datetime) -> Applied:
    """Write the facts of delivery `seq` (module docstring)."""
    applied = Applied([])
    if found.repo is not None:
        _repo(connection, applied, found.repo, seq, now)
    if found.pull is not None:
        _pull(connection, applied, found.pull, seq, now)
    if found.labels:
        _labels(connection, found.labels, seq, now)
    if found.label is not None:
        _label(connection, applied, found.label, seq, now)
    if found.pull_event is not None:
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
                seq,
                now,
            ),
        )
    if found.comment is not None:
        _comment(connection, applied, found.comment, seq, now)
    return applied
