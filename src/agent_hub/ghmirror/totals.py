"""The running totals of the mirror's figures and their check (ADR-2032 S3a; REVIEW.md "Every hub call within 100 ms").

The figures of the mirror (`agent_hub.ghmirror.figures`: the hub's textfile and `GET /v1/platform/github-mirror`) read
no row that grows with the data. They read `hub.gh_total`, whose rows the statements that change the counted rows move
in the same statement, so a total and its rows commit or roll back together:

| Figure | Label, name | Total of | Moved by |
|---|---|---|---|
| `count` | outcome, name | `count` of `hub.gh_count`, every day | the projector's and the comparison's `COUNT` |
| `difference` | subject, cause | rows of `hub.gh_compare` | the comparison's `COUNT`, stored cause to new |
| `held` | subject, cause | held rows of `hub.gh_compare` | the comparison's `COUNT`, held cause to new |
| `reason` | kind, cause | open rows of `hub.gh_sync_reason` | `OPEN` +1, `CLOSE`, `REPAIR` -1, `SUPERSEDE` 0 |

The comparison's `count` names its outcomes `pull` and `review` by cause and the outcome `settled` by subject (a held
difference that returned to `equal` within the settling time, `agent_hub.ghmirror.compare`); `held` is a gauge of the
rows whose `held_since` is set (follow-up of S3a).

The paths that change the counted rows and what they do to the totals:

- the projector's step (`agent_hub.ghmirror.projector`): its `COUNT` adds to the day's row and to the total in one
  statement; a delivery's savepoint that is rolled back takes the moves of its `OPEN` and `CLOSE` with it, and a step
  that is rolled back whole (`projector.DATABASE_ERRORS`) takes every move with it;
- the comparison's page and its page of the held rows whose hold ran out (`agent_hub.ghmirror.compare`): its `COUNT`
  adds the counted and the settled differences to their days' rows and to their totals, moves each changed row's
  `difference` from its stored cause to the new one and a held row's `held` from its held cause (-1 when its hold
  ends, +1 when one starts), in the page's transaction, which also writes `held_since`; nothing deletes a row of
  `hub.gh_compare`;
- a rebuild (`agent_hub.ghmirror.rebuild`): its clearing deletes no counted row and no row of `hub.gh_compare`, its
  replay counts nothing, and the comparison pauses while it runs, so the `count`, `difference` and `held` totals stay
  as they were; a held row keeps its `held_since` and is decided at the first look after the replay, against the
  rebuilt mirror (a day with a rebuild is no clean day anyway); a reason its `REPAIR` closes and one a delivery that
  fails again opens (`OPEN`) move their totals;
- a refused fact or a tie opens its reason through `OPEN` once, and a later failing delivery supersedes an open reason
  of its cause (`SUPERSEDE`: -1 and +1 in one statement); two hub processes take turns through the try locks of
  the projector and of the comparison, and the two never move the same total (the comparison's labels are `pull`,
  `review` and `settled` of `count` and every `difference` and `held`; the projector's are every other).

**The names' bound.** A delivery is counted by the name of its event or `<event>.<action>`, of whatever event GitHub
sends, so the total of an outcome keeps at most `NAMES_MAX` names and adds every further name to the name `OTHER`; the
day's rows of `hub.gh_count` keep the true names. With the closed labels and causes `hub.gh_total` so holds at most
`ROWS_MAX` rows, and the figures read all of them.

**The check** (`check`, `agent-hub ghmirror totals`): in one snapshot (REPEATABLE READ, read only) the rows are counted
again in pages of `PAGE` by their keys - `hub.gh_count` by its primary key, `hub.gh_compare` by its primary key (each
row under its cause, and under `held` when its `held_since` is set), the open reasons by the partial index
`gh_sync_reason_open` - and compared with `hub.gh_total`: a counted name the total
does not name belongs to `OTHER`. Every statement reads at most one page; the check prints each drift and exits 1 when
there is one. A drift is a defect of a statement that moves a total: it is reported, not repaired, and the fix of that
defect brings the repair of the totals it left.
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
ROWS_MAX = len(OUTCOMES) * (NAMES_MAX + 1) + 4 + 2 * 7 + 2 + 2 * 8 + 2 * 2 + 5 * 5
"""Rows `hub.gh_total` holds at most: the names of the four outcomes with `OTHER`, the ties of four tables, the
differences found of two subjects by seven causes, the settled differences of two subjects, the rows of
`hub.gh_compare` by two subjects and eight causes, the held rows by two subjects and the two causes that are held, and
the open reasons of five kinds by five causes."""
PAGE = 5_000
"""Rows one statement of the check reads."""

READ = "SELECT figure, label, name, count FROM hub.gh_total WHERE count > 0 ORDER BY figure, label, name"
"""The totals the figures show (`agent_hub.ghmirror.figures.measure`); at most `ROWS_MAX` rows."""
STORED = "SELECT figure, label, name, count FROM hub.gh_total"
COUNTS = (
    "SELECT day, outcome, name, count FROM hub.gh_count WHERE (day, outcome, name) > (%s, %s, %s)"
    " ORDER BY day, outcome, name LIMIT %s"
)
COMPARED = (
    "SELECT id, subject, cause, held_since IS NOT NULL FROM hub.gh_compare WHERE id > %s ORDER BY id LIMIT %s"
)
OPEN_REASONS = (
    "SELECT kind, object_id, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL AND (kind, object_id) > (%s, %s)"
    " ORDER BY kind, object_id LIMIT %s"
)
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


def _compared(connection: Any, page: int) -> Iterator[tuple[str, str, bool]]:
    after = UUID(int=0)
    while True:
        rows = connection.execute(COMPARED, (after, page)).fetchall()
        yield from ((str(row[1]), str(row[2]), bool(row[3])) for row in rows)
        if len(rows) < page:
            return
        after = UUID(str(rows[-1][0]))


def _open_reasons(connection: Any, page: int) -> Iterator[tuple[str, str]]:
    """The open reasons by the partial index, a page ending before the last object it reached unless it is short: an
    object has at most one open reason per cause, so a page of more rows than causes always moves on."""
    after: tuple[str, int] = ("", 0)
    while True:
        rows = connection.execute(OPEN_REASONS, (*after, page)).fetchall()
        if len(rows) < page:
            yield from ((str(row[0]), str(row[2])) for row in rows)
            return
        last = (str(rows[-1][0]), int(rows[-1][1]))
        kept = [row for row in rows if (str(row[0]), int(row[1])) != last]
        if not kept:
            raise ValueError(f"a page of {page} rows holds no more than one object's open reasons")
        yield from ((str(row[0]), str(row[2])) for row in kept)
        after = (str(kept[-1][0]), int(kept[-1][1]))


def expected(connection: Any, stored: dict[Key, int], page: int = PAGE) -> Counter[Key]:
    """The totals the rows give, in the caller's transaction (module docstring)."""
    found = Counter[Key]()
    for outcome, name, count in _counts(connection, page):
        found["count", outcome, name if ("count", outcome, name) in stored else OTHER] += count
    for subject, cause, held in _compared(connection, page):
        found["difference", subject, cause] += 1
        if held:
            found["held", subject, cause] += 1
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
