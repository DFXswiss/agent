"""The catch-up list of `GET /v1/orgs/{org}/catch-up` (04-crypto.md sections 5.11 and 6.3 W2).

For the calling member the hub lists, from its verified log, the slots `{scope, scope_id, epoch, recipient_id}` of the
**current** epochs (for an admin reading a workgroup by inheritance: every epoch of it, ADR-058) that have no stored
wrap and that the caller may create (W1/W2, `agent_hub.log.catchup`):

- the `org` scope and every workgroup scope of this org (e.g. the wraps for a new member or a new device, or the
  caller's own self-wraps after `accept`);
- the caller's own `cred` scope for the principals of this org that are entitled to it (the devices assigned to a
  workgroup in which the caller has access, 04-crypto.md section 5.2a: "the user's existing CK is wrapped for the org's
  devices by catch-up"); other users' `cred` scopes are never listed (only their owners and eligible devices hold them);
- the org's own `cred` scope for a caller that reads it (an active admin or an admin's agent, KM-35 as amended by
  ADR-1892): every epoch the caller has a wrap of that a current reader made, for each active admin and admin's agent
  without one - never for a device -, so an admin added later opens every record of the organization. At most
  `ORG_CRED_MAX` per answer, the newest epochs when there are more; the next catch-up gets the rest.

For an own-identity agent (ADR-082) the caller is the agent and the `cred` scope is its user's (`owner`): the agent
fills every slot its user may fill and the slots of its user's entitlement for itself (every epoch the user holds,
section 9.4). Decertified platform devices are no recipients. The list is sorted by slot.
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import islice
from typing import Any

import psycopg

from agent_hub.log.catchup import missing_cred_wraps, missing_wraps
from agent_hub.log.state import DEVICE, OrgState
from agent_hub.log.wraps import CRED, WrapSlot, cred_readers
from agent_hub.orgs import logs
from agent_hub.support import store as support
from agent_hub.wraps.rules import cred_epoch

Connection = psycopg.Connection[Any]

ORG_CRED_MAX = 200
"""Slots of an org's own `cred` scope in one answer (the runner's bound per reconcile, `catchup.plan.MAX_WRAPS`)."""


EXISTING = (
    "SELECT k.scope, k.scope_id::text, k.recipient_id::text, array_agg(k.epoch)"
    " FROM unnest(%s::text[], %s::uuid[], %s::integer[]) AS s(scope, scope_id, epoch)"
    " JOIN hub.key_wrap k ON k.scope = s.scope AND k.scope_id = s.scope_id"
    " WHERE k.epoch = s.epoch OR k.recipient_id = ANY(%s::uuid[]) GROUP BY k.scope, k.scope_id, k.recipient_id"
)
"""The stored `org`/`wg` wraps of the current epochs and, for some recipients, of every epoch (`_existing`)."""


def _existing(connection: Connection, state: OrgState, roster: Iterable[str]) -> set[WrapSlot]:
    """The stored `org`/`wg` wraps that decide what is missing (`missing_wraps`): those of the current epochs, and those
    of older ones only for whom an older epoch can be missing - an admin (ADR-058), an agent, which gets what its user
    has, and a person of the support `roster` (ADR-096). The other wraps of older epochs, most of an organization's
    wraps after many rotations, are not read (ADR-1191)."""
    parents = {p.id: p.parent for p in state.principals.values() if p.parent is not None}
    history = sorted({*state.admins(), *parents, *parents.values(), *roster})
    scopes = state.scopes()
    epochs = [state.epoch(*scope) for scope in scopes]
    rows = connection.execute(
        EXISTING, ([scope for scope, _id in scopes], [found for _scope, found in scopes], epochs, history)
    )
    return {WrapSlot(row[0], row[1], epoch, row[2]) for row in rows for epoch in row[3]}


def _existing_cred(connection: Connection, owner: str) -> set[WrapSlot]:
    rows = connection.execute(
        "SELECT epoch, recipient_id FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s", (owner,)
    )
    return {WrapSlot(CRED, owner, row[0], str(row[1])) for row in rows}


def _missing_org_cred(connection: Connection, state: OrgState, caller: str, excluded: Iterable[str]) -> list[WrapSlot]:
    """The slots of the org's own `cred` scope the caller may fill (module docstring): a reader wraps for every other
    reader (W2, `may_wrap_cred`), and only an epoch it has a wrap of itself that a current reader made: every client
    refuses another one (`check_cred_wrap`), so its slots would be offered for good. None for a device: among them only
    a central executor may read this key (KM-35 as amended on 2026-12-21). None for anybody else."""
    readers = cred_readers([state], state.org, excluded)
    if caller not in readers:
        return []
    persons = sorted(reader for reader in readers if state.principals[reader].kind != DEVICE)
    have = _existing_cred(connection, state.org)
    rows = connection.execute(
        "SELECT epoch FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s"
        " AND wrapped_by = ANY(%s::uuid[]) ORDER BY epoch DESC",
        (state.org, caller, sorted(readers)),
    )
    held = [int(row[0]) for row in rows]
    slots = (WrapSlot(CRED, state.org, epoch, reader) for epoch in held for reader in persons)
    return list(islice((slot for slot in slots if slot not in have), ORG_CRED_MAX))


def catch_up(
    connection: Connection, org: logs.OrgRow, caller: str, root_key: bytes, *, owner: str | None = None
) -> list[WrapSlot]:
    """The missing wraps the caller may create, sorted; `owner` is the user whose `cred` scope is listed (the user of
    an agent caller; by default the caller)."""
    owner = owner or caller
    platform = logs.platform_state(connection, root_key)
    log = logs.verified_log(connection, org, platform)
    excluded = frozenset() if platform is None else platform.excluded(log.state)
    state = log.state
    # the support persons are recipients of every epoch of a released workgroup (ADR-096)
    roster = support.roster(platform)
    found = missing_wraps(log, caller, _existing(connection, state, roster), excluded, roster)
    found += _missing_org_cred(connection, state, caller, excluded)
    epoch = cred_epoch(connection, owner)
    if epoch is not None:
        member_logs = [logs.verified_log(connection, row, platform) for row in logs.member_orgs(connection, owner)]
        all_excluded = (
            frozenset()
            if platform is None
            else frozenset().union(*(platform.excluded(item.state) for item in member_logs))
        )
        cred = missing_cred_wraps(
            member_logs,
            owner,
            caller,
            current_epoch=epoch,
            existing=_existing_cred(connection, owner),
            excluded=all_excluded,
        )
        found += [slot for slot in cred if slot.recipient in state.principals]
    return sorted(found)
