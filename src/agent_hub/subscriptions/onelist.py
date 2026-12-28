"""One list and one shape for the subscriptions of both providers (PR-3381): `GET /v1/me/subscriptions?list=one`, `GET
/v1/orgs/{org}/subscriptions?list=one` and `GET /v1/me/subscriptions/summary?list=one`.

`subscriptions` holds every subscription record of the owner, a person or an organization, newest change first (then ID
descending), whose first measurement has an outcome and whose address is stored (ADR-1892 sections 6d and 6e), and every
row has the same fields (`row_of`): what `store.rows_for` names - ID, provider, owner, version, epoch, times, `primary`,
reading, `failure`, state, `fable_state`, `duplicate`, need - and `kind`, `use` and `limits`. A value the
provider cannot have, or the hub cannot judge for it, is null in the same field, never a missing field: `fable_state`
(only the first provider has a week of its own per model). `duplicate` is judged for both (the hub keeps the account of
the logins of either provider, `agent_hub.subscriptions.accounts`).

The form is asked for with `list=one`; without it both routes answer as before, field by field, so an older client reads
what it knows. Both forms are built from the same reads (`read`): the records, the limits that hold for their keys and
the rows are read once; the one list adds the mirror of the uses (`_USES`), one statement by the owner.

A page of it (`paged`, contracts/changes/LISTS-SUBSCRIPTIONS.md) holds at most as many rows as asked for, in the same
order or in one the hub judges (`agent_hub.subscriptions.choice`), with the exact number of all.

An organization's sealed records come in one array for both kinds (`sealed`), made of the records read already,
also of those that have no row yet: a rotation seals every record again.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import (
    IDENTITY_COLUMNS,
    SUBSCRIPTION,
    SUBSCRIPTION_KINDS,
    Identity,
    identity_of,
    record_json,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.models import limits
from agent_hub.subscriptions import choice
from agent_hub.subscriptions.store import access_keys, placed, rows_for

Connection = psycopg.Connection[Any]
ONE = "one"
"""The value of the query parameter `list` that asks for this form."""
MAX_LIMITS = 20
"""The most limits a row names, the newest of them (`_limits`); `GET /v1/subscriptions/{id}/limits` has the history."""
_RECORDS = (
    f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s::text[])"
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


def reader(connection: Connection, owner: UUID, now: datetime) -> Callable[[list[Identity]], list[dict[str, Any]]]:
    """The rows of some records of `owner` in the one shape, in their order; none for a record that stopped being listed
    since the caller chose the records (a new login between two reads without a common snapshot)."""

    def rows_of(records: list[Identity]) -> list[dict[str, Any]]:
        found = {row["id"]: row for row in rows(connection, owner, read(connection, owner, now, records))}
        return [found[str(record.id)] for record in records if str(record.id) in found]

    return rows_of


def paged(
    stored: Sequence[Identity],
    held: Sequence[Identity],
    rows_of: Callable[[list[Identity]], list[dict[str, Any]]],
    wanted: ordered.Wanted,
    asked: choice.Choice,
) -> dict[str, Any]:
    """One page of the one list of `held`, newest change first or as `asked` orders it: with `limit` alone
    `subscriptions_total`, with `part` `next_before` and `total`. Only the rows of the page are read, unless the request
    filters or orders by what the hub judges, which needs every row once; in an order over all of them the answer also
    says how many wait for a person (`waiting_total`: a need with a blocker, the first ones of `sort=attention`) and
    names the records of `stored` no list shows yet (`unlisted`, by ID): a page that waits for a new login cannot tell
    from its first rows whether the list holds it.
    `held` are the listed records among `stored` (`store.listed`): a page is cut from them and counts them alone."""
    waiting: dict[str, Any] = {}
    if asked.judges:
        judged = asked.chosen(held, rows_of)
        found = ordered.page(
            judged,
            lambda item: placed(item[0]) if asked.sort is None else asked.place(*item),
            choice.PLACE,
            before=wanted.before,
            limit=wanted.limit,
        )
        shown, total, extra = [dict(row) for _record, row in found.rows], found.total, found.extra()
        if not asked.filters:
            needs = [row["need"] for _record, row in judged]
            waiting["waiting_total"] = sum(need is not None and need["blocker"] is not None for need in needs)
            shown_ids = {record.id for record, _row in judged}
            waiting["unlisted"] = sorted(str(record.id) for record in stored if record.id not in shown_ids)
    else:
        plain = ordered.page(held, placed, choice.PLACE, before=wanted.before, limit=wanted.limit)
        shown, total, extra = rows_of(plain.rows), plain.total, plain.extra()
    totals = {"subscriptions_total": total} if wanted.part is None else extra
    return {"subscriptions": shown, **totals, **waiting}


def sealed(identities: Sequence[Identity]) -> list[dict[str, Any]]:
    """Every record as `{id, record}`, sealed as stored, by ID: both kinds in one array (`records=sealed`)."""
    return [
        {"id": str(item.id), "record": record_json(item.header_text, item.ct, item.sig)}
        for item in sorted(identities, key=lambda item: item.id)
    ]
