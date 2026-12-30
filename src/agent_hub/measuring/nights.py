"""The nights a measured repository got no measuring run (ADR-2852 point 2, migration
`20261230102058_measuring_nights`), kept by the job `measuring.night` with a reason of the fixed list `REASONS`, so that
a silent night is seen.

- The row of the coming night is open. Whoever finds it open after its window knows that the repository was measured, so
  a night in which the hub never ran is named afterwards, as is every night between.
- One pass adds `PER_PASS` nights of such a gap at most. While nights are missing, the newest one it added stays open
  beside the coming night: there the next pass goes on, until every night of the gap has its row.
- A night closes once its window has passed: without a reason when it had a run, whatever became of that run, else with
  what the last pass within the window found (`note`), or `NO_PASS` when there was no pass.
- A night begins with the row the hub opened for it: the nights before a repository was measured have none.
"""

from __future__ import annotations

from collections.abc import Sequence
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
"""The most missed nights of a repository one pass adds after the hub was down; the next pass adds the ones after."""
_DAY = timedelta(days=1)

_OPEN = (
    "INSERT INTO hub.measuring_night (id, org_id, repo_id, night)"
    " SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %s::date[])"
    " ON CONFLICT (repo_id, night) DO UPDATE SET reason = NULL, closed_at = NULL"
)
"""A row that is there already belongs to a night before which the repository was not measured for a while, or to one
that passed while the nights before it were still being added; its `waits` stays."""
_CLOSE = (
    "UPDATE hub.measuring_night n SET closed_at = %(now)s, reason = CASE"
    " WHEN EXISTS (SELECT FROM hub.measuring_run m WHERE m.repo_id = n.repo_id AND m.night = n.night) THEN NULL"
    " WHEN n.repo_id = ANY(%(measured)s::uuid[]) THEN COALESCE(n.waits, %(no_pass)s) ELSE n.waits END"
    " WHERE n.closed_at IS NULL AND (n.night <= %(over)s OR NOT n.repo_id = ANY(%(measured)s::uuid[]))"
    " AND NOT EXISTS (SELECT FROM unnest(%(behind)s::uuid[], %(reached)s::date[]) AS b(repo_id, night)"
    " WHERE b.repo_id = n.repo_id AND b.night = n.night)"
)
"""A repository that is not measured any more has no night, unless a pass within the window found why no run began. The
night a gap is filled up to (`behind`, `reached`) stays open for the next pass."""


def keep(connection: store.Connection, measured: Sequence[tuple[UUID, UUID]], over: date, now: datetime) -> None:
    """Close the nights up to `over`, the last one whose window has passed, and open the coming one of every measured
    repository `(organization, repository)`; one read and nothing else while each has that night open and no other."""
    rows = connection.execute("SELECT repo_id, night FROM hub.measuring_night WHERE closed_at IS NULL").fetchall()
    known: dict[UUID, list[date]] = {}
    for repo_id, night in rows:
        known.setdefault(repo_id, []).append(night)
    coming = over + _DAY
    if known == {repo_id: [coming] for _org, repo_id in measured}:
        return
    opened: list[tuple[UUID, UUID, date]] = []
    behind: list[tuple[UUID, date]] = []
    for org_id, repo_id in measured:
        held = known.get(repo_id, [])
        oldest = min(held, default=over)  # the nights of a repository without an open row begin with the coming one
        reached = min(oldest + PER_PASS * _DAY, over)
        missed = _from(oldest + _DAY, reached)
        opened += [(org_id, repo_id, night) for night in (*missed, coming) if night not in held]
        if reached < over:
            behind.append((repo_id, reached))
    connection.execute(
        _OPEN,
        (
            [uuid7() for _row in opened],
            [org_id for org_id, _repo, _night in opened],
            [repo_id for _org, repo_id, _night in opened],
            [night for _org, _repo, night in opened],
        ),
    )
    connection.execute(
        _CLOSE,
        {
            "now": now,
            "over": over,
            "measured": [repo_id for _org, repo_id in measured],
            "no_pass": NO_PASS,
            "behind": [repo_id for repo_id, _night in behind],
            "reached": [night for _repo, night in behind],
        },
    )


def _from(first: date, last: date) -> list[date]:
    """The nights from `first` to `last`, none when `last` is before it."""
    return [first + n * _DAY for n in range((last - first).days + 1)]


def note(connection: store.Connection, repo_id: UUID, night: date, reason: str) -> None:
    """Keep why no run of the night could start at this pass."""
    connection.execute(
        "UPDATE hub.measuring_night SET waits = %s WHERE repo_id = %s AND night = %s AND closed_at IS NULL"
        " AND waits IS DISTINCT FROM %s",
        (reason, repo_id, night, reason),
    )
