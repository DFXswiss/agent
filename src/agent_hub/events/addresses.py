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
wrote an address only when it was missing or changed (none writes now), so a record holds a handful; the readers, which
read the newest `ADDRESS_PAGES` pages of the kind (`web/src/core/subscriptions/addresses.ts`,
`agent_platform.account.Account.subscription_addresses`), are never flooded: an organization holds at most
`ADDRESSES_PER_REF` events per subscription its writers hold. The bound is counted under the lock of the scope's head
(`append_events` after `_lock_heads`), so two concurrent calls cannot both take the last place, and it counts the events
of the same call too (`Records.check`).

One statement per call, whatever the number of events (`RECORDS`): the records of every `ref` of the call by primary
key, each with its stored events per scope of the call over `event_kind_ref (kind, ref)` (at most `ADDRESSES_PER_REF`
rows per record and scope), read once under the scope heads' locks - far below 100 ms (ADR-1191; measured with 100
events in `tests/platform/hub/subscriptions/test_subscription_address.py`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.log.state import OrgState

Connection = psycopg.Connection[Any]

ADDRESS = "subscription.address"
RECORD_KINDS = ("claude_subscription", "openai_subscription")
"""The record kinds a subscription's address names: the first program's subscriptions and the second program's login."""
ADDRESSES_PER_REF = 10
"""The most `subscription.address` events one record holds in one organization's scope (module docstring)."""

RECORDS = (
    "SELECT c.id, c.owner_id, c.owner_kind, e.scope_id, count(e.scope_id) FROM hub.credential c"
    " LEFT JOIN hub.event e ON e.kind = %s AND e.ref = c.id::text AND e.scope_id = ANY(%s::uuid[])"
    " WHERE c.id = ANY(%s::uuid[]) AND c.kind = ANY(%s::text[])"
    " GROUP BY c.id, c.owner_id, c.owner_kind, e.scope_id"
)


def canonical(ref: object) -> bool:
    """Whether `ref` is a UUID in its canonical form - lower-case hex with hyphens, as PostgreSQL writes `uuid::text` -
    and no other spelling `UUID` takes (upper case, no hyphens, the prefixes `urn:`, `uuid:`, `urn:uuid:`, braces)."""
    if not isinstance(ref, str):
        return False
    try:
        return str(UUID(ref)) == ref
    except ValueError:
        return False


class Records:
    """The records the `subscription.address` events of a call name - their owners and their stored events per scope -
    read in one statement under the scope heads' locks (`RECORDS`; none without such an event), then checked and taken
    event by event (module docstring)."""

    def __init__(self, connection: Connection, headers: Iterable[Mapping[str, object]]) -> None:
        listed = [header for header in headers if header["kind"] == ADDRESS]
        self.owners: dict[str, tuple[str, str]] = {}
        self.counts: dict[tuple[str, str], int] = {}
        # only the canonical form of a record ID (`c.id::text`) names a record: another form of the same ID would pass
        # the writer's check and escape the count of its stored events (`canonical`)
        refs = sorted({str(header["ref"]) for header in listed if canonical(header["ref"])})
        if not refs:
            return
        scopes = sorted({str(header["scope_id"]) for header in listed})
        rows = connection.execute(RECORDS, (ADDRESS, scopes, refs, list(RECORD_KINDS))).fetchall()
        for record, owner, kind, scope, count in rows:
            self.owners[str(record)] = (str(owner), cast(str, kind))
            if scope is not None:
                self.counts[(str(scope), str(record))] = int(count)

    def check(self, header: Mapping[str, object], state: OrgState) -> None:
        """`403 forbidden` unless the `ref` of the `subscription.address` event `header` is a record ID in its canonical
        form, its author may open the record and the record holds fewer than `ADDRESSES_PER_REF` events in the scope -
        the ones this call took before included (module docstring); counts the event. Any other kind passes."""
        if header["kind"] != ADDRESS:
            return
        if not canonical(header["ref"]):
            raise HubError("forbidden")
        check_writer(self.owners, header, state)
        key = (str(header["scope_id"]), str(header["ref"]))
        if self.counts.get(key, 0) >= ADDRESSES_PER_REF:
            raise HubError("forbidden")
        self.counts[key] = self.counts.get(key, 0) + 1


def check_writer(owners: Mapping[str, tuple[str, str]], header: Mapping[str, object], state: OrgState) -> None:
    """`403 forbidden` unless the author of the `subscription.address` event `header` may open its record (module
    docstring; `owners`: record ID -> (owner ID, owner kind))."""
    record = owners.get(str(header["ref"]))
    if record is None:
        raise HubError("forbidden")
    owner, owner_kind = record
    author = cast(str, header["author"])
    if owner_kind == "org":
        allowed = owner == str(header["org"]) and state.is_admin(author)
    else:
        allowed = state.acting(author) == owner
    if not allowed:
        raise HubError("forbidden")
