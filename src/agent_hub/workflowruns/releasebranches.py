"""The release branches of an organization (ADR-3800, amendment of 2026-12-29): its setting of the branches whose
workflow runs a session never re-runs outside the pull requests of its own task, never a constant of the code (ADR-1153,
amendment of 2026-12-26).

- `hub.org_release_branches` holds one row per organization: at most `NAMES_MAX` names in lower case. A new organization
  starts with the row of the column's default (`first`), and migration `20261229000500_org_release_branches` wrote the
  same one for every organization of before: `main`, `master` and `staging`. That default is the only place of the
  initial value.
- **Fail closed.** Without a row every branch counts as a release branch (`held`), and a read that fails fails the
  registration. An empty list is an admin's own choice: then only the hard deny holds a branch
  (`agent_hub.workflowruns.catalog.denied`), which this setting never lifts.
- **Read at the decision.** Check H4d (`agent_hub.operations.rerun`) reads the row by its primary key with every
  registration it judges, so a change counts with the next one, without a deploy.
- `answer(connection, org)`: `GET /v1/orgs/{org}/release-branches` (a member of the organization); `branches` null
  without a row.
- `put(connection, org, user, branches, now=...)`: `PUT /v1/orgs/{org}/release-branches` (an admin, never a session):
  the whole list, stored in lower case and by name. An unchanged list writes nothing; a change writes the row (the
  trigger keeps the old one in `hub.row_history`, E-66) and the audit row `org.release_branches` with the names before
  and after, in the chain at once while the global audit lock is free, else committed to wait for its place
  (`agent_hub.audit.readwait.record`).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
AUDIT = "org.release_branches"
NAMES_MAX = 10
"""The most names of a list, as the check of the table holds it."""
JOINED_MAX = 256
"""The most characters of the names joined by commas: one value of an audit detail."""
READ: LiteralString = "SELECT branches FROM hub.org_release_branches WHERE org_id = %(org)s"
_ANSWER: LiteralString = "SELECT branches, set_by, set_at FROM hub.org_release_branches WHERE org_id = %s"
_LOCKED: LiteralString = "SELECT branches FROM hub.org_release_branches WHERE org_id = %s FOR UPDATE"
"""The list, locked for this save: another save of the organization waits for this one's commit."""
_FIRST: LiteralString = "INSERT INTO hub.org_release_branches (org_id, set_at) VALUES (%s, %s)"
"""The row of a new organization, whose list is the default of the column."""
_MISSING: LiteralString = (
    "INSERT INTO hub.org_release_branches (org_id, branches, set_by, set_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (org_id) DO NOTHING RETURNING org_id"
)
_CHANGE: LiteralString = (
    "UPDATE hub.org_release_branches SET branches = %s, set_by = %s, set_at = %s WHERE org_id = %s"
)


def held(connection: Connection, org: object, branch: str) -> bool:
    """Whether `branch`, in any case, is a release branch of the organization; without a row every branch is one."""
    row = connection.execute(READ, {"org": org}).fetchone()
    return row is None or branch.lower() in row[0]


def first(connection: Connection, org: UUID, now: datetime) -> None:
    """The row a new organization starts with, in the transaction that creates it (`agent_hub.orgs.genesis`)."""
    connection.execute(_FIRST, (org, now))


def answer(connection: Connection, org: UUID) -> dict[str, Any]:
    """The answer of `GET` and `PUT /v1/orgs/{org}/release-branches` (module docstring)."""
    row = connection.execute(_ANSWER, (org,)).fetchone()
    if row is None:
        return {"branches": None, "set_by": None, "set_at": None}
    branches, set_by, set_at = row
    return {
        "branches": list(branches),
        "set_by": None if set_by is None else str(set_by),
        "set_at": format_time(set_at),
    }


def _checked(branches: Sequence[str]) -> list[str]:
    """The list as it is stored; `400 params_invalid` at a name that stands there twice in any case, or at the list
    when its names are too long together."""
    names = [branch.lower() for branch in branches]
    for index, name in enumerate(names):
        if name in names[:index]:
            raise HubError("params_invalid", detail={"pointers": [f"/branches/{index}"]})
    if len(",".join(names)) > JOINED_MAX:
        raise HubError("params_invalid", detail={"pointers": ["/branches"]})
    return sorted(names)


def _write(
    connection: Connection, org: UUID, user: UUID, wanted: list[str], now: datetime
) -> tuple[list[str] | None] | None:
    """Write the list; the one before in a tuple (None in it: there was no row), None when they are the same."""
    row = connection.execute(_LOCKED, (org,)).fetchone()
    if row is None:
        if connection.execute(_MISSING, (org, wanted, user, now)).fetchone() is not None:
            return (None,)
        row = connection.execute(_LOCKED, (org,)).fetchone()  # another first save of it committed meanwhile
        assert row is not None  # the hub deletes no row
    before = list(row[0])
    if before == wanted:
        return None
    connection.execute(_CHANGE, (wanted, user, now, org))
    return (before,)


def put(connection: Connection, org: UUID, user: UUID, branches: Sequence[str], *, now: datetime) -> None:
    """`PUT /v1/orgs/{org}/release-branches` in the caller's transaction, after the caller checked the admin right and
    that no session asks (module docstring). It waits only for another save of the same organization, whose transaction
    takes no other lock that waits."""
    wanted = _checked(branches)
    written = _write(connection, org, user, wanted, now)
    if written is None:
        unchanged()
        return
    (before,) = written
    waiting = readwait.record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org,
            target_kind="org",
            target_id=str(org),
            detail={"before": None if before is None else ",".join(before), "after": ",".join(wanted)},
        ),
    )
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`readwait`)
