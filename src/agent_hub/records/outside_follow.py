"""The holds of the pull requests outside the core repositories follow the settings of their links and the roles of
their persons (docs/platform/pull-request-records.md, "The hub acts outside the core repositories").

Who can merge has two parts. What the build or the refused write says stays as it was judged (`merge_by`, `refused_by`).
Whether a link is set `off` or the pull request is no admin's changes without either (`by_person`, migration
`20270101014500_pull_record_pull_by_person`): a setting of auto-merge (`agent_hub.automerge.store.set_link`) and another
admin (`agent_hub.orgs.append.append_batch`) write it again in their own transaction with `FOLLOW`, and announce the
changed holds after their commit (`agent_hub.records.outside_hold`). A setting that ends holds leaves `FOLLOW` to
`settle`, so that it stays within its maximum response time.

What else changes it, or ends the hold `held:opt_out` (`agent_hub.merging.requests.RELEASE`) or `held:not_admin`
(`ADMIT`) - a name of a link, a mark, a task that worked on the pull request, a merged or removed link, a watch row or
a title that ties a link to another pull request, a person who became an admin - is written by `settle` right after:
each of these writers wakes the job `outside_hold.FOLLOW_JOB` after its commit (`outside_hold.wake`), and so do every
setting and every change of the admins, whether or not they moved a hold themselves. So the open page shows it within a
second (KONZEPT E-105) and no request waits for it. `settle` goes on until nothing is left, one transaction of at most
`FOLLOW_ROWS` and `requests.RELEASE_ROWS` rows after the other, so what a setting or a role left beyond these follows
at once as well.

No statement here waits for a row another transaction holds (`SKIP LOCKED`). `settle` names such rows (`LEFT`), and the
job looks again until they are free (`agent_hub.records.outside_merge.follow`). Its timed pass is only
the safety net for a wake a stopped hub lost, and what it corrects is logged as a defect of the event path.

The module stands apart from `outside_hold`, which the merging area's own modules import: it takes the `off` of a link
from `agent_hub.merging.requests`, and both writers above load it when they run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

from agent_hub.automerge import admins, owners
from agent_hub.db.pool import transaction
from agent_hub.merging import requests
from agent_hub.records import outside_hold

FOLLOW_ROWS = 50
"""The most rows one `FOLLOW` writes: it runs in a person's request under the global audit lock as well."""
_OURS: LiteralString = f"({admins.OUTSIDE} OR {owners.OUTSIDE})"
_OTHER: LiteralString = (
    "p.org_id = %(org)s AND p.hold IS NOT NULL AND (p.merge_by = 'hub' OR p.refused_by = 'hub')"
    f" AND p.by_person <> ({requests.OFF_AMONG} OR NOT {_OURS})"
)
FOLLOW: LiteralString = (
    requests.OFFS
    + ", other AS MATERIALIZED (SELECT p.id FROM hub.pull_record_pull p WHERE "
    + _OTHER
    + f" ORDER BY p.id LIMIT {FOLLOW_ROWS} FOR NO KEY UPDATE OF p SKIP LOCKED)"
    " UPDATE hub.pull_record_pull u SET by_person = NOT u.by_person FROM other WHERE u.id = other.id RETURNING u.id"
)
"""Write `by_person` of the organization's held rows again where a setting, a name or a role says something else now
(`requests.OUTSIDE_OFF`, `admins.OUTSIDE`, `owners.OUTSIDE`). One range of `pull_record_pull_hub_merges`: a row a person
merges for another reason never changes, so it is not read. A hidden hold follows once a write shows it again, which
wakes the job (`outside_hold.announced`). What is beyond `FOLLOW_ROWS` follows in the next transaction of `settle`."""
_ADMITTED: LiteralString = f"p.org_id = %(org)s AND p.state = 'open' AND p.merge_failure = 'held:not_admin' AND {_OURS}"
ADMIT: LiteralString = (
    "WITH free AS MATERIALIZED (SELECT p.id FROM hub.pull_record_pull p WHERE " + _ADMITTED + requests.ENDS
)
"""End the hold `held:not_admin` of the organization's rows whose person is an admin or a merge owner now, as
`requests.RELEASE` ends `held:opt_out`: the role was the whole reason, and a build that is still fresh is judged by the
next pass of `records.outside_merge`. One range of `pull_record_pull_not_admin`."""
_NAMED: LiteralString = " AND p.id = ANY(%(rows)s)"
FOLLOW_NAMED: LiteralString = (
    requests.OFFS
    + ", other AS MATERIALIZED (SELECT p.id FROM hub.pull_record_pull p WHERE "
    + _OTHER
    + _NAMED
    + " ORDER BY p.id FOR NO KEY UPDATE OF p SKIP LOCKED)"
    " UPDATE hub.pull_record_pull u SET by_person = NOT u.by_person FROM other WHERE u.id = other.id"
)
"""`FOLLOW` of the named rows alone, without its limit: the rows whose hold this transaction has just ended."""
END_NAMED: tuple[LiteralString, ...] = (
    requests.OFFS
    + ", free AS MATERIALIZED (SELECT p.id FROM hub.pull_record_pull p WHERE "
    + requests.RELEASED
    + _NAMED
    + requests.ENDS,
    "WITH free AS MATERIALIZED (SELECT p.id FROM hub.pull_record_pull p WHERE " + _ADMITTED + _NAMED + requests.ENDS,
)
"""`requests.RELEASE` and `ADMIT` of the named rows alone: the at most `FOLLOW_ROWS` rows this transaction's `FOLLOW`
has just written."""
UNJUDGED: LiteralString = (
    "p.org_id = %(org)s AND p.hold IS NOT NULL"
    " AND (CASE WHEN p.hold IN ('held:ready_refused', 'held:light_refused') THEN p.refused_by ELSE p.merge_by END)"
    " IS NULL"
)
"""The held rows `p` without the part of who can merge that only a judgement says, as migration
`20270101062000_pull_record_pull_judged_again` leaves the holds from before `by_person` (one range of
`pull_record_pull_unjudged`); such a hold shows a person until `outside_merge.judge_again` has judged it."""
LEFT: LiteralString = (
    requests.OFFS
    + " SELECT p.id FROM hub.pull_record_pull p WHERE "
    + requests.RELEASED
    + " UNION SELECT p.id FROM hub.pull_record_pull p WHERE "
    + _ADMITTED
    + " UNION SELECT p.id FROM hub.pull_record_pull p WHERE "
    + _OTHER
    + " UNION SELECT p.id FROM hub.pull_record_pull p WHERE "
    + UNJUDGED
)
"""The rows that still have to follow: those another transaction held while the statements above passed over them, and
those changed since. The same conditions in the same ranges, without a lock."""
NO_JIT: LiteralString = "SET LOCAL jit = off"
"""Before `LEFT`, for its transaction alone: a statement that names every row counts as so dear that PostgreSQL compiles
it, which took 255 of 282 ms with one unnamed link `off` for more than 1,000 rows (#5711)."""


class Settled(NamedTuple):
    """What one `settle` did."""

    ended: list[UUID]
    """The rows whose hold it ended."""
    left: frozenset[UUID]
    """The rows that still have to follow (`LEFT`)."""


class Change:
    """One transaction that writes rows; this one is of a caller that does not ask which."""

    done = False
    """Whether it was committed: an error after that, as of its frames, takes nothing back."""

    def written(self, rows: Iterable[UUID]) -> None:
        """The rows the transaction has written, named in it right before its commit."""

    def committed(self) -> None:
        """The transaction was committed (`outside_hold.announced`)."""
        self.done = True


def follow(connection: Any, org: UUID | None) -> list[UUID]:
    """Let who can merge the held pull requests of `org` follow its settings and roles in this transaction (`FOLLOW`);
    the rows changed. The caller announces it after its commit."""
    return [row[0] for row in connection.execute(FOLLOW, {"org": org}).fetchall()]


def still(pool: Any, org: UUID) -> frozenset[UUID]:
    """The rows of `org` that still have to follow (`LEFT`), read in a transaction of its own."""
    with transaction(pool) as connection:
        connection.execute(NO_JIT)
        return frozenset(row[0] for row in connection.execute(LEFT, {"org": org}).fetchall())


def _ended(connection: Any, statements: Sequence[LiteralString], params: dict[str, Any]) -> list[list[UUID]]:
    return [[row[0] for row in connection.execute(each, params).fetchall()] for each in statements]


def settle(pool: Any, org: UUID, change: Callable[[], Change] = Change) -> Settled:
    """End the holds of `org` whose reason is gone and let who can merge the others follow, each transaction announced
    after its commit, until one leaves nothing beyond its limits. Each names its rows to a `change` of its own, a row
    whose hold ended and whose `by_person` was written again once: one event asks for both, so one transaction writes
    both, also where the limit of either leaves the row to the next one (`FOLLOW_NAMED`, `END_NAMED`)."""
    ended: list[UUID] = []
    while True:
        one = change()
        with outside_hold.announced(pool, follow=False, committed=one.committed) as connection:
            released = _ended(connection, (requests.RELEASE, ADMIT), {"org": org})
            over = [row for rows in released for row in rows]
            if over:
                connection.execute(FOLLOW_NAMED, {"org": org, "rows": over})
            other = follow(connection, org)
            if other:
                over += [row for rows in _ended(connection, END_NAMED, {"org": org, "rows": other}) for row in rows]
            one.written(dict.fromkeys([*over, *other]))
        ended += over
        if all(len(rows) < requests.RELEASE_ROWS for rows in released) and len(other) < FOLLOW_ROWS:
            break
    return Settled(ended, still(pool, org))
