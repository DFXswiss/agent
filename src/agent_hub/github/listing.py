"""The paged list of the GitHub accounts a user sees (`GET /v1/me/github-identities` with `owner`, `before` or `limit`;
03-api.md section 4.8, contracts/changes/LISTS-ACCOUNT.md).

One page of the identities of `agent_hub.github.identities.list_for` - the same rows, in an order of their own - with
the total of the list (`agent_hub.events.totals`): the own records and the company records of every organization
the user is an active member of, or with `owner` those of one owner alone (the user, or one of those organizations; any
other owner is `404 not_found`, so its existence does not leak).

The records that act without a choice come first, however old they are: the caller's primary record, then the defaults
of the organizations, then the defaults of the workgroups the caller reads, then every other record; each group newest
change first. So the first page without `owner` always shows the primary record and as many defaults of organizations
as fit behind it; with `owner` it always shows the primary record of the caller or the default of that organization. The
rights are those of `defaults`: a default the caller does not see gives its record no place either.

`defaults` and `enablement` name only the identities of the page: with the rules of `list_for`, the defaults that name
one of them and the workgroups each of them is enabled for. A page ends before the record whose enablement the answer
does not hold any more (`identities.enablement_fit`), and the next page begins with it. `choices` is not answered: what
a task may choose is a figure of every record and workgroup, no part of a page, and stays in the answer without a
parameter.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import IDENTITY_COLUMNS, ORG, identity_of, metas
from agent_hub.errors import HubError
from agent_hub.events import paging, totals
from agent_hub.github import identities

LISTED = totals.Listing(
    table="hub.credential",
    columns=IDENTITY_COLUMNS,
    where=identities.LISTED_WHERE,
    at="updated_at",
    rank=(
        "CASE WHEN is_primary THEN 3 WHEN id = ANY(%(org)s::uuid[]) THEN 2 WHEN id = ANY(%(wg)s::uuid[]) THEN 1"
        " ELSE 0 END"
    ),
)
"""The records `list_for` shows, by the same condition, over an index that leads with the owner, at most 20 of each
(`agent_hub.credentials.records`); several owners have no common order in an index, so their few records are sorted."""


def page_for(
    connection: psycopg.Connection[Any], user: UUID, *, owner: UUID | None, window: paging.Window
) -> dict[str, Any]:
    """The paged answer (module docstring): `{identities, defaults, enablement, next_before, total}`. `owner` narrows
    each half of the condition for itself: an organization's ID never selects a person's records, nor the reverse."""
    orgs = identities.member_orgs(connection, user)
    shown: dict[str, Any] = {"user": user, "orgs": orgs}
    if owner is not None:
        shown = {"user": user if owner == user else None, "orgs": [org for org in orgs if org == owner]}
        if shown["user"] is None and not shown["orgs"]:
            raise HubError("not_found")

    def fit(rows: list[tuple[Any, ...]]) -> int:
        return identities.enablement_fit(connection, user, [identity_of(row) for row in rows])

    values = {**shown, **identities.default_ids(connection, user, orgs)}
    page = totals.read(connection, LISTED, values, window, fit=fit)
    listed = [identity_of(row) for row in page.rows]
    company = [item for item in listed if item.owner.kind == ORG]
    return {
        "identities": metas(connection, listed),
        "defaults": identities.defaults_for(connection, user, orgs, named=[item.id for item in company]),
        "enablement": identities.enablement_for(
            connection, user, sorted({item.owner.id for item in company}), named=[item.id for item in company]
        ),
        **page.extra(),
    }
