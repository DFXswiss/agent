"""Whether a device can open a subscription a new session may run on (task 01a29cae, the incident of 2026-12-22).

From 01:23 to about 07:45 UTC on 2026-12-22 the hub placed every new session of the DFX workgroup on one device whose
runner refused every subscription record of the organization (`wrap_unauthorized`). It was the emptiest device, so
the order of ADR-1452 chose it again and again, and every session there failed at once without a model access
(`model_access_unavailable`, `combination_unavailable`): the access decision (`agent_hub.models.access`) is made after
the placement, on the device the placement chose, and nothing brought its answer back into the placement.

The placement now asks the same facts the access decision reads, per candidate device, before it chooses
(`agent_hub.scheduler.load.with_reach`, point 2a of `agent_hub.scheduler.core`):

- **Which subscriptions a session may run on** (`needs`, `subscriptions`): the organization's further subscriptions
  the one rule releases for it (`agent_hub.subscriptions.shared.released_in`, named by the organization) and the
  owner's own subscription (the primary `claude_subscription` record). Only for a session whose access preference
  walks a subscription - `auto` or `subscription`, also as the access kind of a task's pinned combination of the
  Claude family (`agent_hub.models.access.plan`); a session on an API key or DFX access needs none, and neither does a
  task pinned to another family.
- **Which device opens one** (`lacking`): the device holds the key of the record's owner - the rule the access
  decision applies (`agent_hub.credentials.eligibility.eligible_owners`: a user's `CK` by the eligibility rule, an
  organization's credential key by a wrap of its current epoch) - and its runner has not refused that record there:
  neither the order of it (`agent_hub.models.limits`, `runner_refused` of that device while it holds) nor, for a
  released record, the record itself when it fetched it (`runner.inbound_rejected` with the source `credential` within
  `REJECTED_SECONDS` and since the record's current version, `_REJECTED`: on 2026-12-22 the device's runner refused
  every subscription of the organization with `wrap_unauthorized` thousands of times before any order). A platform
  device that reports token
  files of the operator (`hub.operator_quota`) counts as one that opens a subscription: the access decision may serve
  it from them, and from the operator's pool, which this check does not judge.

A device that opens none is not taken while another candidate that the scheduler could choose opens one; when none
does, every candidate stays as it is, so nothing waits that waited not before (the access decision then decides, as
before, and an attempt after a start without an access because of the device goes elsewhere,
`agent_hub.scheduler.health`). Other work - work VMs, test runs, CI checks - needs no subscription and is never judged
by it.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]

SUBSCRIPTION_KINDS = ("auto", "subscription")
"""The access preferences whose walk reaches a subscription (`agent_hub.models.access.plan`)."""
CLAUDE = "claude"
"""The provider family of every subscription the hub orders (`agent_hub.models.families.FAMILIES`)."""
OWN_SUBSCRIPTION = "claude_subscription"
"""The credential kind of the owner's own subscription (`agent_hub.models.access.CREDENTIAL`)."""

_PREFERENCE = (
    "SELECT COALESCE(c.access_kind, u.model_access, 'auto'), c.provider_family FROM hub.task t"
    " LEFT JOIN hub.task_combination c ON c.task_id = t.id"
    " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id WHERE t.id = %s"
)
_OWNER_PREFERENCE = "SELECT COALESCE((SELECT model_access FROM hub.user_settings WHERE user_id = %s), 'auto')"
_OWN = "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary"
REJECTED_SECONDS = 900
"""How far back a refusal of a record by a device's runner counts (`_REJECTED`): the runner fetches a changed record
again with every `credentials` hint and reconcile run, so a runner that still refuses it has said so again within this
time, and one that was updated stops counting by itself."""
_REJECTED = (
    "SELECT DISTINCT a.actor_id::text, a.target_id FROM hub.audit a"
    " JOIN hub.credential c ON c.id::text = a.target_id"
    " WHERE a.actor_id = ANY(%(devices)s::uuid[]) AND a.org_id IS NULL AND a.at >= %(since)s"
    " AND a.action = 'runner.inbound_rejected' AND a.detail->>'source' = 'credential'"
    " AND a.target_id = ANY(%(records)s) AND a.at >= c.updated_at"
)
"""`(device, record)` for every released record a device's runner refused within `REJECTED_SECONDS` and since the
record's current version (the runner's `runner.inbound_rejected` with the source `credential`, written by
`agent_runner.credentials.subscriptions.fetch`, e.g. `wrap_unauthorized` of a record whose author its reader rule does
not accept). A row of the device without an organization is read through the index `audit_actor_at`."""
_FILES = (
    "SELECT q.device_id::text FROM hub.operator_quota q"
    " WHERE q.device_id = ANY(%s::uuid[]) AND jsonb_array_length(q.snapshot) > 0"
)
"""The devices that report token files of the operator (`hub.operator_quota`, a snapshot that is always an array; only
a platform device reports one)."""


def needs(connection: Connection, task: UUID | str | None, owner: UUID | str) -> bool:
    """A session of `task` (or, before the task is stored, of `owner`) may run on a subscription (module docstring)."""
    if task is not None:
        row = connection.execute(_PREFERENCE, (task,)).fetchone()
        if row is not None:
            return row[0] in SUBSCRIPTION_KINDS and row[1] in (None, CLAUDE)
    found = connection.execute(_OWNER_PREFERENCE, (owner,)).fetchone()
    return found is not None and found[0] in SUBSCRIPTION_KINDS


@dataclass(frozen=True)
class Subscriptions:
    """The subscriptions a session of an organization's owner may run on: the released records with their owners, and
    the owner's own one (None without such a record)."""

    released: tuple[tuple[str, str], ...]
    """`(record ID, owner ID)` of each further subscription the rule releases for the organization."""
    own: str | None
    """The session owner's ID when the owner holds an own subscription."""

    def owners(self) -> set[str]:
        found = {owner for _record, owner in self.released}
        return found | ({self.own} if self.own is not None else set())

    def keys(self) -> list[str]:
        """The keys their limits are kept under (`agent_hub.models.limits`): the record ID, `own:<owner>`."""
        from agent_hub.models import limits  # noqa: PLC0415 - the models area imports the scheduler

        found = [record for record, _owner in self.released]
        return found + ([limits.own_key(self.own)] if self.own is not None else [])


def subscriptions(connection: Connection, org: UUID | str, owner: UUID | str) -> Subscriptions:
    """The subscriptions a session of `owner` in `org` may run on (module docstring)."""
    from agent_hub.subscriptions.shared import released_in  # noqa: PLC0415 - its imports reach the scheduler

    released = tuple((str(release.id), str(release.owner)) for release in released_in(connection, [str(org)], None))
    own = connection.execute(_OWN, (owner, OWN_SUBSCRIPTION)).fetchone() is not None
    return Subscriptions(released, str(owner) if own else None)


def lacking(connection: Connection, devices: Collection[str], found: Subscriptions, now: datetime) -> set[str]:
    """The devices among `devices` that open none of `found` (module docstring); empty when there is no subscription
    to open."""
    from agent_hub.credentials.eligibility import owners_by_device  # noqa: PLC0415 - eligibility reaches the scheduler
    from agent_hub.models import limits  # noqa: PLC0415 - the models area imports the scheduler

    wanted = sorted(set(devices))
    if not wanted or (not found.released and found.own is None):
        return set()
    opens = owners_by_device(connection, wanted, found.owners())
    held = limits.active(connection, found.keys(), now)
    files = {str(row[0]) for row in connection.execute(_FILES, (wanted,)).fetchall()}
    records = [record for record, _owner in found.released]
    rejected: set[tuple[str, str]] = set()
    if records:
        since = now - timedelta(seconds=REJECTED_SECONDS)
        params = {"devices": wanted, "since": since, "records": records}
        rejected = {(str(row[0]), str(row[1])) for row in connection.execute(_REJECTED, params).fetchall()}

    def usable(device: str, key: str, owner: str) -> bool:
        return owner in opens.get(device, set()) and limits.refused_by(held.get(key, []), UUID(device), now) is None

    def reaches(device: str) -> bool:
        if device in files:
            return True
        if any(usable(device, record, owner) and (device, record) not in rejected for record, owner in found.released):
            return True
        own = found.own
        return own is not None and usable(device, limits.own_key(own), own)

    return {device for device in wanted if not reaches(device)}
