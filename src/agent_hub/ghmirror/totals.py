"""The running totals of the mirror's figures and their check (ADR-2032 S3a; REVIEW.md "Every hub call within 100 ms").

The figures of the mirror (`agent_hub.ghmirror.figures`: the hub's textfile and `GET /v1/platform/github-mirror`) read
no row that grows with the data. They read `hub.gh_total`, whose rows the statements that change the counted rows move
in the same statement, so a total and its rows commit or roll back together:

| Figure | Label, name | Total of | Moved by |
|---|---|---|---|
| `count` | outcome, name | `count` of `hub.gh_count`, every day | the projector's and the comparison's `COUNT` |
| `difference` | subject, cause | rows of `hub.gh_compare` | the comparison's `COUNT`, stored cause to new |
| `reason` | kind, cause | open rows of `hub.gh_sync_reason` | `OPEN` +1, `CLOSE`, `REPAIR` -1, `SUPERSEDE` both |

The paths that change the counted rows and what they do to the totals:

- the projector's step (`agent_hub.ghmirror.projector`): its `COUNT` adds to the day's row and to the total in one
  statement; a delivery's savepoint that is rolled back takes the moves of its `OPEN` and `CLOSE` with it, and a step
  that is rolled back whole (`projector.DATABASE_ERRORS`) takes every move with it;
- the comparison's page (`agent_hub.ghmirror.compare`): its `COUNT` adds the new differences to the day's rows and to
  their totals and moves each changed row's `difference` from its stored cause to the new one, in the page's
  transaction; nothing deletes a row of `hub.gh_compare`;
- a rebuild (`agent_hub.ghmirror.rebuild`): its clearing deletes no counted row, and its replay counts nothing, so the
  `count` and `difference` totals stay as first counted; a reason its `REPAIR` closes and one a delivery that fails
  again opens (`OPEN`) move their totals;
- a refused fact or a tie opens its reason through `OPEN` once, and a later failing delivery supersedes an open reason
  of its cause (`SUPERSEDE`: -1 and +1 in one statement; in a replay +1 alone for a reason beside a later
  delivery's, and -1 alone where its own is open already); two hub processes take turns through the try locks of
  the projector and of the comparison, and the two never move the same total (the comparison's labels are `pull` and
  `review` of `count` and every `difference`; the projector's are every other).

**The names' bound.** A delivery is counted by the name of its event or `<event>.<action>`, of whatever event GitHub
sends, so the total of an outcome keeps at most `NAMES_MAX` names and adds every further name to the name `OTHER`; the
day's rows of `hub.gh_count` keep the true names. With the closed labels and causes `hub.gh_total` so holds at most
`ROWS_MAX` rows, and the figures read all of them.

**The check** (`check`, `agent-hub ghmirror totals`): in one snapshot (REPEATABLE READ, read only) the rows are counted
again in pages of `PAGE` by their keys - `hub.gh_count` by its primary key, `hub.gh_compare` by its primary key, the
open reasons by their ID through the partial index `gh_sync_reason_id_open` - and compared with `hub.gh_total`: a
counted name the total does not name belongs to `OTHER`. Every statement reads at most one page; the check prints each
drift and exits 1 when there is one. A drift is a defect of a statement that moves a total: it is reported, not
repaired, and the fix of that defect brings the repair of the totals it left.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from datetime import date
from typing import Any
from uuid import UUID

NAMES_MAX = 60
"""Names of events or actions the total of one outcome keeps; every further name is added to `OTHER`."""
OTHER = "other"
OUTCOMES = ("projected", "skipped", "failed", "unreadable")
"""The outcomes of a delivery, counted by the name of its event or action."""
ROWS_MAX = len(OUTCOMES) * (NAMES_MAX + 1) + 8 + 2 * 7 + 2 * 8 + 10 * 6
"""Rows `hub.gh_total` holds at most: the names of the four outcomes with `OTHER`, the ties of eight tables (S4 adds
three, the reviews `gh_review`), the differences found of two subjects by seven causes, the rows of `hub.gh_compare` by
two subjects and eight causes and the open reasons of ten kinds (S4 adds three, the reviews `pull_review` and
`review_thread`) by the six causes a reason can stay open with - `tie`,
`field_missing`, `unreadable`, `failed`, `future` and, since ADR-2032 S3b, `moved` (the seventh, `owner`, is only
recorded closed for a delivery)."""
PAGE = 5_000
"""Rows one statement of the check reads."""

READ = "SELECT figure, label, name, count FROM hub.gh_total WHERE count > 0 ORDER BY figure, label, name"
"""The totals the figures show (`agent_hub.ghmirror.figures.measure`); at most `ROWS_MAX` rows."""
STORED = "SELECT figure, label, name, count FROM hub.gh_total"
COUNTS = (
    "SELECT day, outcome, name, count FROM hub.gh_count WHERE (day, outcome, name) > (%s, %s, %s)"
    " ORDER BY day, outcome, name LIMIT %s"
)
COMPARED = "SELECT id, subject, cause FROM hub.gh_compare WHERE id > %s ORDER BY id LIMIT %s"
OPEN_REASONS = "SELECT id, kind, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL AND id > %s ORDER BY id LIMIT %s"
"""A page of the open reasons by the partial index `gh_sync_reason_id_open` (`id`), forward from the last ID read."""
SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
STATEMENTS = (READ, STORED, COUNTS, COMPARED, OPEN_REASONS)
"""The statements of the totals beside the moving ones; `tests/platform/hub/ghmirror/test_timing.py` times each."""

Key = tuple[str, str, str]


def _counts(connection: Any, page: int) -> Iterator[tuple[str, str, int]]:
    after: tuple[Any, ...] = (date(1, 1, 1), "", "")
    while True:
        rows = connection.execute(COUNTS, (*after, page)).fetchall()
        yield from ((str(row[1]), str(row[2]), int(row[3])) for row in rows)
        if len(rows) < page:
            return
        after = tuple(rows[-1][:3])


def _compared(connection: Any, page: int) -> Iterator[tuple[str, str]]:
    after = UUID(int=0)
    while True:
        rows = connection.execute(COMPARED, (after, page)).fetchall()
        yield from ((str(row[1]), str(row[2])) for row in rows)
        if len(rows) < page:
            return
        after = UUID(str(rows[-1][0]))


def _open_reasons(connection: Any, page: int) -> Iterator[tuple[str, str]]:
    """The open reasons by their unique ID (`OPEN_REASONS`), so a page moves on however many owners hold open reasons
    of one object (ADR-2032 S3b)."""
    after = UUID(int=0)
    while True:
        rows = connection.execute(OPEN_REASONS, (after, page)).fetchall()
        yield from ((str(row[1]), str(row[2])) for row in rows)
        if len(rows) < page:
            return
        after = UUID(str(rows[-1][0]))


def expected(connection: Any, stored: dict[Key, int], page: int = PAGE) -> Counter[Key]:
    """The totals the rows give, in the caller's transaction (module docstring)."""
    found = Counter[Key]()
    for outcome, name, count in _counts(connection, page):
        found["count", outcome, name if ("count", outcome, name) in stored else OTHER] += count
    for subject, cause in _compared(connection, page):
        found["difference", subject, cause] += 1
    for kind, cause in _open_reasons(connection, page):
        found["reason", kind, cause] += 1
    return found


def check(connection: Any, page: int = PAGE) -> list[dict[str, Any]]:
    """Each total that differs from its rows (module docstring), in the caller's transaction, which the caller opens as
    the snapshot (`SNAPSHOT`); empty when every total holds."""
    stored = {(str(row[0]), str(row[1]), str(row[2])): int(row[3]) for row in connection.execute(STORED).fetchall()}
    found = expected(connection, stored, page)
    return [
        {"figure": key[0], "label": key[1], "name": key[2], "total": stored.get(key, 0), "rows": found.get(key, 0)}
        for key in sorted(set(stored) | set(found))
        if stored.get(key, 0) != found.get(key, 0)
    ]
