"""The mirror's fact tables and their order rules (ADR-2032 S3a; github-request-inventory.md section 4.1).

`apply(connection, facts, delivery, now)` writes the facts of one stored delivery (`agent_hub.ghmirror.facts.Facts`) in
the caller's transaction, with a fixed number of statements per kind of fact, each by GitHub's identifier through a
primary key or a unique index (`STATEMENTS`). A row's `written_at` is the delivery's `received_at`, so the same
deliveries in the same order write the same rows (the projector's rebuild replays them so,
`agent_hub.ghmirror.rebuild`):

- a repository, a pull request and a comment are read with their order key (`FIND_*`, `FOR UPDATE`) and written
  (`WRITE_*`) only when `decide` says so and its time is not refused; a write of a new row or of a newer fact closes
  the open reasons of the object (`CLOSE`), and a tie or a refusal reads them (`FIND_OPEN`) to open its reason only
  once; a comment's write also writes its A38 review record (`WRITE_REVIEW`) or ends one it no longer holds
  (`END_REVIEW`);
- the reason of a delivery the projector could not apply names the newest failing delivery of its object and cause: a
  later failure supersedes an open one (`SUPERSEDE`: closed, and one at the later delivery opened), so a replay's
  `REPAIR` of an earlier delivery never closes the reason of a later one that still fails; a delivery that fails
  again in a replay while the open reason names a later one gets a reason of its own beside it (`SUPERSEDE`);
- `OPEN`, `CLOSE`, `REPAIR`, `REPAIR_OWN` and `SUPERSEDE` move the running totals of the open reasons by kind and
  cause in the same
  statement (`hub.gh_total`, `agent_hub.ghmirror.totals`), so the figures count no reason;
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

The rule holds whatever hook of the owner brought a fact: within the rows of one owner the newest fact by GitHub's
time wins, so every order of the deliveries ends in the same rows - a rename under the same login, a deletion through
an `app` hook alone and a restore among them. A transfer or a rename that arrives under another owner's login writes a
row of that owner beside the former owner's, and the older of the two gets the reason `moved` ("The binding" below).

**The time guard** (`_refusal`): a fact whose `as_of` lies more than `FUTURE_MARGIN` after its delivery's
`received_at` would block its row against every true fact, so it writes no row and its object gets the reason
`future` instead; its event and labels are kept like every other delivery's.

**The binding** (ADR-2032 S3b, plan section 4.1, amendment of 2026-12-23): a delivery is authenticated by its hook's
secret alone, so an owner who holds a hook's secret can send facts that name objects of another owner. Every row is
therefore bound to the GitHub owner whose hook spoke for the delivery that wrote it (`Delivery.owner`, the owner the
webhook route stored with the delivery after it checked it against the hook, `hub.github_delivery_raw.owner`), and
the owner is part of every key: each statement reads and writes only the rows of the delivery's owner, also the
reasons (`gh_sync_reason.owner`) and the events. A fact one owner's hook sends about another owner's object so lands
in a row of its own owner and never changes or ends the other's; it marks the other's older repository row only with
the reason `moved` (below), and the order rules above hold per owner.
A repository fact a delivery writes as new or newer for its owner while other owners hold rows of the same ID
(`OTHERS`) marks each row older than it with the reason `moved` (`MOVED`), and its own row when another owner's is as
new or newer: by GitHub's time only the newest row of a repository ID is current. Such a pair is a transfer, or a hook
that names a foreign object - the hub cannot tell them apart without a read -, so a marked row is no longer current
until a newer fact of its own owner closes the reason (`CLOSE`) or a read decides (S3c). Where more than `MOVED_MAX`
other owners hold the ID, one step does not read them all, so the reason `moved` without an owner marks every row of
it until a read decides (S3c). A delivery whose owner is unknown writes nothing (`agent_hub.ghmirror.projector`). The
rows of S4's tables (`agent_hub.ghmirror.checkstore`) are bound the same way, keyed by GitHub's identifier and the
owner, and a consumer reads a commit's checks for one owner (`agent_hub.ghmirror.ci.head_checks`); so are the rows of
the reviews and review threads (`agent_hub.ghmirror.reviewstore`).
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
    """The order key of a stored row: its `as_of` (None for a label, ordered by its delivery), digest and deletion."""

    as_of: datetime | None
    digest: bytes
    deleted: bool


@dataclass(frozen=True)
class Delivery:
    """The stored delivery whose facts are applied: its `seq`, its arrival (`received_at`, the rows' `written_at`) and
    the GitHub owner whose hook spoke for it (`owner`, `hub.github_delivery_raw.owner`), to which every row it writes
    is bound (module docstring, "The binding")."""

    seq: int
    received_at: datetime
    owner: str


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


FIND_REPO = "SELECT as_of, fact_digest, deleted FROM hub.gh_repo WHERE id = %s AND owner = %s FOR UPDATE"
WRITE_REPO = (
    "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
    " deleted, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " %s, 'delivery') ON CONFLICT (id, owner) DO UPDATE SET owner_id = EXCLUDED.owner_id, owner_login ="
    " EXCLUDED.owner_login, full_name = EXCLUDED.full_name, private = EXCLUDED.private, fork = EXCLUDED.fork,"
    " archived = EXCLUDED.archived, default_ref = EXCLUDED.default_ref, deleted = EXCLUDED.deleted, fact_digest ="
    " EXCLUDED.fact_digest, seq = EXCLUDED.seq, as_of = EXCLUDED.as_of, written_at = EXCLUDED.written_at, source ="
    " EXCLUDED.source"
)
OTHERS = "SELECT owner, as_of FROM hub.gh_repo WHERE id = %s AND owner <> %s ORDER BY as_of DESC, owner LIMIT %s"
"""The rows other owners hold of a repository a delivery writes for its owner (module docstring, "The binding"), newest
first by GitHub's time through the index `gh_repo_newest` (`id`, `as_of` descending, `owner`); at most `MOVED_MAX` + 1,
so the first row is the newest of them all and a further row tells that more are held than one step decides."""
MOVED_MAX = 8
"""Other owners' rows of one repository ID one step marks at most (`_moved`): each stands for a hook of its own. When
more are held, the step marks the `MOVED_MAX` newest of them and opens the reason `moved` without an owner, which holds
for every owner's row of the ID until a read decides (S3c)."""
FIND_PULL = "SELECT as_of, fact_digest, false FROM hub.gh_pull WHERE id = %s AND owner = %s FOR UPDATE"
WRITE_PULL = (
    "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
    " head_ref, head_sha, head_repository_id, base_ref, base_sha, label_ids, labels, created_at, closed_at, merged_at,"
    " merged_by, merge_sha, auto_merge, declared_class, declared_switches, text_seq, text_digest, fact_digest, seq,"
    " as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id, owner) DO UPDATE SET repository_id ="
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
    "INSERT INTO hub.gh_pull_event (id, pull_id, owner, repository_id, number, action, at, actor_id, actor_login,"
    " detail, seq, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'delivery')"
    " ON CONFLICT (pull_id, owner, action, at, actor_id, detail) DO NOTHING"
)
ADD_LABELS = (
    "INSERT INTO hub.gh_label (id, owner, repository_id, name, color, deleted, fact_digest, seq, written_at, source)"
    " SELECT t.id, %s, %s, t.name, t.color, false, t.digest, %s, %s, 'delivery'"
    " FROM unnest(%s::bigint[], %s::text[], %s::text[], %s::bytea[]) AS t(id, name, color, digest)"
    " ON CONFLICT (id, owner) DO NOTHING"
)
FIND_LABEL = "SELECT NULL::timestamptz, fact_digest, deleted FROM hub.gh_label WHERE id = %s AND owner = %s FOR UPDATE"
WRITE_LABEL = (
    "INSERT INTO hub.gh_label (id, owner, repository_id, name, color, deleted, fact_digest, seq, written_at, source)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id, owner) DO UPDATE SET repository_id ="
    " EXCLUDED.repository_id, name = EXCLUDED.name, color = EXCLUDED.color, deleted = EXCLUDED.deleted, fact_digest ="
    " EXCLUDED.fact_digest, seq = EXCLUDED.seq, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
FIND_COMMENT = "SELECT as_of, fact_digest, deleted FROM hub.gh_comment WHERE id = %s AND owner = %s FOR UPDATE"
WRITE_COMMENT = (
    "INSERT INTO hub.gh_comment (id, owner, repository_id, number, target, author_id, author_login, created_at,"
    " deleted, text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s,"
    " %s, %s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id, owner) DO UPDATE SET repository_id ="
    " EXCLUDED.repository_id, number ="
    " EXCLUDED.number, target = EXCLUDED.target, author_id = EXCLUDED.author_id, author_login ="
    " EXCLUDED.author_login, created_at = EXCLUDED.created_at, deleted = EXCLUDED.deleted, text_seq ="
    " EXCLUDED.text_seq, text_digest = EXCLUDED.text_digest, fact_digest = EXCLUDED.fact_digest, seq = EXCLUDED.seq,"
    " as_of = EXCLUDED.as_of, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
WRITE_REVIEW = (
    "INSERT INTO hub.gh_a38_review (id, owner, repository_id, number, run, head_sha, outcome, defects, model,"
    " blocks_merge, author_login, at, ended, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,"
    " %s, %s, %s, %s, false, %s, %s, %s, 'delivery') ON CONFLICT (id, owner) DO UPDATE SET repository_id ="
    " EXCLUDED.repository_id, number ="
    " EXCLUDED.number, run = EXCLUDED.run, head_sha = EXCLUDED.head_sha, outcome = EXCLUDED.outcome, defects ="
    " EXCLUDED.defects, model = EXCLUDED.model, blocks_merge = EXCLUDED.blocks_merge, author_login ="
    " EXCLUDED.author_login, at = EXCLUDED.at, ended = false, seq = EXCLUDED.seq, as_of = EXCLUDED.as_of, written_at ="
    " EXCLUDED.written_at, source = EXCLUDED.source"
)
END_REVIEW = (
    "UPDATE hub.gh_a38_review SET ended = true, seq = %s, as_of = %s, written_at = %s, source = 'delivery'"
    " WHERE id = %s AND owner = %s AND NOT ended"
)
_MOVE_REASONS = (
    " INSERT INTO hub.gh_total (figure, label, name, count) SELECT 'reason', kind, cause, {sign}count(*) FROM {rows}"
    " GROUP BY kind, cause ON CONFLICT (figure, label, name) DO UPDATE SET count = hub.gh_total.count + EXCLUDED.count"
)
"""The move of the open reasons' totals (`agent_hub.ghmirror.totals`, figure `reason`) by the rows a statement opened
or closed, in the same statement."""
CLOSE = (
    "WITH c AS (UPDATE hub.gh_sync_reason SET closed_at = %s, closed_seq = %s"
    " WHERE kind = %s AND object_id = %s AND owner = %s AND closed_at IS NULL RETURNING kind, cause)"
    + _MOVE_REASONS.format(sign="-", rows="c")
)
REPAIR = (
    "WITH c AS (UPDATE hub.gh_sync_reason SET closed_at = %s, closed_seq = %s"
    " WHERE kind = %s AND object_id = %s AND owner = %s AND closed_at IS NULL AND cause = ANY(%s) AND seq <= %s"
    " RETURNING kind, cause)" + _MOVE_REASONS.format(sign="-", rows="c")
)
"""A replay's close of the `failed` and `field_missing` reasons of an object whose replayed fact is written as new or
newer (`_Step.repair`): of that delivery and of earlier ones (a fact that writes nothing closes its own delivery's
alone, `REPAIR_OWN`). A reason names the newest delivery that failed for its
object and cause (`SUPERSEDE`), so a later delivery that still fails keeps its reason open, and the replay opens one for
a delivery that fails again (`note_reason`). A replayed fact written as new or newer also closes its row's `moved`
reason up to its delivery (`REPAIRED_MOVED`), and the replay marks the rows `moved` again as the first projection did
(`_moved`), so a rebuild ends in the `moved` reasons the deliveries give, also where none was held before it."""
REPAIRED = ("failed", "field_missing")
"""The causes a replayed delivery that applies without error closes for its object (`REPAIR`)."""
REPAIRED_MOVED = (*REPAIRED, "moved")
"""The causes a replayed fact written as new or newer closes for its object (`REPAIR`), as `CLOSE` closes a row's
`moved` reason at a first projection; a skipped fact closes only `REPAIRED`, as a first projection closes nothing."""
REPAIR_OWN = (
    "WITH c AS (UPDATE hub.gh_sync_reason SET closed_at = %s, closed_seq = %s"
    " WHERE kind = %s AND object_id = %s AND owner = %s AND closed_at IS NULL AND cause = ANY(%s) AND seq = %s"
    " RETURNING kind, cause)" + _MOVE_REASONS.format(sign="-", rows="c")
)
"""`REPAIR` for a replayed delivery whose fact writes nothing (a skip, a held status): the reasons of that delivery
alone (`_Step.repair` with `own`). Such a fact is no newer fact of its object - a first projection closes nothing on
it -, so it never closes the reason of another delivery that still fails, whichever of the two arrived later."""
REPLAY_CLOSE = (
    "WITH c AS (UPDATE hub.gh_sync_reason SET closed_at = %s, closed_seq = %s"
    " WHERE kind = %s AND object_id = %s AND owner = %s AND closed_at IS NULL AND seq <= %s RETURNING kind, cause)"
    + _MOVE_REASONS.format(sign="-", rows="c")
)
"""A replay's close of every open reason of an object of S4's kinds (`CHECK_KINDS`) whose replayed fact is written as
new or newer, as `CLOSE` closes them at a first projection, but only those of this delivery and earlier ones, so a
reason a later delivery opened stays open (`_Step.settle`); timed with S4's statements (`checkstore.STATEMENTS`)."""
OPEN = (
    "WITH o AS (INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, detail, seq,"
    " opened_at, head_sha) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING kind, cause)"
    + _MOVE_REASONS.format(sign="", rows="o")
)
"""The opening of a reason; `head_sha` is the commit a reason of S4's kinds names (`Subject.head_sha`), else NULL."""
SUPERSEDE = (
    "WITH c AS (UPDATE hub.gh_sync_reason SET closed_at = %(now)s, closed_seq = %(seq)s WHERE kind = %(kind)s"
    " AND object_id = %(object)s AND owner = %(owner)s AND cause = %(cause)s AND closed_at IS NULL AND seq < %(seq)s"
    " RETURNING kind, cause),"
    " o AS (INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, detail, seq, opened_at,"
    " head_sha) SELECT %(id)s, %(kind)s, %(object)s, %(repository)s, %(owner)s, %(cause)s, %(detail)s, %(seq)s,"
    " %(now)s, %(head)s WHERE NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = %(kind)s"
    " AND s.object_id = %(object)s AND s.owner = %(owner)s AND s.cause = %(cause)s AND s.closed_at IS NULL"
    " AND s.seq = %(seq)s)"
    " RETURNING kind, cause) INSERT INTO hub.gh_total (figure, label, name, count) SELECT 'reason', kind, cause,"
    " sum(n) FROM (SELECT kind, cause, -1 AS n FROM c UNION ALL SELECT kind, cause, 1 FROM o) m GROUP BY kind, cause"
    " ON CONFLICT (figure, label, name) DO UPDATE SET count = hub.gh_total.count + EXCLUDED.count"
)
"""A delivery that fails for an object with an open reason of the same cause: the reasons of earlier deliveries are
closed by it, and one at its `seq` is opened unless it has an open one already, in one statement with the totals' move
(`gh_sync_reason` keeps every row, closed once). Outside a rebuild the open reason is an earlier delivery's, as the
projector takes the deliveries in the order of `seq`: it is superseded, so the open reason names the newest failing
delivery and a replay's `REPAIR` of an earlier one never closes it. In a rebuild's replay the open reason may name a
later delivery, not replayed yet: that reason stays as it is - it still protects the later delivery, whose replay may
end in a tie or a refused time that opens no reason - and the replayed delivery that fails again gets a reason of its
own beside it, so the later one's repair of itself (`REPAIR_OWN`) never closes the only reason of the earlier failure.
The object then has two open reasons of the cause until a newer fact closes the earlier one (`REPAIR`), the later
delivery fails again and supersedes it, or a later rebuild finds the earlier delivery repaired."""
FIND_OPEN = (
    "SELECT cause FROM hub.gh_sync_reason WHERE kind = %s AND object_id = %s AND owner = %s AND closed_at IS NULL"
)
RECORD = (
    "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, detail, seq, opened_at,"
    " closed_at, closed_seq, head_sha) VALUES (%s, 'delivery', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
"""The record of a delivery whose object cannot be read, closed as it is recorded; `head_sha` is the commit a
delivery of S4's events names where its payload names one (`Subject.head_sha`), which it keeps `unknown` for good for
its owner, and for every owner where the delivery names none (`agent_hub.ghmirror.ci.UNHELD`), else NULL."""
MOVED = (
    "WITH o AS (INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, seq, opened_at)"
    " SELECT t.id, 'repository', %(object)s, %(object)s, t.owner, 'moved', %(seq)s, %(now)s"
    " FROM unnest(%(ids)s::uuid[], %(owners)s::text[]) AS t(id, owner) WHERE NOT EXISTS (SELECT 1 FROM"
    " hub.gh_sync_reason s WHERE s.kind = 'repository' AND s.object_id = %(object)s"
    " AND (s.owner = t.owner OR (s.owner IS NULL AND t.owner IS NULL))"
    " AND s.cause = 'moved' AND s.closed_at IS NULL) RETURNING kind, cause)" + _MOVE_REASONS.format(sign="", rows="o")
)
"""The reason `moved` of the rows of a repository (module docstring, "The binding") that lost to a newer row of
another owner, one per row and only when it has no open one, with the totals' move in the same statement; through
the partial index `gh_sync_reason_open`. An owner NULL is the reason of every owner's row of the ID (`MOVED_MAX`),
opened once as well."""
STATEMENTS = (
    FIND_REPO,
    WRITE_REPO,
    OTHERS,
    MOVED,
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
    REPAIR,
    REPAIR_OWN,
    OPEN,
    SUPERSEDE,
    FIND_OPEN,
    RECORD,
)
"""Every statement of the projector's writes; `tests/platform/hub/ghmirror/test_timing.py` times each of them."""


@dataclass(frozen=True)
class Subject:
    """The object a reason names: its kind, GitHub's identifier (None for a delivery), its repository, the owner
    whose row it is (module docstring, "The binding"; None for a delivery that names no owner) and, for a check run, a
    status or a workflow run whose payload names one, its commit, which the reason keeps `unknown` for its owner, or
    for every owner without one (ADR-2032 S4, `ghmirror.ci.UNHELD`)."""

    kind: str
    object_id: int | None = None
    repository_id: int | None = None
    owner: str | None = None
    head_sha: str | None = None


def _new_id(now: datetime) -> UUID:
    return UUID(uuid7(int(now.timestamp() * 1000)))


def open_reason(
    connection: Any, subject: Subject, cause: str, seq: int, now: datetime, *, detail: str | None = None
) -> None:
    """Record a reason of `hub.gh_sync_reason` (appended; closed once by a newer fact, `CLOSE`)."""
    reason = _new_id(now)
    found = (subject.kind, subject.object_id, subject.repository_id, subject.owner)
    connection.execute(OPEN, (reason, *found, cause, detail, seq, now, subject.head_sha))


def record_reason(
    connection: Any, subject: Subject, cause: str, seq: int, now: datetime, *, detail: str | None = None
) -> None:
    """Record the reason of a delivery whose object cannot be read (kind `delivery`): an event, closed as it is
    recorded, so it is in no gauge of open reasons and nothing closes it later; it is counted with the delivery's
    outcome in `hub.gh_count`."""
    found = (subject.object_id, subject.repository_id, subject.owner)
    connection.execute(RECORD, (_new_id(now), *found, cause, detail, seq, now, now, seq, subject.head_sha))


def note_reason(
    connection: Any, subject: Subject, cause: str, seq: int, now: datetime, *, detail: str | None = None
) -> None:
    """The reason of a delivery the projector could not apply: recorded closed for a delivery whose object cannot be
    read (`record_reason`), else opened for the object; when the object has an open one of the same cause from an
    earlier delivery, that one is superseded by one at this delivery (`SUPERSEDE`), so the open reason names the
    newest failing delivery. A replay calls it too for a delivery that fails again: where the open reason names a
    later delivery the replay has not reached, this delivery gets a reason of its own beside it (`SUPERSEDE`). For
    kind `delivery` a replay calls it only where the record names a commit no record of its delivery names yet (S4,
    `agent_hub.ghmirror.projector._failed`)."""
    if subject.kind == "delivery":
        record_reason(connection, subject, cause, seq, now, detail=detail)
        return
    if cause not in open_causes(connection, subject):
        open_reason(connection, subject, cause, seq, now, detail=detail)
    else:  # the statement supersedes the reasons of earlier deliveries and opens none beside this delivery's own
        connection.execute(
            SUPERSEDE,
            {
                "id": _new_id(now),
                "now": now,
                "seq": seq,
                "kind": subject.kind,
                "object": subject.object_id,
                "repository": subject.repository_id,
                "owner": subject.owner,
                "cause": cause,
                "detail": detail,
                "head": subject.head_sha,
            },
        )


@dataclass
class Applied:
    """What `apply` did: the tables in which it opened a tie's reason (counted `tie` by table), and the pull requests it
    wrote a first row of or a merge with its commit (GitHub's ID of the repository and the number): the hub knows the
    author from now on, or the commit a merge request may wait for."""

    ties: list[str] = field(default_factory=list)
    pulls: list[tuple[int, int]] = field(default_factory=list)


def _row(connection: Any, statement: str, key: int, owner: str) -> Found | None:
    found = connection.execute(statement, (key, owner)).fetchone()
    if found is None:
        return None
    return Found(found[0], bytes(found[1]), bool(found[2]))


TABLES = {
    "repository": "gh_repo",
    "pull": "gh_pull",
    "label": "gh_label",
    "comment": "gh_comment",
    "check_run": "gh_check_run",
    "status": "gh_status",
    "workflow_run": "gh_workflow_run",
    "pull_review": "gh_review",
}
"""The table of each kind of object a tie is counted by (`hub.gh_count`, outcome `tie`); `check_run`, `status` and
`workflow_run` are S4's (`agent_hub.ghmirror.checkstore`), `pull_review` the reviews' (`agent_hub.ghmirror.reviewstore`;
a review thread knows no tie)."""
CHECK_KINDS = frozenset({"check_run", "status", "workflow_run"})
"""S4's kinds of object. Their deliveries stored while the switch `github_mirror_checks_model` was off have their first
projection in a rebuild's replay, so a replay leaves the `tie` and `future` reasons of these kinds as a first
projection does (`_Step.open_once`, `_Step.settle`); S3a's kinds open no `tie` or `future` reason in a replay, since
their first projection did."""
FIRST_IN_REPLAY = CHECK_KINDS | {"pull_review", "review_thread"}
"""The kinds whose first projection a rebuild's replay may be: S4's (`CHECK_KINDS`) and the reviews', whose deliveries
an earlier version skipped (`agent_hub.ghmirror.reviews`). A delivery of the reviews whose object cannot be read names
no commit, so a replay records no reason of kind `delivery` for it (`agent_hub.ghmirror.projector._failed`): such a
record would block nothing, and no index finds an earlier record of its delivery without a commit."""


def open_causes(connection: Any, subject: Subject) -> set[str]:
    """The causes of the open reasons of an object (`FIND_OPEN`, the partial index `gh_sync_reason_open`)."""
    found = connection.execute(FIND_OPEN, (subject.kind, subject.object_id, subject.owner)).fetchall()
    return {str(row[0]) for row in found}


@dataclass(frozen=True)
class _Step:
    """The context of one fact's write: the connection, the delivery, the time of the reasons and what was done."""

    connection: Any
    delivery: Delivery
    now: datetime
    applied: Applied
    record: bool
    """False for a rebuild's replay (`agent_hub.ghmirror.rebuild`): the rows and the event, no new reason of a tie or a
    time, no count; the reasons a failed first projection left closed when the delivery now applies (`repair`)."""

    def subject(self, kind: str, object_id: int, repository_id: int) -> Subject:
        """The object of a fact this delivery writes, in the rows of its owner (module docstring, "The binding")."""
        return Subject(kind, object_id, repository_id, self.delivery.owner)

    def repair(self, subject: Subject, causes: tuple[str, ...] = REPAIRED, *, own: bool = False) -> None:
        """A replay's close of the object's reasons of `causes` up to this delivery (`REPAIR`): `failed` and
        `field_missing`, and `moved` as well for a fact written as new or newer (`REPAIRED_MOVED`). With `own` only
        the reasons of this delivery itself (`REPAIR_OWN`): a fact that writes nothing settles no other delivery."""
        seq = self.delivery.seq
        found = (subject.kind, subject.object_id, subject.owner)
        self.connection.execute(REPAIR_OWN if own else REPAIR, (self.now, seq, *found, list(causes), seq))

    def open_once(self, subject: Subject, cause: str, detail: str | None = None) -> bool:
        """Open a reason of `cause` unless the object has an open one; whether it opened one. A replay opens one only
        for S4's kinds and the reviews' (`FIRST_IN_REPLAY`), whose first projection it may be."""
        if not (self.record or subject.kind in FIRST_IN_REPLAY) or cause in open_causes(self.connection, subject):
            return False
        open_reason(self.connection, subject, cause, self.delivery.seq, self.now, detail=detail)
        return True

    def settle(self, subject: Subject, decision: str) -> None:
        """The reasons of one decision: a tie opens one - none while the object has an open one, so a second hook's
        copy of the losing fact neither opens nor counts a second -, and a fact written as new or newer closes the
        open ones of the object. A rebuild's replay counts no tie; for S3a's kinds it opens none and closes only the
        reasons a failed first projection left (`repair`) when the object's fact applies as new or newer - or, as no
        change, those of its own delivery alone (`_guarded`) -, never on a tie: an open `tie` stays open, and so does
        a `failed` reason a tie's delivery
        did not cause. A fact written as new or newer closes the row's `moved` reason up to its delivery as well
        (`REPAIRED_MOVED`), which `_moved` then opens again where the row is still not current. For S4's kinds and
        the reviews' (`FIRST_IN_REPLAY`) a replay ends in the reasons a first projection leaves: a tie opens one once,
        and a fact written as new or newer closes the object's open reasons of its own and earlier deliveries
        (`REPLAY_CLOSE`), never a later delivery's; over two rebuilds the open reasons stay the same."""
        if not self.record and subject.kind not in FIRST_IN_REPLAY:
            if decision in (INSERT, REPLACE):
                self.repair(subject, REPAIRED_MOVED)
            return
        if decision in TIES:
            if self.open_once(subject, "tie") and self.record:
                self.applied.ties.append(TABLES[subject.kind])
        elif self.record:  # INSERT or REPLACE: a skipped fact never comes here (`_guarded`)
            found = (subject.kind, subject.object_id, subject.owner)
            self.connection.execute(CLOSE, (self.now, self.delivery.seq, *found))
        else:
            seq = self.delivery.seq
            found = (subject.kind, subject.object_id, subject.owner)
            self.connection.execute(REPLAY_CLOSE, (self.now, seq, *found, seq))


def _future(step: _Step, as_of: datetime) -> bool:
    """Whether a fact's time lies more than `FUTURE_MARGIN` after its delivery's arrival (the time guard)."""
    return as_of > step.delivery.received_at + FUTURE_MARGIN


def _guarded(step: _Step, subject: Subject, decision: str, as_of: datetime | None) -> bool:
    """Whether the fact is written: a skipped one does nothing - in a replay it still repairs the reasons its own
    delivery's failed first projection left (`_Step.repair` with `own`), since the object holds a fact at least as
    new as this delivery's; the reason of another delivery that still fails stays open, as at a first projection,
    where a skipped fact closes nothing -, one from the future opens its reason `future` instead (once)."""
    if decision == SKIP:
        if not step.record:
            step.repair(subject, own=True)
        return False
    if as_of is not None and _future(step, as_of):
        step.open_once(subject, "future", "as_of")
        return False
    return True


def _moved(step: _Step, repo: RepoFact) -> None:
    """After a repository's fact written as new or newer for this delivery's owner (module docstring, "The binding"):
    the reason `moved` of each other owner's row of the same ID whose fact is older, and of this row when another
    owner's is as new or newer (`OTHERS`, `MOVED`); a row with an open one is not marked again. `OTHERS` reads the
    other rows newest first, so whether this row is current is decided by the newest of them all; when more than
    `MOVED_MAX` are held, the rows past the page are not decided one by one, and the reason `moved` without an owner
    marks every row of the ID instead. Only a written fact reads the other rows, so a delivery whose repository is
    unchanged costs no statement. A replay marks as the first projection did: it reads the rows the deliveries before
    it wrote again, and a row with an open reason is not marked twice, so a rebuild ends in the same `moved` reasons,
    also where none was held before it (`REPAIRED_MOVED`)."""
    owner = step.delivery.owner
    others = step.connection.execute(OTHERS, (repo.id, owner, MOVED_MAX + 1)).fetchall()
    if not others:
        return
    marked: list[str | None] = [str(row[0]) for row in others[:MOVED_MAX] if row[1] < repo.as_of]
    if others[0][1] >= repo.as_of:  # the newest other row is as new or newer: this one is not current
        marked.append(owner)
    if len(others) > MOVED_MAX:  # more rows than one step decides: the ID is undecided for every owner
        marked.append(None)
    params = {
        "object": repo.id,
        "seq": step.delivery.seq,
        "now": step.now,
        "ids": [_new_id(step.now) for _ in marked],
        "owners": marked,
    }
    step.connection.execute(MOVED, params)


def _repo(step: _Step, repo: RepoFact) -> None:
    digest = fact_digest(repo)
    found = _row(step.connection, FIND_REPO, repo.id, step.delivery.owner)
    decision = decide(found, repo.as_of, digest, repo.deleted, reopens=True)
    subject = step.subject("repository", repo.id, repo.id)
    if not _guarded(step, subject, decision, repo.as_of):
        return
    if decision in WRITES:
        step.connection.execute(
            WRITE_REPO,
            (
                repo.id,
                step.delivery.owner,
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
    if decision in (INSERT, REPLACE):
        _moved(step, repo)


def _pull(step: _Step, pull: PullFact) -> None:
    digest = fact_digest(pull)
    decision = decide(_row(step.connection, FIND_PULL, pull.id, step.delivery.owner), pull.as_of, digest, False)
    subject = step.subject("pull", pull.id, pull.repository_id)
    if not _guarded(step, subject, decision, pull.as_of):
        return
    seq = step.delivery.seq
    if decision in WRITES:
        step.connection.execute(
            WRITE_PULL,
            (
                pull.id,
                step.delivery.owner,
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
    if decision == INSERT or (decision in WRITES and pull.merged and pull.merge_sha is not None):
        step.applied.pulls.append((pull.repository_id, pull.number))
    step.settle(subject, decision)


def _labels(step: _Step, labels: tuple[LabelFact, ...], *, created: bool = False) -> None:
    """The labels a pull request or a `label` `created` (`created`) names, inserted when new (their changes come with
    `label` `edited` and `deleted`); a replayed `label` `created` repairs the reasons its failed first projection left
    on the label (`_Step.repair`), as it applies without error: up to its delivery where it inserts the label, and
    only its own delivery's (`own`) where the label is held already and the insert changes nothing, so the reason of
    another delivery that still fails stays open."""
    inserted = step.connection.execute(
        ADD_LABELS,
        (
            step.delivery.owner,
            labels[0].repository_id,
            step.delivery.seq,
            step.delivery.received_at,
            [entry.id for entry in labels],
            [entry.name for entry in labels],
            [entry.color for entry in labels],
            [fact_digest(entry) for entry in labels],
        ),
    ).rowcount
    if created and not step.record:
        for entry in labels:  # a `label` `created` names one label
            step.repair(step.subject("label", entry.id, entry.repository_id), own=inserted < len(labels))


def _label(step: _Step, entry: LabelFact) -> None:
    digest = fact_digest(entry)
    decision = decide(_row(step.connection, FIND_LABEL, entry.id, step.delivery.owner), None, digest, entry.deleted)
    subject = step.subject("label", entry.id, entry.repository_id)
    if not _guarded(step, subject, decision, None):
        return
    # a label has no time, so it knows no tie: a decision that is no skip writes (`decide`)
    step.connection.execute(
        WRITE_LABEL,
        (
            entry.id,
            step.delivery.owner,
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


def _comment(step: _Step, comment: CommentFact) -> None:
    digest = fact_digest(comment)
    found = _row(step.connection, FIND_COMMENT, comment.id, step.delivery.owner)
    decision = decide(found, comment.as_of, digest, comment.deleted)
    subject = step.subject("comment", comment.id, comment.repository_id)
    if not _guarded(step, subject, decision, comment.as_of):
        return
    seq, written, owner = step.delivery.seq, step.delivery.received_at, step.delivery.owner
    if decision in WRITES:
        step.connection.execute(
            WRITE_COMMENT,
            (
                comment.id,
                owner,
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
            step.connection.execute(END_REVIEW, (seq, comment.as_of, written, comment.id, owner))
        else:
            step.connection.execute(
                WRITE_REVIEW,
                (
                    comment.id,
                    owner,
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
    `record` (a rebuild's replay) the rows of the class `projection` and the event are written (a second copy of an
    event is nothing), no reason of a tie or a time is opened and no tie counted, and the `failed` and `field_missing`
    reasons up to the delivery of an object whose fact applies as new or newer - and of a label a `label` `created`
    names - are closed (`REPAIR`), and those of the delivery itself where its fact changes nothing (`REPAIR_OWN`),
    never on a tie; a delivery that fails again in the replay keeps or opens
    its reason (`note_reason`, called by the projector)."""
    step = _Step(connection, delivery, now, Applied(), record)
    if found.repo is not None:
        _repo(step, found.repo)
    if found.pull is not None:
        _pull(step, found.pull)
    if found.labels:
        _labels(step, found.labels, created=found.pull is None)  # a pull request names labels; else a `label` created
    if found.label is not None:
        _label(step, found.label)
    if found.pull_event is not None:  # also in a replay: a second copy is nothing (gh_pull_event_once)
        event = found.pull_event
        connection.execute(
            ADD_EVENT,
            (
                _new_id(now),
                event.pull_id,
                delivery.owner,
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
        _comment(step, found.comment)
    if found.checks is not None:  # S4's tables, which build on this module's step (agent_hub.ghmirror.checkstore)
        from agent_hub.ghmirror import checkstore  # noqa: PLC0415 - checkstore imports this module

        checkstore.apply(step, found.checks)
    if found.pull_review is not None or found.thread is not None:  # the reviews' tables on this module's step
        from agent_hub.ghmirror import reviewstore  # noqa: PLC0415 - reviewstore imports this module

        reviewstore.apply(step, found)
    return step.applied
