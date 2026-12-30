"""The nights a measured repository got no measuring run (ADR-2852 point 2, migrations
`20261230102058_measuring_nights` and `20261230123852_measuring_night_left`), kept by the job `measuring.night` with a
reason of the fixed list `REASONS`, so that a silent night is seen.

- The row of the coming night is open. One found open without `left_at` after its window shows that the repository was
  measured, so a night in which the hub never ran is named afterwards, as is every night between.
- One call of `keep` adds `PER_PASS` nights of such a gap per repository at most, the oldest first, and only ones without
  a row. A pass calls it once; when earlier passes could not record, it calls it up to three times per kept night, of
  which it writes up to `observed.KEPT`: 31 * 3 * 30 = 2,790 nights per repository at most. While more are missing, the
  newest one it added stays open as the marker: the next call goes on after it, over the nights that have their row
  already, until every night of the gap has one.
- A night closes once its window has passed: without a reason when it had a run, whatever became of that run, else with
  what the last pass within the window found (`note`), or `NO_PASS` when there was no pass.
- A night that has passed and is closed never changes: the marker is always a row of the same pass. Only what a
  pass saw while the window was ahead and could not record is written later, with the `over` of that pass
  (`agent_hub.measuring.observed`).
- A closed night whose window has not passed is one the hub before `left_at` closed too early, because its repository
  had left. It opens again for a measured repository, without its reason: `waits` keeps what the last pass had found.
  What a pass does with every other state of a row stands in the table of ADR-2852.
- The coming night of a repository that is not measured any more stays open and keeps since when (`left_at`). One a pass
  finds back before the window ended has its night again. One that is back later has only the reason a pass within the
  window found, and none of the nights between, which begin again with the coming one.
- A night begins with the row the hub opened for it: the nights before a repository was measured have none.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.measuring import plan, store

RUN_UNDER_WAY = "run_under_way"
"""Another run of the repository, by hand or of an earlier night, had not ended."""
START_FAILED = "start_failed"
"""The start of the run failed with an error of the hub, which the log names."""
NO_PASS = "no_pass"
"""The job `measuring.night` never looked at the repository within the window: the hub was down, or the job stood."""
REASONS = (
    plan.NO_TASK,
    RUN_UNDER_WAY,
    plan.NOT_READ,
    plan.LISTS_NOT_READ,
    plan.LISTS_MOVED,
    START_FAILED,
    NO_PASS,
)
PER_PASS = 30
"""The most missed nights of a repository one call of `keep` adds after the hub was down; the next one adds the ones
after."""
_DAY = timedelta(days=1)

_MISSING = (
    "SELECT g.repo_id, m.night FROM unnest(%(repos)s::uuid[], %(oldest)s::date[]) AS g(repo_id, oldest),"
    " LATERAL (SELECT g.oldest + s.n AS night FROM generate_series(1, LEAST(%(over)s::date - g.oldest,"
    " %(limit)s + (SELECT count(*)::integer FROM hub.measuring_night h WHERE h.repo_id = g.repo_id"
    " AND h.night > g.oldest AND h.night <= %(over)s))) AS s(n)"
    " WHERE NOT EXISTS (SELECT FROM hub.measuring_night n WHERE n.repo_id = g.repo_id AND n.night = g.oldest + s.n)"
    " ORDER BY s.n LIMIT %(limit)s) m ORDER BY m.night"
)
"""The nights without a row after the oldest open one of a repository, the oldest first. It looks at `limit` nights and
one more per row that is there already, whatever the length of the outage: so many always hold `limit` nights without a
row, or reach the last one. The rows there are the coming nights of passes that added `PER_PASS` nights of the gap each,
so they are one per `PER_PASS` nights of the gap at most."""
_OPEN = (
    "INSERT INTO hub.measuring_night AS n (id, org_id, repo_id, night)"
    " SELECT * FROM unnest(%(ids)s::uuid[], %(orgs)s::uuid[], %(repos)s::uuid[], %(nights)s::date[])"
    " ON CONFLICT (repo_id, night) DO UPDATE SET closed_at = NULL, reason = NULL, left_at = NULL"
    " WHERE n.closed_at IS NOT NULL AND n.night > %(over)s"
)
"""A row that is there already stays as it is, but for a closed one whose window has not passed: it opens as that of a
measured repository. `waits` stays, which a closing copied to `reason`, until a pass finds another reason."""
_SEEN = (
    "UPDATE hub.measuring_night SET left_at = CASE WHEN repo_id = ANY(%(measured)s::uuid[]) THEN NULL"
    " ELSE %(now)s::timestamptz END WHERE closed_at IS NULL AND night > %(over)s"
    " AND (repo_id = ANY(%(measured)s::uuid[])) = (left_at IS NOT NULL)"
)
"""The coming nights of the repositories that left since the last pass, and of those that are back."""
_LEFT = (
    "UPDATE hub.measuring_night n SET left_at = l.at"
    " FROM unnest(%(repos)s::uuid[], %(times)s::timestamptz[]) AS l(repo_id, at)"
    " WHERE n.repo_id = l.repo_id AND n.closed_at IS NULL AND n.night > %(over)s"
)
_CLOSE = (
    "UPDATE hub.measuring_night n SET closed_at = %(now)s, reason = CASE"
    " WHEN EXISTS (SELECT FROM hub.measuring_run m WHERE m.repo_id = n.repo_id AND m.night = n.night) THEN NULL"
    " WHEN n.left_at IS NOT NULL THEN n.waits"
    " WHEN n.repo_id = ANY(%(measured)s::uuid[])"
    " OR EXISTS (SELECT FROM hub.measuring_night l WHERE l.repo_id = n.repo_id AND l.night > n.night)"
    " THEN COALESCE(n.waits, %(no_pass)s) ELSE n.waits END"
    " WHERE n.closed_at IS NULL AND n.night <= %(over)s"
    " AND NOT EXISTS (SELECT FROM unnest(%(behind)s::uuid[], %(reached)s::date[]) AS b(repo_id, night)"
    " WHERE b.repo_id = n.repo_id AND b.night = n.night)"
)
"""The night of a repository that left before it passed (`left_at`), or that no pass finds measured since, has no reason
unless a pass within the window found why no run began. A row with a later one is a missed night all the same: the hub
added it while the repository was measured. The marker of a gap (`behind`, `reached`) stays open for the next pass."""


def keep(connection: store.Connection, measured: Sequence[tuple[UUID, UUID]], over: date, now: datetime) -> None:
    """Close the nights up to `over`, the last one whose window has passed, and open the coming one of every measured
    repository `(organization, repository)`; one read and nothing else while each has that night open, no night waits to
    be closed and no repository left or came back."""
    rows = connection.execute(
        "SELECT repo_id, night, left_at IS NOT NULL FROM hub.measuring_night WHERE closed_at IS NULL"
    ).fetchall()
    here = [repo_id for _org, repo_id in measured]
    if any(night > over and left == (repo_id in here) for repo_id, night, left in rows):
        connection.execute(_SEEN, {"measured": here, "now": now, "over": over})
    known: dict[UUID, list[date]] = {}
    for repo_id, night, left in rows:
        if night > over or not left:  # no night is missed after one the repository left before
            known.setdefault(repo_id, []).append(night)
    coming = over + _DAY
    if all(night > over for _repo, night, _left in rows) and all(coming in known.get(repo, []) for repo in here):
        return
    # the nights of a repository without an open row begin with the coming one
    missing = _missing(connection, {repo: min(known[repo]) for repo in here if repo in known}, over)
    opened: list[tuple[UUID, UUID, date]] = []
    behind: list[tuple[UUID, date]] = []
    for org_id, repo_id in measured:
        found = missing.get(repo_id, [])
        added = found[:PER_PASS]
        if len(found) > PER_PASS:
            behind.append((repo_id, added[-1]))
        opened += [(org_id, repo_id, night) for night in (*added, coming)]
    connection.execute(
        _OPEN,
        {
            "ids": [uuid7() for _row in opened],
            "orgs": [org_id for org_id, _repo, _night in opened],
            "repos": [repo_id for _org, repo_id, _night in opened],
            "nights": [night for _org, _repo, night in opened],
            "over": over,
        },
    )
    connection.execute(
        _CLOSE,
        {
            "now": now,
            "over": over,
            "measured": here,
            "no_pass": NO_PASS,
            "behind": [repo_id for repo_id, _night in behind],
            "reached": [night for _repo, night in behind],
        },
    )


def leave(connection: store.Connection, left: Mapping[UUID, datetime], over: date) -> None:
    """Keep since when these repositories are away with their coming nights: a pass saw it that could not record it."""
    connection.execute(_LEFT, {"repos": list(left), "times": list(left.values()), "over": over})


def _missing(connection: store.Connection, oldest: dict[UUID, date], over: date) -> dict[UUID, list[date]]:
    """The nights up to `over` without a row, per repository from its `oldest` open night on: at most one more than a
    pass adds, which says that more are missing. Nothing is read while every open night is a coming one."""
    behind = {repo_id: night for repo_id, night in oldest.items() if night < over}
    found: dict[UUID, list[date]] = {}
    if behind:
        asked = {"repos": list(behind), "oldest": list(behind.values()), "over": over, "limit": PER_PASS + 1}
        for repo_id, night in connection.execute(_MISSING, asked).fetchall():
            found.setdefault(repo_id, []).append(night)
    return found


def note(connection: store.Connection, repo_id: UUID, night: date, reason: str) -> None:
    """Keep why no run of the night could start at this pass."""
    connection.execute(
        "UPDATE hub.measuring_night SET waits = %s WHERE repo_id = %s AND night = %s AND closed_at IS NULL"
        " AND waits IS DISTINCT FROM %s",
        (reason, repo_id, night, reason),
    )
