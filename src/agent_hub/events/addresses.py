"""The hub's check of the writer of a `subscription.address` event (ADR-1892 section 6b, amended on 2026-12-23 after
Review 1 of pull request 2260).

The kind matrix takes the kind from every member of the organization (`org_member`); this check, run by
`agent_hub.events.store.append_events` for every way into `hub.event`, narrows it to an author who may open the record
the event names (`ref`, a record ID of `hub.credential`):

- a record the organization owns (`owner_kind` `org`): its `owner_id` is the event's organization, and the author is an
  active admin of it by the hub's verified log (an agent: its user, `OrgState.is_admin`);
- a record a person owns (`owner_kind` `user`; also one of the operator's pool, whose owner is the operator): the author
  is the owner or an agent of the owner (`OrgState.acting`);
- anything else - no subscription record under that ID, a record of another organization, another author - is
  `403 forbidden`.

`ADDRESSES_PER_REF` bounds the events of one record in one organization's scope (`403 forbidden` beyond it): a client
writes an address only when it is missing or changed, so a record needs a handful in its life, and the readers, which
read the newest `web/src/core/subscriptions/addresses.ts` `ADDRESS_PAGES` pages of the kind, are never flooded: an
organization holds at most `ADDRESSES_PER_REF` events per subscription its writers hold. The bound is checked under the
lock of the scope's head (`append_events` after `_lock_heads`), so two concurrent calls cannot both take the last
place; it counts the events this call stored before as well.

Statements: one primary-key read of `hub.credential` and one count over `event_kind_ref (kind, ref)` (at most
`ADDRESSES_PER_REF` rows per organization the record is visible in) per event, each far below 100 ms (ADR-1191;
measured in `tests/platform/hub/subscriptions/test_subscription_address.py`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import psycopg

from agent_hub.errors import HubError
from agent_hub.log.state import OrgState

Connection = psycopg.Connection[Any]

ADDRESS = "subscription.address"
RECORD_KINDS = ("claude_subscription", "openai_subscription")
"""The record kinds a subscription's address names: the first program's subscriptions and the second program's login."""
ADDRESSES_PER_REF = 10
"""The most `subscription.address` events one record holds in one organization's scope (module docstring)."""

OWNER = "SELECT owner_id, owner_kind FROM hub.credential WHERE id = %s AND kind = ANY(%s::text[])"
COUNT = "SELECT count(*) FROM hub.event WHERE kind = %s AND ref = %s AND scope_id = %s"


def check_writer(connection: Connection, header: Mapping[str, object], state: OrgState) -> None:
    """`403 forbidden` unless the author of the `subscription.address` event `header` may open its record (module
    docstring); the caller checked E1-E8 before."""
    row = connection.execute(OWNER, (header["ref"], list(RECORD_KINDS))).fetchone()
    if row is None:
        raise HubError("forbidden")
    owner, owner_kind = str(row[0]), cast(str, row[1])
    author = cast(str, header["author"])
    if owner_kind == "org":
        allowed = owner == str(header["org"]) and state.is_admin(author)
    else:
        allowed = state.acting(author) == owner
    if not allowed:
        raise HubError("forbidden")


def check_bound(connection: Connection, header: Mapping[str, object]) -> None:
    """`403 forbidden` when the record of `header` holds `ADDRESSES_PER_REF` events in the scope already (module
    docstring); called under the lock of the scope's head."""
    row = connection.execute(COUNT, (ADDRESS, header["ref"], header["scope_id"])).fetchone()
    if int(cast(tuple[int], row)[0]) >= ADDRESSES_PER_REF:
        raise HubError("forbidden")
