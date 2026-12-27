"""The attention records of open deploy requests and their notification (ADR-849 section 7, an amendment of ADR-076).

**Open request** (`open_request`): the newest `proposal` of a target that is not retired, whose `not_after` has not
passed and whose request ID no newer `status` names in `meta.deployed`. A target has at most one.

**Records** (`hub.deploy_attention`, a projection like `hub.task_attention`): for the open request of a target one
record per person to ask (`ask`) who reads the target's workgroup (an active member with an unrevoked access), shown
as `needs_decision/approval` with the reference `deploy:<target>:<request ID>` and the link to the approval page
`/deploy/<target>/<request ID>`. `refresh(connection, target_id, now)` derives them under the target's row lock: it
deletes every record of the target that no longer holds - a newer proposal superseded its request, the request expired
or was deployed, the target was retired, the person is no longer asked or no longer reads the workgroup - and inserts
the missing ones (`since` the time it was inserted). Its writers: the appends of a proposal or a status
(`agent_hub.deploy.entries.append`), a change of the people to ask and a retirement (`agent_hub.deploy.targets`), and
the job `deploy.attention` every minute (`sweep`), which also ends a record whose request expired or whose person lost
the workgroup, and rebuilds a lost one.

**Notification** (`deploy.attention`, the channels of `task.attention`: the row and its stream frame in the web client,
the push to the installed apps, and every channel that relays those rows): once per request and person - written when
the person's record of the request is inserted and no row of that person with the same reference exists, so a record
that ends and comes back (the person lost and regained the workgroup) tells nobody twice. The row names the target's
organization and workgroup, no task; its `ref` is the record's reference. `refresh` returns the rows it wrote; the
caller publishes them after its commit (`agent_hub.notifications.rules.publish_rows`).

**Reading** (`list_mine`, `agent_hub.attention.read.deploy_approvals`): a person sees only their own records, and
only of the workgroups they read now (the rule of `agent_hub.attention.read.readable_workgroups`), so a person who
lost the workgroup sees nothing before the job ends the record. `GET /v1/orgs/{org}/deploy-attention` lists them
like a task's record of `needs_decision` (longest waiting first, a cursor of the form of the task lists), each with
its link, and names their total; the counters `needs_decision` and `needs_decision_mine` of the org's summary count
them like a task's record that waits for the caller ("Waiting for me").

Nothing here reads a sealed box, a text, a label or a repository.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.read import DEPLOY_MINE
from agent_hub.crypto.encoding import format_time
from agent_hub.deploy import targets
from agent_hub.deploy.targets import Target
from agent_hub.notifications import rules

Connection = psycopg.Connection[Any]
KIND = "deploy.attention"
CATEGORY, REASON = "needs_decision", "approval"
REF_PREFIX = "deploy"
MINE_TOTAL_MAX = 10_000
"""The most records the total of `list_mine` counts exactly: the count reads at most one more, so a total of
`MINE_TOTAL_MAX` + 1 says "more than `MINE_TOTAL_MAX`" (the contract's `maximum`, as the total of a rule's runs)."""


def reference(target: UUID | str, request: str) -> str:
    """The reference of a record and of its notification: `deploy:<target>:<request ID>`."""
    return f"{REF_PREFIX}:{target}:{request}"


def link(target: UUID | str, request: str) -> str:
    """The path of the approval page of a request (ADR-849 section 7)."""
    return f"/deploy/{target}/{request}"


@dataclass(frozen=True)
class OpenRequest:
    """The open request of a target."""

    request: str
    not_after: datetime


_NEWEST_PROPOSAL = (
    "SELECT seq, request, not_after FROM hub.deploy_entry WHERE target_id = %s AND kind = 'proposal'"
    " ORDER BY seq DESC LIMIT 1"
)
"""The newest proposal of a target by the mailbox's order `seq` (ADR-849 section 3.4), not by `received_at`: an append
reads the hub's time before it takes the target's row lock, so a higher `seq` may carry an earlier time."""
_DEPLOYED = (
    "SELECT 1 FROM hub.deploy_entry WHERE target_id = %s AND kind = 'status' AND seq > %s AND deployed = %s LIMIT 1"
)
"""A status after the proposal in the mailbox's order (`seq`) that names its request."""


def open_request(connection: Connection, target: Target, now: datetime) -> OpenRequest | None:
    """The open request of the target (module docstring), None when it has none."""
    if target.retired:
        return None
    newest = connection.execute(_NEWEST_PROPOSAL, (target.id,)).fetchone()
    if newest is None:
        return None
    seq, request, not_after = newest
    if not_after <= now:
        return None
    if connection.execute(_DEPLOYED, (target.id, seq, request)).fetchone() is not None:
        return None
    return OpenRequest(str(request), not_after)


def readers(connection: Connection, wg: UUID, people: Sequence[UUID]) -> list[UUID]:
    """The people of `people` who read the workgroup (an active member with an unrevoked access), in their order."""
    if not people:
        return []
    rows = connection.execute(
        "SELECT a.user_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
        " WHERE a.wg_id = %s AND a.user_id = ANY(%s::uuid[]) AND a.revoked_seq IS NULL",
        (wg, list(people)),
    ).fetchall()
    reading = {row[0] for row in rows}
    return [person for person in people if person in reading]


def _notify(connection: Connection, target: Target, person: UUID, request: str, now: datetime) -> list[Any]:
    """`deploy.attention` to the person, once per request and person (module docstring)."""
    ref = reference(target.id, request)
    told = connection.execute(
        "SELECT 1 FROM hub.notification WHERE kind = %s AND recipient_id = %s AND ref = %s LIMIT 1",
        (KIND, person, ref),
    ).fetchone()
    if told is not None:
        return []
    return rules.write_deploy(connection, person, now, org_id=target.org_id, wg_id=target.wg_id, ref=ref)


def derive(connection: Connection, target: Target, now: datetime) -> list[Any]:
    """Bring the records of the target (its row locked by the caller) to the state of `now`; the notification rows
    written (module docstring)."""
    found = open_request(connection, target, now)
    asked = [] if found is None else readers(connection, target.wg_id, target.ask)
    connection.execute(
        "DELETE FROM hub.deploy_attention WHERE target_id = %s AND (request <> %s OR NOT user_id = ANY(%s::uuid[]))",
        (target.id, "" if found is None else found.request, asked),
    )
    if found is None or not asked:
        return []
    inserted = connection.execute(
        "INSERT INTO hub.deploy_attention (target_id, user_id, org_id, wg_id, request, not_after, since)"
        " SELECT %s, person, %s, %s, %s, %s, %s FROM unnest(%s::uuid[]) AS person"
        " ON CONFLICT (target_id, user_id) DO NOTHING RETURNING user_id",
        (target.id, target.org_id, target.wg_id, found.request, found.not_after, now, asked),
    ).fetchall()
    new = {row[0] for row in inserted}
    written: list[Any] = []
    for person in asked:  # in the order of `ask`, so the rows come in a stable order
        if person in new:
            written += _notify(connection, target, person, found.request, now)
    return written


def refresh(connection: Connection, target_id: UUID, now: datetime) -> list[Any]:
    """Lock the target's row and derive its records (`derive`); nothing for an unknown target."""
    target = targets.load(connection, target_id, lock=True)
    return [] if target is None else derive(connection, target, now)


def row_json(row: Sequence[Any]) -> dict[str, Any]:
    """One record in the answer form of `GET /v1/orgs/{org}/deploy-attention` (a row of `_MINE`)."""
    target, request, wg, since, not_after = row
    return {
        "target": str(target),
        "request": str(request),
        "wg": str(wg),
        "category": CATEGORY,
        "reason": REASON,
        "ref": reference(target, request),
        "link": link(target, request),
        "since": format_time(since),
        "not_after": format_time(not_after),
    }


def list_mine(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    wgs: Sequence[UUID],
    now: datetime,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> tuple[list[dict[str, Any]], tuple[datetime, UUID] | None, int]:
    """The caller's records in the workgroups `wgs` of the org (those the caller reads), longest waiting first
    (`since ASC, target_id ASC`, the order of `needs_decision`), at most `limit`, the cursor of the next page and the
    total of the list. A record whose request expired before the job ended it is left out.

    The total counts the whole list, not only what follows the cursor: it is counted in the statement of the page, under
    the same conditions without the cursor, and bounded (`MINE_TOTAL_MAX`). Each page is a read of its own: between two
    of them the total may change, and a target with a newer request stands at the end of the list, so a later page may
    name a target again that an earlier one named with the request before."""
    params: list[Any] = [user, org, list(wgs), now]
    after = "" if before is None else " AND (since, target_id) > (%s, %s)"
    rows = connection.execute(
        "SELECT counted.total, page.target_id, page.request, page.wg_id, page.since, page.not_after FROM"
        f" (SELECT count(*) AS total FROM ({DEPLOY_MINE} LIMIT %s) mine) counted"
        f" LEFT JOIN LATERAL ({DEPLOY_MINE}{after} ORDER BY since, target_id LIMIT %s) page ON true"
        " ORDER BY page.since, page.target_id",
        (*params, MINE_TOTAL_MAX + 1, *params, *(before or ()), limit + 1),
    ).fetchall()
    found = [row[1:] for row in rows if row[1] is not None]  # an empty page still answers its total, in a row of nulls
    page = found[:limit]
    following = (page[-1][3], page[-1][0]) if len(found) > limit else None
    return [row_json(row) for row in page], following, int(rows[0][0])


_EXPIRED = "SELECT DISTINCT target_id FROM hub.deploy_attention WHERE not_after <= %(now)s"
"""The targets with a record whose request expired: one range of `deploy_attention_expiry`."""
_OPEN_PAGE = (
    "SELECT not_after, target_id FROM hub.deploy_entry WHERE kind = 'proposal' AND (not_after, target_id) > (%s, %s)"
    " ORDER BY not_after, target_id LIMIT %s"
)
"""One page of the proposals that have not expired, whose target's record may be missing (a person who reads the
workgroup again, a lost row): at most `OPEN_PAGE` entries of `deploy_entry_open_target` after the cursor, so the look
stays within the hub's bound at any number of open requests. Two proposals of one target with the same expiry are one
place of the cursor; the look needs the target only once."""
OPEN_PAGE = 200
_LAST = UUID(int=2**128 - 1)
"""Behind every target: with the hub's time the cursor before the first proposal that expires later."""
_LOST_PAGE = (
    "SELECT a.target_id, a.user_id, (SELECT 1 FROM hub.wg_access w JOIN hub.wg g ON g.id = w.wg_id"
    " JOIN hub.org_member m ON m.org_id = g.org_id AND m.principal_id = w.user_id AND m.removed_seq IS NULL"
    " WHERE w.wg_id = a.wg_id AND w.user_id = a.user_id AND w.revoked_seq IS NULL LIMIT 1) IS NULL AS lost"
    " FROM hub.deploy_attention a WHERE (a.target_id, a.user_id) > (%s, %s) ORDER BY a.target_id, a.user_id LIMIT %s"
)
"""One page of the records in the order of their primary key, each with whether its person no longer reads the
workgroup: `LOST_PAGE` probes of the access by its keys per statement (a scalar subquery with `LIMIT 1`, which the
planner probes per row instead of hashing the whole access), so the look stays within the hub's bound at any size."""
LOST_PAGE = 200
_FIRST = (UUID(int=0), UUID(int=0))


def _open(connection: Connection, now: datetime) -> set[UUID]:
    """The targets with a proposal that has not expired: the pages of `_OPEN_PAGE`, each in its own transaction."""
    found: set[UUID] = set()
    after = (now, _LAST)
    while True:
        with connection.transaction():
            rows = connection.execute(_OPEN_PAGE, (*after, OPEN_PAGE)).fetchall()
        found.update(row[1] for row in rows)
        if len(rows) < OPEN_PAGE:
            return found
        after = (rows[-1][0], rows[-1][1])


def due(connection: Connection, now: datetime) -> list[UUID]:
    """The targets the job derives again (`_EXPIRED`, the pages of `_OPEN_PAGE` and those of `_LOST_PAGE`), sorted; each
    statement in its own transaction."""
    with connection.transaction():
        found = {row[0] for row in connection.execute(_EXPIRED, {"now": now}).fetchall()}
    found |= _open(connection, now)
    after = _FIRST
    while True:
        with connection.transaction():
            rows = connection.execute(_LOST_PAGE, (*after, LOST_PAGE)).fetchall()
        found.update(row[0] for row in rows if row[2])
        if len(rows) < LOST_PAGE:
            return sorted(found)
        after = (rows[-1][0], rows[-1][1])


def sweep(connection: Connection, clock: Any) -> list[Any]:
    """The job `deploy.attention`: derive the records of every target `due` names, each in its own transaction; the
    notification rows written (published by the caller)."""
    written: list[Any] = []
    for target_id in due(connection, clock()):
        with connection.transaction():
            written += refresh(connection, target_id, clock())
    return written
