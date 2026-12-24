"""The mirror in comparison with the hub's pull reader (ADR-2032 section 3.7, plan section 8 package S3).

The job `ghmirror.compare` walks `hub.core_pull` and `hub.core_review` in pages of `PAGE` rows by their primary key,
from a position of its own per table (`hub.gh_position`, the rows `compare_pull` and `compare_review`; a short page
starts the walk again), and compares each row with the mirror. The reader's rows are what today's reconciliation and
the reads after deliveries wrote: until the anchor of plan section 5.4 exists (package S7), they are the answer of
GitHub the mirror is compared with. The result of each row is kept in `hub.gh_compare` (its cause, the fields that
differ and since when); each change of a row's cause to a difference is counted in `hub.gh_count` on the UTC day of
the change, outcome `pull` or `review`, by its cause - a row that stays at its cause is not counted again, one that
turns equal and differs again later is counted again. Nothing reads the mirror's answer: it is measured, not used.

A pull request (`hub.core_pull` against `hub.gh_pull`, by repository name and number):

- `equal`: the state (open, closed or merged), draft, head commit, head and base branch, labels and author agree;
- `repository_unknown`: the mirror holds no repository of that name, `not_projected`: none of the pull request -
  no delivery of it has arrived since the hook (the import of S3c brings them);
- a difference of those fields: `tie` when the mirror's row has an open reason `tie` (`agent_hub.ghmirror.store`: two
  facts of one time, the larger digest kept), else `mirror_behind` when the mirror's fact is older than the reader's
  time of change (a delivery missing or late), `core_behind` when it is newer (the reader has not read the change yet),
  `projection` at the same time (a defect of either projection).

An A38 review record (`hub.core_review` against `hub.gh_a38_review`, by comment ID): `equal` when the run, head, result,
defects, model, the merge signal and the author agree; `not_projected` without a record, `ended` when the mirror saw the
comment deleted or no longer holding a record, `tie` for a difference while its comment has an open reason `tie`, and
`projection` for any other difference.
While the switch `records_decide` is on, Review 1 and Review 2 of a coordinated repository come from the records and
never from comments, so no reader reads its comments' review records: a row of `hub.core_review` of a listed and
coordinated repository (`hub.core_repo`) is then skipped (`REVIEWS`, its last column) - not judged, not written, not
counted -, and the position still moves past it. A result of such a row kept from before stays as it is, and so does
its share of the running totals.

Each page is one transaction of seven kinds of statement, at most seven statements, every one by a primary key, a
unique index or the partial index of the open reasons: the try lock (`LOCK`; a second comparison takes no page and
counts nothing), the position with the state of a rebuild of the mirror (`POSITION`, share-locking the projector's
row for the page; while one is requested, clears or replays, `agent_hub.ghmirror.rebuild`, no page is taken), the
page with the mirror's rows (`PULLS`, `REVIEWS`), the stored results of its rows (`STORED`), the changed results
(`WRITE`), the new differences by cause with the moves of the running totals in one statement (`COUNT`,
`agent_hub.ghmirror.totals`: each changed row's cause moves from its stored cause to the new one) and the new position
(`MOVE`). The job runs every
`PASS_SECONDS` while the switch `github_mirror` is on, at most `PAGES` pages per table.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR, RECORDS_DECIDE

PASS_SECONDS = 30.0
PAGE = 200
PAGES = 5
"""Pages per table and pass: 1 000 rows of each table every 30 seconds, so a walk of 50 000 pull requests takes 25
minutes (plan section 9: 50 repositories and 50 000 pull requests)."""
GHOST = "ghost"
"""GitHub's name of a deleted account, kept by the reader for an author it cannot name (`agent_hub.pulls.graphql`)."""

LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('hub.gh_compare'))"
"""One comparison at a time: a try, so a second hub process never waits in a statement (the projector's `LOCK`)."""
PULLS = (
    "SELECT c.id, c.state, c.draft, c.head_sha, c.head, c.base, c.labels, c.author, c.updated_at, g.found, g.state,"
    " g.merged, g.draft, g.head_sha, g.head_ref, g.base_ref, g.labels, g.author_login, g.as_of, m.id IS NOT NULL,"
    " g.tie"
    " FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id"
    " LEFT JOIN LATERAL (SELECT m.id, m.owner FROM hub.gh_repo m WHERE m.full_name = r.full_name"
    "   AND m.owner = split_part(r.full_name, '/', 1) ORDER BY m.as_of DESC LIMIT 1) m ON true"
    " LEFT JOIN LATERAL (SELECT true AS found, p.state, p.merged, p.draft, p.head_sha, p.head_ref, p.base_ref,"
    "   p.labels, p.author_login, p.as_of, EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'pull'"
    "   AND s.object_id = p.id AND s.owner = p.owner AND s.closed_at IS NULL AND s.cause = 'tie') AS tie"
    "   FROM hub.gh_pull p WHERE p.repository_id = m.id AND p.number = c.number AND p.owner = m.owner) g ON true"
    " WHERE c.id > %s ORDER BY c.id LIMIT %s"
)
"""A pull request of the reader against the mirror's rows of the owner its repository's name names (ADR-2032 S3b):
the only rows the hook of that owner may speak for (`agent_hub.ghmirror.store`, "The binding")."""
REVIEWS = (
    "SELECT v.id, v.run, v.head_sha, v.result, v.defects, v.model, v.blocks_merge, v.author, a.id, a.run, a.head_sha,"
    " a.outcome, a.defects, a.model, a.blocks_merge, a.author_login, a.ended, EXISTS (SELECT 1 FROM"
    " hub.gh_sync_reason s WHERE s.kind = 'comment' AND s.object_id = a.id AND s.owner = a.owner"
    " AND s.closed_at IS NULL AND s.cause = 'tie'), (%s AND r.coordinated AND r.unlisted_at IS NULL)"
    " FROM hub.core_review v JOIN hub.core_repo r ON r.id = v.repo_id LEFT JOIN hub.gh_a38_review a"
    " ON a.id = v.comment_id AND a.owner = split_part(r.full_name, '/', 1)"
    " WHERE v.id > %s AND v.comment_id IS NOT NULL ORDER BY v.id LIMIT %s"
)
"""An A38 review comment of the reader against the mirror's record of the owner its repository's name names; a review
row whose source is a review record (`hub.core_review.record_id`, pull request records) has no comment the mirror could
hold, so it is no difference (`agent_hub.pulls.review_source`). The last column tells a row the comparison skips (module
docstring): the switch `records_decide` (the first parameter) on and its repository listed and coordinated."""
SKIPPED = 18
"""The column of `REVIEWS` that tells a skipped row."""
STORED = "SELECT id, cause, fields FROM hub.gh_compare WHERE id = ANY(%s)"
WRITE = (
    "INSERT INTO hub.gh_compare (id, subject, cause, fields, since)"
    " SELECT t.id, %s, t.cause, string_to_array(t.fields, ','), %s"
    " FROM unnest(%s::uuid[], %s::text[], %s::text[]) AS t(id, cause, fields)"
    " ON CONFLICT (id) DO UPDATE SET cause = EXCLUDED.cause, fields = EXCLUDED.fields, since = EXCLUDED.since"
)
COUNT = (
    "WITH day AS (INSERT INTO hub.gh_count (day, outcome, name, count)"
    " SELECT %(day)s, %(subject)s, t.name, t.count FROM unnest(%(found)s::text[], %(found_counts)s::bigint[])"
    " AS t(name, count) ON CONFLICT (day, outcome, name) DO UPDATE SET count = hub.gh_count.count + EXCLUDED.count)"
    " INSERT INTO hub.gh_total (figure, label, name, count) SELECT t.figure, %(subject)s, t.name, t.count"
    " FROM unnest(%(figures)s::text[], %(names)s::text[], %(counts)s::bigint[]) AS t(figure, name, count)"
    " ON CONFLICT (figure, label, name) DO UPDATE SET count = hub.gh_total.count + EXCLUDED.count"
)
"""The page's new differences on their UTC day in `hub.gh_count` and the moves of the running totals
(`agent_hub.ghmirror.totals`) in one statement: `count` by each new difference's cause, `difference` by each changed
row's stored cause (-1) and new cause (+1)."""
POSITION = (
    "SELECT p.after_id, r.replay_until IS NOT NULL OR r.clearing OR r.rebuild_requested_at IS NOT NULL"
    " FROM hub.gh_position p, hub.gh_position r WHERE p.name = %s AND r.name = 'projector' FOR SHARE OF r"
)
"""The comparison's position and the state of a rebuild, with a share lock on the projector's row until the page's
transaction ends: a rebuild's `START` (and the projector's `ADVANCE`) waits for the page in flight, at most the time
of one page, so no page reads tables the rebuild is clearing."""
MOVE = "UPDATE hub.gh_position SET after_id = %s, moved_at = %s WHERE name = %s"
STATEMENTS = (LOCK, PULLS, REVIEWS, STORED, WRITE, COUNT, POSITION, MOVE)
FIRST = UUID(int=0)
"""The position before the first row: every UUID of a primary key is above it."""


def _state(state: str, merged: bool) -> str:
    return "merged" if merged else state


def pull_cause(row: Sequence[Any]) -> tuple[str, tuple[str, ...]]:
    """The cause and the differing fields of one row of `PULLS` (module docstring)."""
    found = row[9]
    if not found:
        return ("not_projected" if row[19] else "repository_unknown"), ()
    ours = {
        "state": _state(row[10], row[11]),
        "draft": row[12],
        "head_sha": row[13],
        "head": row[14],
        "base": row[15],
        "labels": sorted(row[16]),
        "author": row[17] or GHOST,
    }
    theirs = {
        "state": row[1],
        "draft": row[2],
        "head_sha": row[3],
        "head": row[4],
        "base": row[5],
        "labels": sorted(row[6]),
        "author": row[7],
    }
    differ = tuple(name for name in ours if ours[name] != theirs[name])
    if not differ:
        return "equal", ()
    if row[20]:
        return "tie", differ
    mirror_at, core_at = row[18], row[8]
    if mirror_at < core_at:
        return "mirror_behind", differ
    if mirror_at > core_at:
        return "core_behind", differ
    return "projection", differ


def review_cause(row: Sequence[Any]) -> tuple[str, tuple[str, ...]]:
    """The cause and the differing fields of one row of `REVIEWS` (module docstring)."""
    if row[8] is None:
        return "not_projected", ()
    names = ("run", "head_sha", "result", "defects", "model", "blocks_merge", "author")
    ours = (*row[9:15], row[15] or GHOST)
    differ = tuple(name for index, name in enumerate(names) if row[1 + index] != ours[index])
    if row[16]:
        return "ended", differ
    if not differ:
        return "equal", ()
    return ("tie" if row[17] else "projection"), differ


def _page(
    connection: Any, subject: str, rows: Sequence[Sequence[Any]], cause_of: Callable[..., Any], now: datetime
) -> None:
    """Keep the result of each row of a page and count each new difference (module docstring)."""
    kept = connection.execute(STORED, ([row[0] for row in rows],)).fetchall()
    stored = {UUID(str(row[0])): (str(row[1]), tuple(row[2])) for row in kept}
    changed: list[tuple[UUID, str, str]] = []
    new = Counter[str]()
    moved = Counter[str]()
    for row in rows:
        key = UUID(str(row[0]))
        cause, fields = cause_of(row)
        before = stored.get(key)
        if before == (cause, fields):
            continue
        changed.append((key, cause, ",".join(fields)))
        if before is None or before[0] != cause:
            moved[cause] += 1
            if before is not None:
                moved[before[0]] -= 1
            if cause != "equal":
                new[cause] += 1
    if changed:
        connection.execute(
            WRITE,
            (subject, now, [item[0] for item in changed], [item[1] for item in changed], [item[2] for item in changed]),
        )
    found = sorted(new.items())
    totals = [("count", name, count) for name, count in found] + [
        ("difference", name, count) for name, count in sorted(moved.items()) if count
    ]
    if totals:
        connection.execute(
            COUNT,
            {
                "day": now.date(),
                "subject": subject,
                "found": [item[0] for item in found],
                "found_counts": [item[1] for item in found],
                "figures": [item[0] for item in totals],
                "names": [item[1] for item in totals],
                "counts": [item[2] for item in totals],
            },
        )


def compare_page(connection: Any, subject: str, now: datetime, page: int = PAGE, *, records: bool = False) -> int:
    """Compare the next page of `subject` (`pull` or `review`) in the caller's transaction; the rows read, 0 when
    another comparison holds the lock (`LOCK`) or the mirror is rebuilt. `records`: the switch `records_decide`, with
    which the rows of `REVIEWS` of a listed and coordinated repository are skipped (module docstring)."""
    if not connection.execute(LOCK).fetchone()[0]:
        return 0
    name = f"compare_{subject}"
    found, rebuilding = connection.execute(POSITION, (name,)).fetchone()  # the rows are seeded by the migration
    if rebuilding:
        return 0  # the mirror is rebuilt (agent_hub.ghmirror.rebuild): nothing is compared until its replay ends
    after = FIRST if found is None else UUID(str(found))
    if subject == "pull":
        rows = connection.execute(PULLS, (after, page)).fetchall()
        judged, cause_of = rows, pull_cause
    else:
        rows = connection.execute(REVIEWS, (records, after, page)).fetchall()
        judged, cause_of = [row for row in rows if not row[SKIPPED]], review_cause
    if judged:
        _page(connection, subject, judged, cause_of, now)
    connection.execute(MOVE, (rows[-1][0] if len(rows) == page else None, now, name))
    return len(rows)


def run(context: Any, clock: Callable[[], datetime] | None = None, pages: int = PAGES) -> int:
    """One pass of every table (module docstring): the rows read; the switch `records_decide` is read once per pass."""
    now_of = clock or context.clock
    records = bool(context.config.features.enabled(RECORDS_DECIDE))
    compared = 0
    for subject in ("pull", "review"):
        for _ in range(pages):
            with transaction(context.pool) as connection:
                done = compare_page(connection, subject, now_of(), PAGE, records=records)
            compared += done
            if done < PAGE:
                break
    return compared


def run_job(context: Any) -> None:
    """The job `ghmirror.compare`: one pass while the switch `github_mirror` is on."""
    if context.config.features.enabled(GITHUB_MIRROR):
        run(context)
