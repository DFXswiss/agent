"""The merge orders of a person, set centrally on the hub and carried out by the hub's auto-merge (ADR-1433).

The owner's words of 2026-12-16: "das ist eigentlich etwas das zentral auf dem agent hub gesetzt und vom agent hub
durchgeführt werden sollte, der claude session selbst sollte es nicht zustehen zu mergen, eigentlich ist das agent hub
arbeit" - and, the same evening, "der hub hat keine inteligenz, der kann nicht die art von einem pr erkennen".

- **Record** (`hub.auto_merge_order`): one order of a workgroup - merge every pull request of the tasks of `person_id`
  in the repository `repo` (`owner/name`, lower case) into `base`, opened before `until` (null: no end). Set (`create`)
  and ended (`end`) only by an admin of the organization, never by a session (`session`: an agent whose pairing belongs
  to a session is refused `403 mode_needs_instruction`, as for a link's setting other than `off`). A release branch is
  never a base (`RELEASE_BASES`, `request_invalid` `/base`). An order is ended, never deleted (rule E-66), and both
  steps are audited (`AUDIT_SET`, `AUDIT_END`).
- **Covered** (`COVERING`): a link is covered by the oldest open order of its workgroup whose person owns the link's
  task, whose repository and base are those of the link's pull request as the hub's reader keeps it (ADR-1137,
  `hub.core_pull`), and whose `until` is after the pull request's creation. The hub reads nothing at GitHub for it and
  judges no kind of change: the order alone lifts `not_eligible` (`conditions.Conditions.merge_order`); every other
  condition of auto-merge holds as for every link, `off` on the link still wins, and the hub merges as it merges every
  candidate (`agent_hub.automerge.store`).
- **Shown**: `list_orders` answers every open order of the workgroup and its newest ended ones (`ENDED_SHOWN`),
  newest first, with `cut` when older ended orders were left out - a bounded answer; the link's `auto_merge`
  names the order that covers it (`store.view`, `merge_order`), and every `pr.auto_merge` row of a covered link names it
  in place of the class (`store._audit`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import repo_names
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.operations.releases import RELEASE_BASES
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
AUDIT_SET, AUDIT_END = "workgroup.merge_order", "workgroup.merge_order_end"
MAX_OPEN = 50
"""At most this many open orders per workgroup (`request_invalid` beyond): the decision reads them per link."""
COVERING = (
    "(SELECT o.id FROM hub.auto_merge_order o"
    " WHERE o.wg_id = {link}.wg_id AND o.ended_at IS NULL AND o.person_id = {task}.owner_id"
    " AND EXISTS (SELECT 1 FROM hub.pr_involvement oi JOIN hub.core_pull_task oct ON oct.id = oi.id"
    " JOIN hub.core_pull op ON op.repo_id = oct.repo_id AND op.number = oct.number"
    " JOIN hub.core_repo orp ON orp.id = oct.repo_id"
    " WHERE oi.wg_id = {link}.wg_id AND oi.epoch = {link}.epoch AND oi.tag = {link}.tag"
    " AND orp.full_name = o.repo AND op.base = o.base AND (o.until IS NULL OR op.created_at < o.until))"
    " ORDER BY o.set_at, o.id LIMIT 1)"
)
"""The ID of the order that covers the link `hub.pr_link {link}` of the task `hub.task {task}` (module docstring,
"Covered"), null when none does."""
COVERS_PULL = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.pr_involvement i ON i.id = ct.id"
    " JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " JOIN hub.task t ON t.id = l.task_id"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND "
    + COVERING.format(link="l", task="t")
    + " IS NOT NULL)"
)
"""Whether an open order covers a link of a core pull request (`p` its row of `hub.core_pull`)."""
_COLUMNS = "id, person_id, repo, base, until, set_by, set_at, ended_by, ended_at"


def _view(row: tuple[Any, ...]) -> dict[str, Any]:
    ident, person, repo, base, until, set_by, set_at, ended_by, ended_at = row
    return {
        "id": str(ident),
        "person_id": str(person),
        "repo": repo,
        "base": base,
        "until": None if until is None else format_time(until),
        "set_by": str(set_by),
        "set_at": format_time(set_at),
        "ended_by": None if ended_by is None else str(ended_by),
        "ended_at": None if ended_at is None else format_time(ended_at),
    }


ENDED_SHOWN = 100
"""The newest ended orders `list_orders` answers beside every open one (at most `MAX_OPEN`): the answer is bounded,
and `cut` says when older ended orders were left out (they stay, E-66)."""
_LIST = (
    f"(SELECT {_COLUMNS} FROM hub.auto_merge_order WHERE wg_id = %(wg)s AND ended_at IS NULL)"
    f" UNION ALL (SELECT {_COLUMNS} FROM hub.auto_merge_order WHERE wg_id = %(wg)s AND ended_at IS NOT NULL"
    " ORDER BY set_at DESC, id DESC LIMIT %(ended)s) ORDER BY set_at DESC, id DESC"
)


def list_orders(connection: Connection, user: UUID, wg: UUID) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/merge-orders` (`wg:read`): every open order of the workgroup and its newest ended ones
    (`ENDED_SHOWN`), newest first; `cut` when older ended orders exist."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    rows = connection.execute(_LIST, {"wg": wg, "ended": ENDED_SHOWN + 1}).fetchall()
    ended = [row for row in rows if row[-1] is not None]
    cut = len(ended) > ENDED_SHOWN
    dropped = ended[-1] if cut else None
    return {"orders": [_view(row) for row in rows if row is not dropped], "cut": cut}


def admin_of(connection: Connection, user: UUID, wg: UUID, *, session: bool) -> UUID:
    """The organization of the workgroup after the checks every change of a merge order passes: an admin of it, a
    person and no session, a workgroup that is not archived. A merge grant takes an admin or a live merge manager since
    the owner decisions of 2026-12-18 and 2026-12-29 (`agent_hub.merging.grants.manager_of`, ADR-1660)."""
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if session:
        raise HubError("mode_needs_instruction")  # a session never sets or ends a merge order
    if rights.wg_archived(connection, wg):
        raise HubError("forbidden")
    return org


def _member(connection: Connection, org: UUID, person: UUID) -> bool:
    """`person` is an active user member of the organization."""
    row = connection.execute(
        "SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND kind = 'user'"
        " AND removed_seq IS NULL",
        (org, person),
    ).fetchone()
    return row is not None


def _audit(
    connection: Connection, action: str, order: dict[str, Any], *, user: UUID, org: UUID, wg: UUID, now: datetime
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="merge_order",
            target_id=order["id"],
            # no repository or branch name in the audit (02-data-model.md section 2.9): the order's record names them
            detail={"person_id": order["person_id"], "until": order["until"]},
        ),
    )


def create(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    person: UUID,
    repo: str,
    base: str,
    until: datetime | None,
    now: datetime,
    session: bool = False,
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/merge-orders` (module docstring, "Record"); the same open order again changes nothing
    and answers the open one."""
    org = admin_of(connection, user, wg, session=session)
    if base.lower() in RELEASE_BASES:
        raise HubError("request_invalid", detail={"pointers": ["/base"]})
    if not _member(connection, org, person):
        raise HubError("request_invalid", detail={"pointers": ["/person_id"]})
    name = repo_names.present(repo)
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1433))", (str(wg),))
    same = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.auto_merge_order WHERE wg_id = %s AND person_id = %s AND repo = %s AND base = %s"
        " AND until IS NOT DISTINCT FROM %s AND ended_at IS NULL",
        (wg, person, name, base, until),
    ).fetchone()
    if same is not None:
        unchanged()
        return _view(same)
    [count] = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.auto_merge_order WHERE wg_id = %s AND ended_at IS NULL", (wg,)
        ).fetchone(),
    )
    if count >= MAX_OPEN:
        raise HubError("request_invalid", detail={"pointers": [""]})
    row = connection.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, until, set_by, set_at)"
        f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_COLUMNS}",
        (UUID(uuid7(int(now.timestamp() * 1000))), org, wg, person, name, base, until, user, now),
    ).fetchone()
    order = _view(cast(tuple[Any, ...], row))
    _audit(connection, AUDIT_SET, order, user=user, org=org, wg=wg, now=now)
    return order


def end(
    connection: Connection, user: UUID, wg: UUID, order_id: UUID, *, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/merge-orders/{id}/end` (module docstring, "Record"): an ended order stays ended.

    An order the read finds ended is answered from that read without a row lock: the lock made the repetition a write
    transaction with a durable commit of its own that changed nothing (ADR-1191 section 4, violation V22 of
    `docs/platform/hub-call-inventory.md`). Only an order to end is locked and read again, so one ended between the two
    reads stays as it is."""
    org = admin_of(connection, user, wg, session=session)
    read = f"SELECT {_COLUMNS} FROM hub.auto_merge_order WHERE id = %s AND wg_id = %s"
    row = connection.execute(read, (order_id, wg)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[-1] is not None:
        unchanged()
        return _view(row)
    row = cast(tuple[Any, ...], connection.execute(f"{read} FOR UPDATE", (order_id, wg)).fetchone())  # never deleted
    if row[-1] is not None:
        unchanged()  # ended between the read and the lock
        return _view(row)
    ended = connection.execute(
        f"UPDATE hub.auto_merge_order SET ended_by = %s, ended_at = %s WHERE id = %s RETURNING {_COLUMNS}",
        (user, now, order_id),
    ).fetchone()
    order = _view(cast(tuple[Any, ...], ended))
    _audit(connection, AUDIT_END, order, user=user, org=org, wg=wg, now=now)
    return order
