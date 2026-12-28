"""Which subscriptions served a session (ADR-103 section 5; 03-api.md sections 4.6, 4.8 and 4.11).

`served(connection, sessions)` is the object `subscriptions` of a session in `GET /v1/sessions/{session}` and of every
session row of `GET /v1/tasks/{task}/consumption`, from the rows of `hub.subscription_usage`
(`agent_hub.subscriptions.outbox`):

- `access`: the session's `model_access` (`subscription`, `api_key`, `platform`; null before its first start). Only
  `subscription` is served by a subscription; any other access names the kind the session runs on instead.
- `served`: every subscription record that served requests of the session, the latest use first (then most tokens,
  then the ID): its `subscription_id`, `owner_id` and `primary` (the record of a person a form without an ID means,
  `agent_hub.subscriptions.ownuse`; false for one an organization holds), its `provider` (the family of its kind, also
  for a record of another owner, `store.provider_of`), `first_at` (the start of the first five-minute slot with a
  request) and `last_at` (the end of the last one), so both are exact to five minutes, the requests and the four
  token counts with their sum `tokens`, `token_share`: those tokens over the session's tokens
  (`hub.usage_counter`, input + output + cache read + cache write; 0 without any), and `address`: the record's address
  sealed for the members of the session's organization (`agent_hub.subscriptions.addresses`, ADR-1892 section 6c). A
  record without one there is no entry (section 6e).
- `current`: the subscription in use now - the record of the latest use while the session's access is `subscription`
  and the session has not ended (`ended_at` null), else null (a session that moved to an API key or the platform, or
  that ended, runs on no subscription now), or while that record is no entry of `served`.
- `unattributed_tokens`: the session's tokens no subscription row holds (requests of an access that is no subscription,
  of a runner that did not name its subscription, of a record that is no entry of `served`, or of one that was removed
  since: its rows go with it).

Metadata only: record IDs, figures and sealed addresses, never a name, a plain address, a token or a credential. The
names are sealed in the records and in the addresses; the reader's client opens the ones it may read. The caller
checked `task:read` on the session's workgroup.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.subscriptions import addresses
from agent_hub.subscriptions.outbox import COUNTS, SLOT
from agent_hub.subscriptions.store import provider_of

Connection = psycopg.Connection[Any]
TOKENS = COUNTS[1:]
SERVED_MAX = 1000
"""The records listed per session, the latest use first (the contract's bound; a session is served by the few records
that may serve it, so the cut is a guard, never expected; `unattributed_tokens` counts every record)."""
SERVED = (
    "SELECT u.session_id, u.credential_id, u.owner_id,"
    " c.owner_kind = 'user' AND c.owner_id = u.owner_id AND c.id = hub.subscription_unnamed(c.owner_id, c.kind),"
    " u.org_id, c.kind, min(u.slot), max(u.slot), "
    + ", ".join(f"sum(u.{name})" for name in COUNTS)
    + " FROM hub.subscription_usage u JOIN hub.credential c ON c.id = u.credential_id"
    " WHERE u.session_id = ANY(%s) GROUP BY u.session_id, u.credential_id, u.owner_id, u.org_id, c.id"
)
"""The records that served each session with their sums; `org_id` is the session's organization (one per session, so
the grouping by it splits no record), and `kind` the record's own (`c.id` is the key of its row). `primary` is true for
the record of a person, of either program, that a form without an ID means, while the owner at the use holds it, and
false for every one an organization holds or held then, as in the use per person (`usage.FOREIGN`)."""


def figures(values: tuple[Any, ...]) -> dict[str, int]:
    """The requests and the four token counts of a row of sums, with their sum `tokens`."""
    found = {name: int(value) for name, value in zip(COUNTS, values, strict=True)}
    return {**found, "tokens": sum(found[name] for name in TOKENS)}


Of = tuple[str | None, int, bool]
"""What `served` needs of a session: its `model_access`, its tokens and whether it has ended."""


def served(connection: Connection, sessions: Mapping[UUID, Of]) -> dict[UUID, dict[str, Any]]:
    """Per session (`session ID -> (model_access, the session's tokens, ended)`) its object `subscriptions` (module
    docstring)."""
    found: dict[UUID, list[dict[str, Any]]] = {session: [] for session in sessions}
    rows = connection.execute(SERVED, (list(sessions),)).fetchall()
    # the address of each record sealed for the session's organization, read for all entries together
    # (`agent_hub.subscriptions.addresses`, "Reads"); a record whose address is not stored there is not named
    # (ADR-1892 section 6e, left out below), its tokens are unattributed
    wanted = [addresses.Wanted(row[1], () if row[4] is None else (str(row[4]),)) for row in rows]
    for row, address in zip(rows, addresses.annotate(connection, wanted), strict=True):
        session, record, owner, primary, _org, kind, first, last = row[:8]
        found[session].append(
            {
                "subscription_id": str(record),
                "owner_id": str(owner),
                "primary": bool(primary),
                "provider": provider_of(kind),
                "first_at": format_time(first),
                "last_at": format_time(last + SLOT),
                **figures(tuple(row[8:])),
                "address": address,
            }
        )
    answer: dict[UUID, dict[str, Any]] = {}
    for session, (access, tokens, ended) in sessions.items():
        entries = found[session]
        for entry in entries:
            entry["token_share"] = min(entry["tokens"] / tokens, 1.0) if tokens > 0 else 0.0
        entries.sort(key=lambda entry: entry["subscription_id"])
        # stable: equal uses keep the order of their IDs
        entries.sort(key=lambda entry: (entry["last_at"], entry["tokens"]), reverse=True)
        newest = entries[0] if entries and access == "subscription" and not ended else None
        entries = [entry for entry in entries if entry["address"] is not None]
        answer[session] = {
            "access": access,
            "current": None
            if newest is None or newest["address"] is None
            else {key: newest[key] for key in ("subscription_id", "owner_id", "primary", "provider")},
            "served": entries[:SERVED_MAX],
            "unattributed_tokens": max(tokens - sum(entry["tokens"] for entry in entries), 0),
        }
    return answer


def served_one(connection: Connection, session: UUID, of: Of) -> dict[str, Any]:
    """The object `subscriptions` of one session (module docstring)."""
    return served(connection, {session: of})[session]
