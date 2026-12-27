"""How many members an organization has (`GET /v1/orgs/{org}/members/count`, 03-api.md section 4.3).

The current user members, disabled accounts included, for every member of the organization: whoever reads the membership
log knows them all, and a page that shows ten of them needs only their number. `total` is counted up to `TOTAL_MAX` + 1,
which says "more than `TOTAL_MAX`"; the number of the admins and of the other members is exact, and beyond that bound,
where it would be neither exact nor bounded, both are null.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]

TOTAL_MAX = 10_000
"""The most members `total` counts exactly; the contract's `maximum` is one more."""

_COUNT = (
    "SELECT count(*), count(*) FILTER (WHERE m.role = 'admin') FROM (SELECT role FROM hub.org_member"
    " WHERE org_id = %s AND kind = 'user' AND removed_seq IS NULL LIMIT %s) AS m"
)


def read(connection: Connection, org: UUID, user: UUID) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/members/count` for a member of the organization; one statement counts all."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    row = connection.execute(_COUNT, (org, TOTAL_MAX + 1)).fetchone()
    assert row is not None  # an aggregate always answers one row
    total, admins = int(row[0]), int(row[1])
    exact = total <= TOTAL_MAX
    return {"total": total, "admins": admins if exact else None, "members": total - admins if exact else None}
