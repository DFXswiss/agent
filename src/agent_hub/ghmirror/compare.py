"""The mirror in comparison with the hub's pull reader (ADR-2032 section 3.7, plan section 8 package S3).

The job `ghmirror.compare` walks `hub.core_pull` and `hub.core_review` in pages of `PAGE` rows by their primary key,
from a position of its own per table (`hub.gh_position`, the rows `compare_pull` and `compare_review`; a short page
starts the walk again), and compares each row with the mirror. The reader's rows are what today's reconciliation and
the reads after deliveries wrote: until the anchor of plan section 5.4 exists (package S7), they are the answer of
GitHub the mirror is compared with. The result of each row is kept in `hub.gh_compare` (its cause, the fields that
differ, since when, and since when a difference is held). Nothing reads the mirror's answer: it is measured, not used.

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

**The settling time** (follow-up of S3a, the owner's rule: "a settling time covers only a difference that a delivery in
flight explains, every other difference still breaks the clean day"). The pull reader and the projector learn of the
same change of GitHub at different moments, so a row can differ for seconds and then agree. Such a difference is first
held, not counted:

- Only the causes a delivery in flight can explain are held (`HELD`): `mirror_behind` - the reader has read a change
  whose delivery the mirror has not stored or projected yet - and `core_behind` - the mirror has projected a delivery
  the reader has not read yet. Every other cause (`repository_unknown`, `not_projected`, `projection`, `tie` and, of a
  review record, `ended`) is counted at once, as before; a review record has no cause that can be held.
- And only while the delivery in flight is plausible from facts the hub holds (`explained`), never from the clock alone:
  - `mirror_behind`: GitHub's time of the change the reader holds (`core_pull.updated_at`) lies less than
    `SETTLE_MAX_SECONDS` before the comparison's time - its delivery may not have arrived yet -, or the projector has
    not yet projected a stored delivery that arrived no later than `SETTLE_MAX_SECONDS` after that change (the arrival
    of the oldest stored delivery after the projector's position, read with the position, `POSITION`). The explanation
    cannot hold, and the difference is counted at once, when the change is older than the settling time and the
    projector has projected every delivery that arrived up to one settling time after it, and the mirror still lacks
    the change;
  - `core_behind`: the reader has neither read the pull request nor started a reconciliation of its repository that
    completed since the delivery that wrote the mirror's fact arrived: the newer of `core_pull.read_at` and
    `core_repo.reconciled_at` (both the hub's clock, the reader's mark of what it has seen, ADR-1490) is older than
    that delivery's `received_at` (`gh_pull.written_at`, the hub's clock). A reader that read or reconciled after the
    delivery arrived and still holds the older fact has no delivery in flight: counted at once. (GitHub's own times of
    the two facts cannot decide it: a pull request changed after a week without change has a week between them while
    its delivery is seconds old.)
- A held row keeps since when it is held (`gh_compare.held_since`; a change of its fields or between the two held
  causes keeps it). It is counted as a difference of its cause only when it has lasted longer than the settling time
  (`held_since` older than `SETTLE_MAX_SECONDS`) and still differs, on the UTC day its hold began. When it returns to
  `equal` first, it is counted as `settled` (`hub.gh_count`, outcome `settled`, name the subject, on the UTC day its
  hold began), so the volume of transient differences stays visible, and it breaks nothing. A held row that changes to
  a cause that is not held, or whose explanation no longer holds, is counted at once.
- A held row is decided at the first look after its settling time ran out: each pass first takes the held rows whose
  hold has run out, at most `DUE_LIMIT`, the oldest first, by the partial index `gh_compare_held` (`DUE`), whatever
  the walk's position - at 50 000 pull requests the walk comes back to a row only after 25 minutes. A held row whose
  pull request the reader no longer holds (deleted, or created again under a new ID) is counted as a difference of its
  stored cause when its hold runs out.
- Every other change of a row's cause to a difference is counted at once in `hub.gh_count` on the UTC day of the
  change, outcome `pull` or `review`, by its cause - a row that stays at its cause is not counted again, one that turns
  equal and differs again later is counted again.

`SETTLE_MAX_SECONDS` is the time a delivery in flight needs under normal lag: the reader learns of a delivery's change
either from its hand-off (the relay's pass of 1 s, the reader's pass of 1 s and one read of at most 20 s,
`agent_hub.pulls.github_app.TIMEOUT_SECONDS`) or, when it is not handed the delivery (an `app` hook while
`agent_hub.webhooks.relay.APP_HOOK_HANDOFF` is off, a failed hand-off), from its next reconciliation of the repository:
at most `agent_hub.pulls.github_app.RECONCILE_SECONDS` (60 s) until it starts, one page read of at most 20 s, the queued
full read of at most 20 s in the reader's next pass of 1 s: 60 + 20 + 20 + 1 = 101 s. The mirror learns of a change
from its delivery: GitHub gives a delivery at most 10 s, then the projector's pass of 1 s: 11 s. So 101 s covers both.
The comparison's own pass (30 s) is not added: a hold starts when the comparison first sees the difference, never before
the change, and is decided at the first pass after it ran out, so a held row is decided 101 to 131 s after its hold
began. A reader throttled to its slow reconciliation (300 s) is no normal lag: its differences are counted.

Each page is one transaction of seven kinds of statement, at most seven statements, every one by a primary key, a
unique index or the partial index of the open reasons: the try lock (`LOCK`; a second comparison takes no page and
counts nothing), the position with the state of a rebuild of the mirror and the arrival of the projector's oldest
waiting delivery (`POSITION`, share-locking the projector's row for the page; while one is requested, clears or replays,
`agent_hub.ghmirror.rebuild`, no page is taken), the page with the mirror's rows (`PULLS`, `REVIEWS`), the stored
results of its rows (`STORED`), the changed results (`WRITE`), the counts with the moves of the running totals in one
statement (`COUNT`, `agent_hub.ghmirror.totals`: each changed row's cause moves from its stored cause to the new one, a
held row's from its held cause) and the new position (`MOVE`). The held rows whose hold ran out are one transaction of
at most six statements: `LOCK`, `POSITION`, `DUE` (by `gh_compare_held`), `PULLS_AT` (their pull requests by the primary
key of `hub.core_pull`), `WRITE` and `COUNT`. The job runs every `PASS_SECONDS` while the switch `github_mirror` is on:
the held rows' page, then at most `PAGES` pages per table. This settling time is part of the comparison's correctness
and has no switch of its own.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR

PASS_SECONDS = 30.0
PAGE = 200
PAGES = 5
"""Pages per table and pass: 1 000 rows of each table every 30 seconds, so a walk of 50 000 pull requests takes 25
minutes (plan section 9: 50 repositories and 50 000 pull requests)."""
SETTLE_MAX_SECONDS = 101.0
"""The settling time: how long a difference a delivery in flight explains is held before it is counted (module
docstring: the reader's reconciliation of 60 s, a page read and a full read of at most 20 s each, the reader's pass of
1 s). One constant, the same in every environment; `tests/platform/hub/ghmirror/test_settling.py` checks the sum."""
SETTLE = timedelta(seconds=SETTLE_MAX_SECONDS)
DUE_LIMIT = 200
"""Held rows whose settling time ran out that one pass decides at most, the oldest first; the rest the next pass."""
HELD = frozenset({"mirror_behind", "core_behind"})
"""The causes a delivery in flight can explain, the only ones that are held (module docstring)."""
SETTLED = "settled"
"""The outcome of `hub.gh_count` of a held difference that returned to `equal` within the settling time; its name is the
subject."""
GHOST = "ghost"
"""GitHub's name of a deleted account, kept by the reader for an author it cannot name (`agent_hub.pulls.graphql`)."""

LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('hub.gh_compare'))"
"""One comparison at a time: a try, so a second hub process never waits in a statement (the projector's `LOCK`)."""
_PULL_ROWS = (
    "SELECT c.id, c.state, c.draft, c.head_sha, c.head, c.base, c.labels, c.author, c.updated_at, g.found, g.state,"
    " g.merged, g.draft, g.head_sha, g.head_ref, g.base_ref, g.labels, g.author_login, g.as_of, m.id IS NOT NULL,"
    " g.tie, GREATEST(c.read_at, r.reconciled_at), g.written_at"
    " FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id"
    " LEFT JOIN LATERAL (SELECT m.id FROM hub.gh_repo m WHERE m.full_name = r.full_name"
    "   ORDER BY m.as_of DESC LIMIT 1) m ON true"
    " LEFT JOIN LATERAL (SELECT true AS found, p.state, p.merged, p.draft, p.head_sha, p.head_ref, p.base_ref,"
    "   p.labels, p.author_login, p.as_of, p.written_at, EXISTS (SELECT 1 FROM hub.gh_sync_reason s"
    "   WHERE s.kind = 'pull' AND s.object_id = p.id AND s.closed_at IS NULL AND s.cause = 'tie') AS tie"
    "   FROM hub.gh_pull p WHERE p.repository_id = m.id AND p.number = c.number) g ON true"
)
PULLS = _PULL_ROWS + " WHERE c.id > %s ORDER BY c.id LIMIT %s"
"""A page of pull requests with the mirror's row of each; beside the compared fields the reader's mark of what it has
seen (the newer of `core_pull.read_at` and `core_repo.reconciled_at`) and the arrival of the delivery that wrote the
mirror's row (`gh_pull.written_at`), which decide whether a `core_behind` is held (`explained`)."""
PULLS_AT = _PULL_ROWS + " WHERE c.id = ANY(%s)"
"""The pull requests of the held rows whose hold ran out (`DUE`), by the primary key of `hub.core_pull`."""
REVIEWS = (
    "SELECT v.id, v.run, v.head_sha, v.result, v.defects, v.model, v.blocks_merge, v.author, a.id, a.run, a.head_sha,"
    " a.outcome, a.defects, a.model, a.blocks_merge, a.author_login, a.ended, EXISTS (SELECT 1 FROM"
    " hub.gh_sync_reason s WHERE s.kind = 'comment' AND s.object_id = a.id AND s.closed_at IS NULL"
    " AND s.cause = 'tie')"
    " FROM hub.core_review v LEFT JOIN hub.gh_a38_review a ON a.id = v.comment_id"
    " WHERE v.id > %s ORDER BY v.id LIMIT %s"
)
STORED = "SELECT id, cause, fields, held_since FROM hub.gh_compare WHERE id = ANY(%s)"
DUE = (
    "SELECT id, cause, fields, held_since FROM hub.gh_compare"
    " WHERE subject = %s AND held_since IS NOT NULL AND held_since < %s ORDER BY held_since LIMIT %s"
)
"""The held rows of a subject whose settling time ran out (`held_since` before the comparison's time less the settling
time), the oldest first, at most `DUE_LIMIT`, by the partial index `gh_compare_held` (`subject`, `held_since`) of the
held rows: the read finds them whatever the walk's position and reads no other row."""
WRITE = (
    "INSERT INTO hub.gh_compare (id, subject, cause, fields, since, held_since)"
    " SELECT t.id, %s, t.cause, string_to_array(t.fields, ','), %s, t.held"
    " FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::timestamptz[]) AS t(id, cause, fields, held)"
    " ON CONFLICT (id) DO UPDATE SET cause = EXCLUDED.cause, fields = EXCLUDED.fields,"
    " since = CASE WHEN (hub.gh_compare.cause, hub.gh_compare.fields) IS DISTINCT FROM (EXCLUDED.cause,"
    " EXCLUDED.fields) THEN EXCLUDED.since ELSE hub.gh_compare.since END, held_since = EXCLUDED.held_since"
)
"""The changed results of a page: `since` moves only when the cause or the fields change, not for the start or end of
a hold alone."""
COUNT = (
    "WITH day AS (INSERT INTO hub.gh_count (day, outcome, name, count)"
    " SELECT t.day, t.outcome, t.name, t.count FROM unnest(%(days)s::date[], %(outcomes)s::text[], %(names)s::text[],"
    " %(counts)s::bigint[]) AS t(day, outcome, name, count)"
    " ON CONFLICT (day, outcome, name) DO UPDATE SET count = hub.gh_count.count + EXCLUDED.count)"
    " INSERT INTO hub.gh_total (figure, label, name, count) SELECT t.figure, t.label, t.name, t.count"
    " FROM unnest(%(figures)s::text[], %(labels)s::text[], %(total_names)s::text[], %(total_counts)s::bigint[])"
    " AS t(figure, label, name, count)"
    " ON CONFLICT (figure, label, name) DO UPDATE SET count = hub.gh_total.count + EXCLUDED.count"
)
"""A page's counts on their UTC days in `hub.gh_count` and the moves of the running totals (`agent_hub.ghmirror.totals`)
in one statement: `count` by each counted difference's subject and cause and by each settled difference's subject,
`difference` by each changed row's stored cause (-1) and new cause (+1), `held` likewise by the held cause of a row
whose hold starts, ends or changes its cause. Each key once per statement (summed in `_Tally`)."""
POSITION = (
    "SELECT p.after_id, r.replay_until IS NOT NULL OR r.clearing OR r.rebuild_requested_at IS NOT NULL,"
    " (SELECT d.received_at FROM hub.github_delivery_raw d WHERE d.seq > r.seq ORDER BY d.seq LIMIT 1)"
    " FROM hub.gh_position p, hub.gh_position r WHERE p.name = %s AND r.name = 'projector' FOR SHARE OF r"
)
"""The comparison's position, the state of a rebuild and the arrival of the oldest stored delivery the projector has
not projected yet (None when it has projected every one; the first row after its position by the primary key of
`hub.github_delivery_raw`), with a share lock on the projector's row until the page's transaction ends: a rebuild's
`START` (and the projector's `ADVANCE`) waits for the page in flight, at most the time of one page, so no page reads
tables the rebuild is clearing."""
MOVE = "UPDATE hub.gh_position SET after_id = %s, moved_at = %s WHERE name = %s"
STATEMENTS = (LOCK, PULLS, PULLS_AT, REVIEWS, STORED, DUE, WRITE, COUNT, POSITION, MOVE)
FIRST = UUID(int=0)
"""The position before the first row: every UUID of a primary key is above it."""

Kept = tuple[str, tuple[str, ...], datetime | None]
"""A stored result: its cause, the fields that differ and since when it is held (None: not held)."""
Counted = tuple[date, str, str]
"""What a row counts in `hub.gh_count`: the UTC day, the outcome (the subject, or `SETTLED`) and the name (the cause,
or the subject)."""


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


def explained(cause: str, row: Sequence[Any], now: datetime, waiting: datetime | None) -> bool:
    """Whether a delivery in flight can explain the difference `cause` of a row of `PULLS` at `now` (module docstring):
    `waiting` is the arrival of the oldest stored delivery the projector has not projected yet, None for none."""
    if cause == "mirror_behind":
        changed: datetime = row[8]  # GitHub's time of the change the reader holds
        return changed > now - SETTLE or (waiting is not None and waiting <= changed + SETTLE)
    if cause == "core_behind":
        seen, arrived = row[21], row[22]  # the reader's mark of what it has seen, the mirror's delivery's arrival
        return seen < arrived
    return False


def settle(
    subject: str, before: Kept | None, cause: str, explains: bool, now: datetime
) -> tuple[datetime | None, Counted | None]:
    """The hold of a row's new result and what it counts (module docstring): `before` its stored result, `cause` its
    new cause, `explains` whether a delivery in flight explains it (`explained`, only for a cause of `HELD`)."""
    held = None if before is None else before[2]
    if held is not None:  # a held difference, not counted yet
        if cause == "equal":
            return None, (utc_day(held), SETTLED, subject)
        if cause in HELD and explains and held >= now - SETTLE:
            return held, None  # the hold goes on, also across the two held causes and changed fields
        return None, (utc_day(held), subject, cause)
    if cause == "equal" or (before is not None and before[0] == cause):
        return None, None  # no difference, or one counted already at this cause
    if cause in HELD and explains:
        return now, None
    return None, (utc_day(now), subject, cause)


def utc_day(moment: datetime) -> date:
    """The UTC day of a time, whatever the time zone the database answered it in."""
    return moment.astimezone(UTC).date()


@dataclass
class _Tally:
    """The changed results of a page and its counts and moves of the running totals (`COUNT`)."""

    subject: str
    changed: list[tuple[UUID, str, str, datetime | None]] = field(default_factory=list)
    counted: Counter[Counted] = field(default_factory=Counter)
    moved: Counter[tuple[str, str, str]] = field(default_factory=Counter)

    def take(self, key: UUID, before: Kept | None, after: Kept, counted: Counted | None) -> None:
        """One row's new result `after` against its stored one `before`, and what it counts."""
        if counted is not None:
            self.counted[counted] += 1
            self.moved["count", counted[1], counted[2]] += 1
        if before == after:
            return
        cause, fields, held = after
        self.changed.append((key, cause, ",".join(fields), held))
        if before is None or before[0] != cause:
            self.moved["difference", self.subject, cause] += 1
            if before is not None:
                self.moved["difference", self.subject, before[0]] -= 1
        if before is not None and before[2] is not None:
            self.moved["held", self.subject, before[0]] -= 1
        if held is not None:
            self.moved["held", self.subject, cause] += 1

    def write(self, connection: Any, now: datetime) -> None:
        """`WRITE` the changed results and `COUNT` the counts and moves, each only when there is one."""
        if self.changed:
            connection.execute(
                WRITE,
                (
                    self.subject,
                    now,
                    [item[0] for item in self.changed],
                    [item[1] for item in self.changed],
                    [item[2] for item in self.changed],
                    [item[3] for item in self.changed],
                ),
            )
        counted = sorted(self.counted.items())
        moved = [(key, count) for key, count in sorted(self.moved.items()) if count]
        if counted or moved:
            connection.execute(
                COUNT,
                {
                    "days": [key[0] for key, _ in counted],
                    "outcomes": [key[1] for key, _ in counted],
                    "names": [key[2] for key, _ in counted],
                    "counts": [count for _, count in counted],
                    "figures": [key[0] for key, _ in moved],
                    "labels": [key[1] for key, _ in moved],
                    "total_names": [key[2] for key, _ in moved],
                    "total_counts": [count for _, count in moved],
                },
            )


def _kept(row: Sequence[Any]) -> tuple[UUID, Kept]:
    return UUID(str(row[0])), (str(row[1]), tuple(row[2]), row[3])


def _judge(
    tally: _Tally,
    rows: Sequence[Sequence[Any]],
    stored: dict[UUID, Kept],
    cause_of: Callable[..., Any],
    now: datetime,
    waiting: datetime | None,
) -> set[UUID]:
    """Each row's new result against its stored one into `tally`; the keys of the rows."""
    seen: set[UUID] = set()
    for row in rows:
        key = UUID(str(row[0]))
        seen.add(key)
        cause, fields = cause_of(row)
        before = stored.get(key)
        explains = cause in HELD and explained(cause, row, now, waiting)
        held, counted = settle(tally.subject, before, cause, explains, now)
        tally.take(key, before, (cause, fields, held), counted)
    return seen


def _page(
    connection: Any,
    subject: str,
    rows: Sequence[Sequence[Any]],
    cause_of: Callable[..., Any],
    now: datetime,
    waiting: datetime | None = None,
) -> None:
    """Keep the result of each row of a page and count it (module docstring)."""
    stored = dict(_kept(row) for row in connection.execute(STORED, ([row[0] for row in rows],)).fetchall())
    tally = _Tally(subject)
    _judge(tally, rows, stored, cause_of, now, waiting)
    tally.write(connection, now)


def _position(connection: Any, name: str) -> tuple[Any, bool, datetime | None]:
    found, rebuilding, waiting = connection.execute(POSITION, (name,)).fetchone()  # seeded by the migration
    return found, bool(rebuilding), waiting


def compare_page(connection: Any, subject: str, now: datetime, page: int = PAGE) -> int:
    """Compare the next page of `subject` (`pull` or `review`) in the caller's transaction; the rows compared, 0 when
    another comparison holds the lock (`LOCK`) or the mirror is rebuilt."""
    if not connection.execute(LOCK).fetchone()[0]:
        return 0
    name = f"compare_{subject}"
    found, rebuilding, waiting = _position(connection, name)
    if rebuilding:
        return 0  # the mirror is rebuilt (agent_hub.ghmirror.rebuild): nothing is compared until its replay ends
    after = FIRST if found is None else UUID(str(found))
    statement, cause_of = (PULLS, pull_cause) if subject == "pull" else (REVIEWS, review_cause)
    rows = connection.execute(statement, (after, page)).fetchall()
    if rows:
        _page(connection, subject, rows, cause_of, now, waiting)
    connection.execute(MOVE, (rows[-1][0] if len(rows) == page else None, now, name))
    return len(rows)


def due_page(connection: Any, now: datetime, limit: int = DUE_LIMIT) -> int:
    """Decide the held pull requests whose settling time ran out (module docstring) in the caller's transaction: the
    rows decided, 0 when another comparison holds the lock or the mirror is rebuilt. A review record is never held."""
    if not connection.execute(LOCK).fetchone()[0]:
        return 0
    _found, rebuilding, waiting = _position(connection, "compare_pull")
    if rebuilding:
        return 0  # as a page: the held rows are decided after the replay, against the rebuilt mirror
    stored = dict(_kept(row) for row in connection.execute(DUE, ("pull", now - SETTLE, limit)).fetchall())
    if not stored:
        return 0
    rows = connection.execute(PULLS_AT, (list(stored),)).fetchall()
    tally = _Tally("pull")
    seen = _judge(tally, rows, stored, pull_cause, now, waiting)
    for key in sorted(set(stored) - seen):  # the reader no longer holds its pull request: the hold ran out unexplained
        cause, fields, held = stored[key]
        began = held or now  # `DUE` reads held rows only, so `held` is set
        tally.take(key, stored[key], (cause, fields, None), (utc_day(began), "pull", cause))
    tally.write(connection, now)
    return len(stored)


def run(context: Any, clock: Callable[[], datetime] | None = None, pages: int = PAGES) -> int:
    """One pass (module docstring): the held rows whose hold ran out, then every table; the rows decided and
    compared."""
    now_of = clock or context.clock
    with transaction(context.pool) as connection:
        compared = due_page(connection, now_of())
    for subject in ("pull", "review"):
        for _ in range(pages):
            with transaction(context.pool) as connection:
                done = compare_page(connection, subject, now_of(), PAGE)
            compared += done
            if done < PAGE:
                break
    return compared


def run_job(context: Any) -> None:
    """The job `ghmirror.compare`: one pass while the switch `github_mirror` is on."""
    if context.config.features.enabled(GITHUB_MIRROR):
        run(context)
