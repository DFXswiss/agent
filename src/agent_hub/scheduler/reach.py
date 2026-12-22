"""Whether a device can open a subscription a new session may run on (task 01a29cae, the incident of 2026-12-22).

From 01:23 to about 07:45 UTC on 2026-12-22 the hub placed every new session of the DFX workgroup on one device whose
runner refused every subscription record of the organization (`wrap_unauthorized`). It was the emptiest device, so
the order of ADR-1452 chose it again and again, and every session there failed at once without a model access
(`model_access_unavailable`, `combination_unavailable`): the access decision (`agent_hub.models.access`) is made after
the placement, on the device the placement chose, and nothing brought its answer back into the placement.

The placement now asks the same facts the access decision reads, per candidate device, before it chooses
(`agent_hub.scheduler.load.with_reach`, point 2a of `agent_hub.scheduler.core`):

- **Whether the session may run on a subscription** (`preference`): its access preference walks one - `auto` or
  `subscription`, also as the access kind of a task's pinned combination of the first program's family
  (`agent_hub.models.access.plan`); a session on an API key or DFX access needs none, and neither does a task pinned to
  another family.
- **What it may run on** (`subscriptions`): the organization's further subscriptions the one rule releases for it
  (`agent_hub.subscriptions.shared.released_in`, named by the organization), the owner's own subscription (the primary
  `claude_subscription` record) and, for `auto`, the owner's own API key (the primary `anthropic_api_key` record): the
  walk of `auto` takes the own API key before the organization's subscriptions, so a device that opens it serves the
  session whatever it opens of the rest.
- **Which device opens one** (`lacking`): the device holds the key of the record's owner - the rule the access
  decision applies (`agent_hub.credentials.eligibility.eligible_owners`: a user's `CK` by the eligibility rule, an
  organization's credential key by a wrap of its current epoch) - and its runner has not refused it there. An own
  record (the owner's primary subscription or API key) counts as refused since the device's current connection and
  since the record was stored: an order of it refused for a reason of the device (`runner_refused` under the own key
  with a reason of `agent_hub.scheduler.health.DEVICE_REFUSALS`, no time ends it) or a fetch of it
  within `REJECTED_SECONDS` (`runner.inbound_rejected` with the target `<owner>:<kind>`; `_OWN_REFUSED`, Review 1 of
  #1992 at b07cbe5d). A released record counts as refused since the device's current connection
  (`hub.device_presence.connected_at`: an updated runner connects anew and is judged anew) and while its current
  version is the one refused: the device's runner refused an order of it for a reason of the device (`runner_refused`
  with that version as its `identity` and a reason of `DEVICE_REFUSALS`, `_ORDERED`; an expired token or a model the
  record does not serve fails on every device) - with no time that ends it, since a device taken out gets no order
  again and a refusal that expired would bring the next session back to it (Review 1 of #1992) -, or refused the
  record itself when it fetched it within `REJECTED_SECONDS` (`runner.inbound_rejected` with the source `credential`,
  `_REJECTED`; on 2026-12-22 the device's runner refused every subscription of the organization with
  `wrap_unauthorized` thousands of times before any order, without any order). A platform device that reports token
  files of the operator (`hub.operator_quota`) counts as one that opens a subscription: the access decision may serve
  it from them, and from the operator's pool, which this check does not judge.

A device that opens none is not taken while another candidate that the scheduler could choose (online, with the keys,
at the minimum runner version, paid, running the task's model) opens one; when none does, every candidate stays as it
is. So a session may now wait for room on the devices that open a subscription where it would have been placed on one
that opens none - and failed there at its start. Other work - work VMs, test runs, CI checks - needs no subscription and
is never judged by it.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.scheduler.health import DEVICE_REFUSALS

Connection = psycopg.Connection[Any]

AUTO = "auto"
SUBSCRIPTION_KINDS = (AUTO, "subscription")
"""The access preferences whose walk reaches a subscription (`agent_hub.models.access.plan`)."""
CLAUDE = "claude"
"""The provider family of the first program, the family of every subscription the hub orders
(`agent_hub.models.families.FAMILIES`)."""
OWN_SUBSCRIPTION = "claude_subscription"
OWN_API_KEY = "anthropic_api_key"
"""The credential kinds of the owner's own subscription and API key (`agent_hub.models.access.CREDENTIAL`)."""

_PREFERENCE = (
    "SELECT COALESCE(u.model_access, 'auto'), c.agent_program, c.provider_family, c.access_kind FROM hub.task t"
    " LEFT JOIN hub.task_combination c ON c.task_id = t.id"
    " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id WHERE t.id = %s"
)
_OWNER_PREFERENCE = "SELECT COALESCE((SELECT model_access FROM hub.user_settings WHERE user_id = %s), 'auto')"
_OWN = "SELECT kind FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s) AND is_primary"
_ORDERED = (
    "SELECT DISTINCT l.device_id::text, l.access_key FROM hub.access_limit l"
    " JOIN hub.credential c ON c.id::text = l.access_key"
    " JOIN hub.device_presence p ON p.device_id = l.device_id"
    " WHERE l.kind = 'runner_refused' AND l.access_key = ANY(%(records)s) AND l.device_id = ANY(%(devices)s::uuid[])"
    " AND l.reason = ANY(%(refusals)s) AND l.identity = c.version::text AND l.at >= c.updated_at"
    " AND l.at >= p.connected_at"
)
"""`(device, record)` for every released record whose current version the device's runner refused in an order since
the device's current connection, for a reason of the device (`agent_hub.scheduler.health.DEVICE_REFUSALS`; a refusal
any device would make - an expired token, a model the record does not serve - says nothing of the device, Review 2 of
#1992 at 65f84c2b; `agent_hub.models.limits.refuse` keeps the refused version as `identity` and the runner's reason as
`reason`); read through the index `access_limit_key` from the time the current version was stored (`updated_at`: an
order of that version comes after it), so a record's older refusals are not read."""
REJECTED_SECONDS = 900
"""How far back the refusal of a record a runner fetched counts (`_REJECTED`). The runner fetches a record it refuses
again and again without any order - the incident's device logged 8,538 refusals of five records in about twelve hours,
one per record every 25 s or so -, so a runner that still refuses it has said so within this time. The refusal of an
order, which a device taken out never gets again, holds without a time (`_ORDERED`)."""
_REJECTED = (
    "SELECT DISTINCT a.actor_id::text, a.target_id FROM hub.audit a"
    " JOIN hub.credential c ON c.id::text = a.target_id"
    " JOIN hub.device_presence p ON p.device_id = a.actor_id"
    " WHERE a.actor_id = ANY(%(devices)s::uuid[]) AND a.org_id IS NULL AND a.at >= %(since)s"
    " AND a.action = 'runner.inbound_rejected' AND a.detail->>'source' = 'credential'"
    " AND a.target_id = ANY(%(records)s) AND a.at >= c.updated_at AND a.at >= p.connected_at"
)
"""`(device, record)` for every released record whose current version the device's runner refused when it fetched it
within `REJECTED_SECONDS` and since the device's current connection (the runner's `runner.inbound_rejected` with the
source `credential`, written by `agent_runner.credentials.subscriptions.fetch`, e.g. `wrap_unauthorized` of a record
whose author its reader rule does not accept). A row of a device without an organization is read through the index
`audit_actor_at`."""
_OWN_REFUSED = (
    "SELECT DISTINCT l.device_id::text, o.key FROM unnest(%(keys)s::text[], %(kinds)s::text[]) o(key, kind)"
    " JOIN hub.credential c ON c.owner_id = %(owner)s::uuid AND c.kind = o.kind AND c.is_primary"
    " JOIN hub.access_limit l ON l.access_key = o.key AND l.kind = 'runner_refused'"
    " AND l.device_id = ANY(%(devices)s::uuid[]) AND l.reason = ANY(%(refusals)s) AND l.at >= c.updated_at"
    " JOIN hub.device_presence p ON p.device_id = l.device_id AND l.at >= p.connected_at"
    " UNION SELECT p.device_id::text, o.key FROM hub.device_presence p"
    " CROSS JOIN unnest(%(keys)s::text[], %(kinds)s::text[]) o(key, kind)"
    " JOIN hub.credential c ON c.owner_id = %(owner)s::uuid AND c.kind = o.kind AND c.is_primary"
    " CROSS JOIN LATERAL (SELECT 1 FROM hub.audit a"
    " WHERE a.actor_id = p.device_id AND a.org_id IS NULL AND a.at >= greatest(%(since)s, p.connected_at, c.updated_at)"
    " AND a.action = 'runner.inbound_rejected' AND a.detail->>'source' = 'credential'"
    " AND a.target_id = %(owner)s || ':' || o.kind LIMIT 1) x"
    " WHERE p.device_id = ANY(%(devices)s::uuid[])"
)
"""`(device, key)` for every own access of the session's owner (`key` its limit key, `kinds` its credential kind) whose
current primary record the device's runner refused since the record was stored and since the device's current
connection: an order of it (`runner_refused` for a reason of the device, as `_ORDERED`, kept under the own key without
a version, so compared with the record's `updated_at`; no time ends it, Review 1 of #1992 at b07cbe5d) or a fetch of
it within `REJECTED_SECONDS` (`runner.inbound_rejected` with the source `credential` and the target
`<owner>:<kind>`, written by `agent_runner.credentials.cache.fetch`). Read through `access_limit_key`, and through
`audit_actor_at` per device and key from the latest of `since`, its connection and the record's version: a `LATERAL`
read with `LIMIT 1`, which stops at the first refusal and which the planner cannot turn into a join over every refusal
(a join of the refusals with the devices took 36 ms at the volume of `test_placement_routes_timing.py`, an `EXISTS`
115 ms at the volume of `test_reach_timing.py` as a merge semi-join over a scan of the audit rows)."""
_FILES = (
    "SELECT q.device_id::text FROM hub.operator_quota q"
    " WHERE q.device_id = ANY(%s::uuid[]) AND jsonb_array_length(q.snapshot) > 0"
)
"""The devices that report token files of the operator (`hub.operator_quota`, a snapshot that is always an array; only
a platform device reports one)."""


def preference(connection: Connection, task: UUID | str | None, owner: UUID | str) -> str | None:
    """The access preference of a session of `task` (or, before the task is stored, of `owner`) when its walk reaches
    a subscription (`SUBSCRIPTION_KINDS`), else None (module docstring). The task's pinned combination holds as the
    access decision holds it (`agent_hub.models.access.facts_of`: `pinning.effective` under the hub's switches - its
    access kind and family replace the owner's setting only while the pin is in effect)."""
    from agent_hub.agents import combinations, pinning  # noqa: PLC0415 - the agents area reaches the scheduler
    from agent_hub.features import OFF  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the settings module imports this area's core

    if task is not None:
        row = connection.execute(_PREFERENCE, (task,)).fetchone()
        if row is not None:
            known = settings.access()
            pinned = pinning.effective(
                combinations.find(row[1], row[2], row[3]), OFF if known is None else known.features
            ).combination
            kind, family = (str(row[0]), None) if pinned is None else (pinned.kind, pinned.family)
            return kind if kind in SUBSCRIPTION_KINDS and family in (None, CLAUDE) else None
    found = connection.execute(_OWNER_PREFERENCE, (owner,)).fetchone()
    return str(found[0]) if found is not None and found[0] in SUBSCRIPTION_KINDS else None


@dataclass(frozen=True)
class Subscriptions:
    """What a session of an organization's owner may run on (module docstring): the released records with their
    owners, the owner's own subscription and the owner's own API key (None without such a record, the API key also
    for a session that does not walk `auto`)."""

    released: tuple[tuple[str, str], ...]
    """`(record ID, owner ID)` of each further subscription the rule releases for the organization."""
    own: str | None
    """The session owner's ID when the owner holds an own subscription."""
    api_key: str | None = None
    """The session owner's ID when the owner holds an own API key and the session walks `auto`."""

    def owners(self) -> set[str]:
        found = {owner for _record, owner in self.released}
        return found | {owner for owner in (self.own, self.api_key) if owner is not None}

    def own_keys(self) -> list[tuple[str, str, str]]:
        """`(key, owner, kind)` of the owner's own accesses: the key their limits are kept under
        (`agent_hub.models.limits.own_key`, `own_api_key`) and the credential kind of the record."""
        from agent_hub.models import limits  # noqa: PLC0415 - the models area imports the scheduler

        found = [] if self.own is None else [(limits.own_key(self.own), self.own, OWN_SUBSCRIPTION)]
        if self.api_key is not None:
            found.append((limits.own_api_key(self.api_key), self.api_key, OWN_API_KEY))
        return found


def subscriptions(connection: Connection, org: UUID | str, owner: UUID | str, *, auto: bool) -> Subscriptions:
    """What a session of `owner` in `org` may run on (module docstring); `auto`: the session walks `auto`, so the
    owner's own API key counts."""
    from agent_hub.subscriptions.shared import released_in  # noqa: PLC0415 - its imports reach the scheduler

    released = tuple((str(release.id), str(release.owner)) for release in released_in(connection, [str(org)], None))
    kinds = {str(row[0]) for row in connection.execute(_OWN, (owner, [OWN_SUBSCRIPTION, OWN_API_KEY])).fetchall()}
    return Subscriptions(
        released,
        str(owner) if OWN_SUBSCRIPTION in kinds else None,
        str(owner) if auto and OWN_API_KEY in kinds else None,
    )


def refusals(connection: Connection, statement: str, params: dict[str, Any]) -> set[tuple[str, str]]:
    """`(device, key)` of one of the refusal reads (`_ORDERED`, `_REJECTED`, `_OWN_REFUSED`). Never prepared
    (`prepare=False`, as `agent_hub.prflow.view.read`): psycopg sends the statement unnamed, which PostgreSQL always
    plans with the values of the call. A prepared `_REJECTED` took a generic plan from its sixth call: 2 ms with the
    values, 34 ms generic, at the volume of `tests/platform/hub/scheduler/test_reach_timing.py` (Review 1 of #1992 at
    7b2fefb2)."""
    return {(str(row[0]), str(row[1])) for row in connection.execute(statement, params, prepare=False).fetchall()}


def lacking(connection: Connection, devices: Collection[str], found: Subscriptions, now: datetime) -> set[str]:
    """The devices among `devices` that open none of `found` (module docstring); empty when there is nothing to
    open."""
    from agent_hub.credentials.eligibility import owners_by_device  # noqa: PLC0415 - eligibility reaches the scheduler

    wanted = sorted(set(devices))
    own = found.own_keys()
    if not wanted or (not found.released and not own):
        return set()
    opens = owners_by_device(connection, wanted, found.owners())
    files = {str(row[0]) for row in connection.execute(_FILES, (wanted,)).fetchall()}
    records = [record for record, _owner in found.released]
    since = now - timedelta(seconds=REJECTED_SECONDS)
    refused: set[tuple[str, str]] = set()
    if records:
        params = {"devices": wanted, "records": records, "since": since, "refusals": list(DEVICE_REFUSALS)}
        for statement in (_ORDERED, _REJECTED):
            refused |= refusals(connection, statement, params)
    if own:
        mine = {
            "devices": wanted,
            "since": since,
            "refusals": list(DEVICE_REFUSALS),
            "owner": own[0][1],
            "keys": [key for key, _owner, _kind in own],
            "kinds": [kind for _key, _owner, kind in own],
        }
        refused |= refusals(connection, _OWN_REFUSED, mine)

    def opened(device: str, owner: str) -> bool:
        return owner in opens.get(device, set())

    def reaches(device: str) -> bool:
        if device in files:
            return True
        if any(opened(device, owner) and (device, record) not in refused for record, owner in found.released):
            return True
        return any(opened(device, owner) and (device, key) not in refused for key, owner, _kind in own)

    return {device for device in wanted if not reaches(device)}
