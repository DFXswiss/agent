"""The ordered merges a publication takes up again (ADR-1316 D-7, ADR-1660 section 4).

A merge a person ordered through the Agent API (origin `api`) is refused `assessment_failed` while the hub keeps no
current merge constraints of its workgroup, and names it in its `blockers`: `merge_criteria` with the cause behind it
(`agent_hub.mergepolicy.kept.BLOCKERS`). Nothing of the pull request failed, so once a publication makes the constraints
current the hub takes the order up again instead of asking the person to repeat it.

The same request goes back from `refused` to `queued`, audited `requeued` like every other return to the queue: its
person, its pinned base and head, its grant and its policy version stay, and so does its key, so the client that ordered
it with that key still finds its one request. The executor then claims it like any queued request and decides everything
again - the person's rights and grant, the head, the base, the freeze, the policy version and the whole assessment. No
second path merges.

Taken up again is a request (`_CANDIDATE`, `_resume`)

- whose blockers are exactly those two (`HELD`): another blocker would refuse it again;
- refused since the constraints stopped being current (`held_since` of `hub.wg_merge_constraints_state`), never one
  refused before;
- that no person cancelled, and after which nobody ordered another merge of the pull request: the newer request stands
  for it;
- whose pull request is open at exactly the pinned base and head.

A pass (`take_up`, called by `automerge.hubdecide.sweep`, which a publication wakes) reads the workgroups with such a
rest by the partial index `wg_merge_constraints_state_held` and one page of `PER_PASS` refusals per workgroup by
`merge_request_held`, in the order of their end and ID. The place is the pair `held_since` and `held_id`: it moves to
the last request of a full page, the next pass reads strictly behind it, and both are NULL once none is left. So every
request is looked at once, also of more than a page that ended at the same instant. Without an ID the page starts at
the time itself. The place lies in the database, so a restart loses nothing. When the constraints stop being current in
between, the workgroup is left alone and its place stays where it is.

The requests of the hub's own paths are not taken up here: auto-merge and the others decide their pull requests again
after a publication (`automerge.hubdecide.again`) and order anew. A release has its own way as well: its approval is
renewed (ADR-1821), never its request.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.jobs import wake
from agent_hub.mergepolicy import constraints, kept
from agent_hub.merging import requests

LOG = logging.getLogger("agent_hub.merging")
Connection = psycopg.Connection[Any]
PER_PASS = 50
"""The most refused requests of one workgroup one pass looks at."""
WORKGROUPS = 20
"""The most workgroups one pass takes, the longest current first."""
HELD = (
    "m.state = 'refused' AND m.origin = 'api' AND m.reason = 'assessment_failed' AND cardinality(m.blockers) = 2"
    " AND m.blockers[1] = 'merge_criteria'"
    " AND m.blockers[2] IN ('merge_criteria_stale', 'merge_criteria_disputed', 'merge_criteria_unpublished')"
)
"""A person's request refused only because the constraints were not current: word for word the predicate of the partial
index `merge_request_held` (migration `20261231214900_merge_request_held`), with every code of `kept.BLOCKERS` (a test
keeps them equal)."""
_RESTS = (
    "SELECT wg_id, held_since, held_id, newest_seq FROM hub.wg_merge_constraints_state"
    " WHERE state = 'current' AND held_since IS NOT NULL ORDER BY since LIMIT %s"
)
"""The workgroups whose constraints are current and whose refused requests were not all looked at: the partial index
`wg_merge_constraints_state_held`."""
_PAGE = (
    f"SELECT m.id, m.org_id, m.repo, m.number, m.ended_at FROM hub.merge_request m WHERE m.wg_id = %s AND {HELD}"
    " AND (m.ended_at, m.id) > (%s, %s) ORDER BY m.ended_at, m.id LIMIT %s"
)
"""One page of a workgroup's refused requests strictly behind a place (`merge_request_held`)."""
FIRST = UUID(int=0)
"""The ID of a place that names none: every request of its time lies behind it."""
_MOVED = (
    "UPDATE hub.wg_merge_constraints_state SET held_since = %s, held_id = %s"
    " WHERE wg_id = %s AND state = 'current' AND held_since = %s AND held_id IS NOT DISTINCT FROM %s"
    " AND newest_seq = %s"
)
"""Move the place on, only for the settings event the page was read for: what was refused after a newer one keeps its
turn."""
_CANDIDATE = (
    f"SELECT {requests.COLUMNS} FROM hub.merge_request m WHERE m.id = %(id)s AND {HELD}"
    " AND NOT m.cancel_requested AND m.person_act IS NULL AND NOT EXISTS (SELECT 1 FROM hub.merge_request n"
    " WHERE n.org_id = m.org_id AND n.repo = m.repo AND n.number = m.number"
    " AND (n.created_at, n.id) > (m.created_at, m.id)) FOR UPDATE"
)
"""One of them, locked, when it is still the newest request of its pull request (`merge_request_newest`)."""
_RESUMED = (
    "UPDATE hub.merge_request SET state = 'queued', reason = NULL, blockers = NULL, ended_at = NULL, looked_at = NULL,"
    " updated_at = %(now)s, facts_since = %(now)s, waits_for = NULL, base_since = NULL"
    f" WHERE id = %(id)s RETURNING {requests.COLUMNS}"
)
"""Every wait of the request begins anew: the one for the hub's facts of its head counts from now on
(`executor._within`), and one for a merge of its base that ran before the refusal is over (`basetake`)."""


def _resume(connection: Connection, ident: UUID, wg: UUID, pull: tuple[UUID, str, int], now: datetime) -> bool:
    """Put one refused request back into the queue when it may be (module docstring), under the lock of its pull
    request, so no order of the same moment is overlooked; whether it was."""
    org, repo, number = pull
    requests.lock_pull(connection, org, repo, number)
    row = connection.execute(_CANDIDATE, {"id": ident}).fetchone()
    if row is None:
        return False
    if constraints.causes(connection, [wg])[wg].state != kept.CURRENT:
        return False  # not current any more: it would only be refused again
    shown = requests.view(row)
    found = requests.pull(connection, org=org, wg=wg, repo=repo, number=number)
    pinned = ("open", shown["base"], shown["head_sha"])
    if found is None or not found.linked or (found.state, found.base, found.head_sha) != pinned:
        return False
    done = cast(tuple[Any, ...], connection.execute(_RESUMED, {"id": ident, "now": now}).fetchone())
    requests.audit(connection, done, "requeued", now=now, actor=None)
    return True


def _page(pool: Any, clock: Callable[[], datetime], wg: UUID, place: tuple[datetime, UUID | None], seq: int) -> int:
    """One page of a workgroup's refused requests behind `place` (module docstring), whose constraints of the settings
    event `seq` are current; how many went back into the queue."""
    since, behind = place
    with transaction(pool) as connection:
        page = connection.execute(_PAGE, (wg, since, behind or FIRST, PER_PASS)).fetchall()
    taken = 0
    for ident, org, repo, number, _ended in page:
        with transaction(pool) as connection:
            taken += _resume(connection, ident, wg, (org, str(repo), int(number)), clock())
    # a request refused again meanwhile has a later end and lies behind the place again
    rest = (page[-1][4], page[-1][0]) if len(page) == PER_PASS else (None, None)
    with transaction(pool) as connection:
        connection.execute(_MOVED, (*rest, wg, since, behind, seq))
    return taken


def take_up(pool: Any, clock: Callable[[], datetime]) -> int:
    """Take up again the ordered merges of the workgroups whose constraints are current again (module docstring); how
    many. The executor is woken for them."""
    with transaction(pool) as connection:
        rests = connection.execute(_RESTS, (WORKGROUPS,)).fetchall()
    taken = sum(_page(pool, clock, cast(UUID, wg), (since, ident), int(seq)) for wg, since, ident, seq in rests)
    if taken:
        wake(requests.EXECUTE_JOB)
        LOG.info("merging.resume taken=%d", taken)
    return taken
