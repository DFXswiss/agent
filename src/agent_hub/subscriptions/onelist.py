"""One list and one shape for the subscriptions of both providers (PR-3381): `GET /v1/me/subscriptions?list=one`, `GET
/v1/orgs/{org}/subscriptions?list=one` and `GET /v1/me/subscriptions/summary?list=one`.

`subscriptions` holds every subscription record of the owner, a person or an organization, newest change first (then ID
descending), whose first measurement has an outcome and whose address is stored (ADR-1892 sections 6d and 6e), and every
row has the same fields (`row_of`): what `store.rows_for` names - ID, provider, owner, version, epoch, times, `primary`,
`own_use`, reading, `failure`, state, `fable_state`, `duplicate`, need - and `kind`, `use` and `limits`. A value the
provider cannot have, or the hub cannot judge for it, is null in the same field, never a missing field: `fable_state`
(only the first provider has a week of its own per model) and `duplicate` (the hub keeps the account of the first
provider's logins alone, `agent_hub.subscriptions.accounts`).

The form is asked for with `list=one`; without it both routes answer as before, field by field, so an older client reads
what it knows. Both forms are built from the same reads (`read`): the records, the limits that hold for their keys and
the rows are read once; the one list adds the mirror of the uses (`_USES`), one statement by the owner.

An organization's sealed records come in one array for both kinds (`sealed`), made of the records read already,
also of those that have no row yet: a rotation seals every record again.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import (
    SUBSCRIPTION,
    SUBSCRIPTION_COLUMNS,
    SUBSCRIPTION_KINDS,
    Identity,
    identity_of,
    record_json,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.models import limits
from agent_hub.subscriptions.store import access_keys, rows_for

Connection = psycopg.Connection[Any]
ONE = "one"
"""The value of the query parameter `list` that asks for this form."""
MAX_LIMITS = 20
"""The most limits a row names, the newest of them (`_limits`); `GET /v1/subscriptions/{id}/limits` has the history."""
_RECORDS = (
    f"SELECT {SUBSCRIPTION_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s::text[])"
    " ORDER BY updated_at DESC, id DESC"
)
"""Every subscription record of an owner, by the index of the owner's records (`owner_id`, `kind`)."""
_USES = "SELECT credential_id, pool, orgs FROM hub.subscription_use WHERE owner_id = %s"
"""The mirror of the sealed uses of an owner's subscriptions (ADR-090 section 3)."""


def asked(value: str | None) -> bool:
    """Whether the query parameter `list` asks for the one list; any other value than `one` is `request_invalid`."""
    if value not in (None, ONE):
        raise HubError("request_invalid", detail={"pointers": ["/list"]})
    return value == ONE


def records_of(connection: Connection, owner: UUID, *, programs: bool) -> list[Identity]:
    """Every subscription record of the owner, newest change first; without `programs` (the switch `multi_agent` off)
    those of the first provider alone, as the summary reads them."""
    kinds = sorted(SUBSCRIPTION_KINDS) if programs else [SUBSCRIPTION]
    return [identity_of(row) for row in connection.execute(_RECORDS, (owner, kinds)).fetchall()]


@dataclass(frozen=True)
class Read:
    """What one transaction read of an owner's subscriptions: the records, the limits that hold for their keys
    (`limits.active` of `store.access_keys`) and the rows of `store.rows_for`."""

    identities: list[Identity]
    active: dict[str, list[limits.Limit]]
    rows: list[dict[str, Any]]


def read(connection: Connection, owner: UUID, now: datetime, identities: list[Identity]) -> Read:
    """The rows of `identities`, all of them records of `owner`, with the limits they were made from."""
    active = limits.active(connection, (key for identity in identities for key in access_keys(identity)), now)
    return Read(identities, active, rows_for(connection, owner, now, identities, held=active))


def _limits(found: Sequence[limits.Limit]) -> list[dict[str, Any]]:
    """The limits that hold for a subscription, newest first, at most `MAX_LIMITS`: of several of one kind and model the
    one that ends last. A refusal that holds for one session alone is no limit of the subscription (`Limit.session`)."""
    last: dict[tuple[str, str | None], limits.Limit] = {}
    for limit in found:
        if limit.session is not None:
            continue
        known = last.get((limit.kind, limit.model))
        if known is None or _ends(limit) >= _ends(known):
            last[limit.kind, limit.model] = limit
    newest = sorted(last.values(), key=lambda limit: (limit.at, limit.kind, limit.model or ""), reverse=True)
    return [
        {
            "kind": limit.kind,
            "at": format_time(limit.at),
            "until": None if limit.until is None else format_time(limit.until),
            "model": limit.model,
        }
        for limit in newest[:MAX_LIMITS]
    ]


def _ends(limit: limits.Limit) -> tuple[bool, datetime]:
    return limit.until is None, limit.until or limit.at


def row_of(
    identity: Identity, row: dict[str, Any], held: Sequence[limits.Limit], use: dict[str, Any] | None
) -> dict[str, Any]:
    """One subscription in the one shape (module docstring): `row` as `store.rows_for` names it, `held` the limits that
    hold for its keys, `use` its mirrored use; one without a mirror serves nobody beside its owner."""
    first = identity.kind == SUBSCRIPTION
    return {
        **row,
        "kind": identity.kind,
        "fable_state": row["fable_state"] if first else None,
        "duplicate": row["duplicate"] if first else None,
        "use": use or {"pool": False, "orgs": []},
        "limits": _limits(held),
    }


def rows(connection: Connection, owner: UUID, found: Read) -> list[dict[str, Any]]:
    """The one list of the owner's subscriptions, newest change first (then ID descending)."""
    if not found.identities:
        return []
    uses = {
        row[0]: {"pool": bool(row[1]), "orgs": [str(org) for org in row[2]]}
        for row in connection.execute(_USES, (owner,)).fetchall()
    }
    shown = {row["id"]: row for row in found.rows}
    listed = []
    for identity in sorted(found.identities, key=lambda item: (item.updated_at, item.id), reverse=True):
        row = shown.get(str(identity.id))
        if row is not None:
            held = [limit for key in access_keys(identity) for limit in found.active.get(key, [])]
            listed.append(row_of(identity, row, held, uses.get(identity.id)))
    return listed


def sealed(identities: Sequence[Identity]) -> list[dict[str, Any]]:
    """Every record as `{id, record}`, sealed as stored, by ID: both kinds in one array (`records=sealed`)."""
    return [
        {"id": str(item.id), "record": record_json(item.header_text, item.ct, item.sig)}
        for item in sorted(identities, key=lambda item: item.id)
    ]
