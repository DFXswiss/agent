"""The hub's own rules for a batch of the platform log (`agent_hub.platform.log.append`), which the verification of the
log itself (`agent_hub.log.platform`) does not know:

- ADR-005: an invitation expires in the future and within 30 days (`request_invalid`), and its ID is unused, also by an
  invitation of an organization (`id_conflict`);
- the ID of a certified device belongs to no other principal and to no device of an organization (`id_conflict`);
- `org_platform_access` and `org_operator_subscriptions` name a known organization (`not_found`);
- ADR-060, ADR-079, ADR-096, contracts/changes/VM-SLOTS.md: an older runner verifies the whole platform log and would
  stop at an unknown type, value or form (and so miss every later decertification); every active device - of the
  platform for the certifications of users, of every kind otherwise, as organization devices verify the platform log
  too - must have announced the feature of such an entry first (`peer_outdated`).

`check` judges the entries one after the other, each on top of the ones before it in the batch, so the first entry that
breaks a rule decides the refusal. What the rules ask of the database is read before, for the whole batch at once: at
most four statements and one per feature, however many entries the batch has (ADR-1191: five hundred invitations asked
five hundred times whether their ID is used). Nobody else appends meanwhile (`PLATFORM_LOG_LOCK`).

Before all that `check_size` refuses a batch with more than `MAX_CERTIFICATIONS` entries `device_certify`
(`request_invalid`, named by the first one too many); the operator CLI sends more of them in several batches.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast

import psycopg

from agent_hub.config import LIMITS
from agent_hub.crypto.encoding import parse_time
from agent_hub.db.arrays import uuid_array
from agent_hub.device.enroll import FORMER_COUNTERS
from agent_hub.device.features import LOG_ADMIT, LOG_CAPACITY, LOG_POLICY, LOG_SUPPORT, outdated_devices
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
Body = dict[str, object]
INVITE_TYPES = frozenset({"device_invite", "user_invite"})
ORG_TYPES = frozenset({"org_platform_access", "org_operator_subscriptions"})
USER_TYPES = frozenset({"user_certify", "user_decertify"})
ROLE_TYPES = frozenset({"role_grant", "role_revoke"})
OPERATOR_ROLE = "operator"
SUPPORT_ROLE = "support"
"""ADR-096: a role value an older runner does not know; it waits for the runners' feature `log.support`."""
POLICY_TYPES = frozenset({"platform_policy", "org_operator_subscriptions"})
"""ADR-079: entries an older runner does not know; like `USER_TYPES` they wait for the runners' feature `log.policy`
(also a `role_grant` / `role_revoke` of the new role `operator`)."""
MAX_DETAIL_DEVICES = 64
MAX_CERTIFICATIONS = 250
"""The entries `device_certify` of one batch: each has three signatures to verify, any other entry one, and the request
answers within its maximum (ADR-1191; `tests/platform/hub/platform/test_append_timing.py`)."""


@dataclass(frozen=True)
class _Device:
    """A device as the entries judged so far leave it."""

    kind: str
    active: bool
    retired: bool


def _claims_certification(entry: object) -> bool:
    """The entry, not checked yet, says it is a `device_certify`."""
    body = entry.get("body") if isinstance(entry, dict) else None
    return isinstance(body, dict) and body.get("type") == "device_certify"


def check_size(entries: Sequence[object]) -> None:
    """Refuse a batch with more certifications than `MAX_CERTIFICATIONS`, before any of it is verified."""
    certifications = [index for index, entry in enumerate(entries) if _claims_certification(entry)]
    if len(certifications) > MAX_CERTIFICATIONS:
        raise HubError("request_invalid", detail={"pointers": [f"/entries/{certifications[MAX_CERTIFICATIONS]}"]})


def _waits_for(body: Body) -> tuple[str, str | None] | None:
    """The feature every active device of a kind (None: of every kind) must have announced before the entry; None for
    an entry every runner reads."""
    kind = body["type"]
    if kind == "device_certify" and FORMER_COUNTERS.isdisjoint(cast(dict[str, object], body["capacity"])):
        return LOG_CAPACITY, None
    if kind in USER_TYPES:
        return LOG_ADMIT, "platform"
    if kind in POLICY_TYPES or (kind in ROLE_TYPES and body["role"] == OPERATOR_ROLE):
        return LOG_POLICY, None
    if kind in ROLE_TYPES and body["role"] == SUPPORT_ROLE:
        return LOG_SUPPORT, None
    return None


def _named(bodies: Sequence[Body], types: frozenset[str], field: str) -> list[str]:
    """The distinct values of `field` in the entries of `types`, sorted."""
    return sorted({cast(str, body[field]) for body in bodies if body["type"] in types})


class _Batch:
    """What the rules need to know for the entries `bodies`, read once; `follow` carries an entry's effect on the
    devices over to the entries behind it."""

    def __init__(self, connection: Connection, bodies: Sequence[Body]) -> None:
        self.used_invites: set[str] = set()
        self.orgs: set[str] = set()
        self.principals: dict[str, str] = {}
        self.devices: dict[str, _Device] = {}
        self.outdated: dict[str, set[str]] = {}
        invites = _named(bodies, INVITE_TYPES, "invite_id")
        if invites:
            rows = connection.execute("SELECT id FROM hub.invite WHERE id = ANY(%b::text[])", (invites,))
            self.used_invites = {str(row[0]) for row in rows}
        orgs = _named(bodies, ORG_TYPES, "org")
        if orgs:
            rows = connection.execute("SELECT id FROM hub.org WHERE id = ANY(%s::uuid[])", (uuid_array(orgs),))
            self.orgs = {str(row[0]) for row in rows}
        certified = _named(bodies, frozenset({"device_certify"}), "device")
        if certified:
            rows = connection.execute(
                "SELECT id, kind FROM hub.principal WHERE id = ANY(%s::uuid[])", (uuid_array(certified),)
            )
            self.principals = {str(row[0]): str(row[1]) for row in rows}
        features = sorted({found[0] for found in map(_waits_for, bodies) if found is not None})
        if certified or features:
            rows = connection.execute(
                "SELECT id, kind, state = 'active', retired_at IS NOT NULL FROM hub.device"
                " WHERE state = 'active' OR id = ANY(%s::uuid[])",
                (uuid_array(certified),),
            )
            self.devices = {str(row[0]): _Device(str(row[1]), bool(row[2]), bool(row[3])) for row in rows}
        for feature in features:
            self.outdated[feature] = set(outdated_devices(connection, self.devices, feature))

    def follow(self, body: Body) -> None:
        """The entry passed: the state of its device for the entries behind it, as the projection stores it
        (`agent_hub.platform.projection`). A device first known by its certification has announced nothing yet."""
        if body["type"] not in ("device_certify", "device_decertify"):
            return
        device, certify = cast(str, body["device"]), body["type"] == "device_certify"
        known = self.devices.get(device)
        if known is not None:
            self.devices[device] = replace(known, active=known.active if known.retired else certify)
        elif certify:
            self.devices[device] = _Device("platform", active=True, retired=False)
            for late in self.outdated.values():
                late.add(device)


def _check_invite(batch: _Batch, body: Body, now: datetime, pointer: str) -> None:
    expires = parse_time(body["expires"])
    if not now < expires <= now + timedelta(seconds=LIMITS["invite_max_seconds"]):
        raise HubError("request_invalid", detail={"pointers": [pointer + "/body/expires"]})
    if body["invite_id"] in batch.used_invites:
        raise HubError("id_conflict", detail={"pointers": [pointer + "/body/invite_id"]})


def _check_certified(batch: _Batch, body: Body, pointer: str) -> None:
    device = cast(str, body["device"])
    known = batch.devices.get(device)
    if batch.principals.get(device, "device") != "device" or (known is not None and known.kind != "platform"):
        raise HubError("id_conflict", detail={"pointers": [pointer + "/body/device"]})


def _require_feature(batch: _Batch, feature: str, kind: str | None) -> None:
    late = sorted(
        device
        for device in batch.outdated[feature]
        if batch.devices[device].active and kind in (None, batch.devices[device].kind)
    )
    if late:
        raise HubError("peer_outdated", detail={"devices": late[:MAX_DETAIL_DEVICES]})


def check(connection: Connection, bodies: Sequence[Body], now: datetime) -> None:
    """Refuse the batch at its first entry that breaks a rule (module docstring)."""
    batch = _Batch(connection, bodies)
    for index, body in enumerate(bodies):
        pointer = f"/entries/{index}"
        if body["type"] in INVITE_TYPES:
            _check_invite(batch, body, now, pointer)
        elif body["type"] == "device_certify":
            _check_certified(batch, body, pointer)
        elif body["type"] in ORG_TYPES and body["org"] not in batch.orgs:
            raise HubError("not_found", detail={"pointers": [pointer + "/body/org"]})
        waits = _waits_for(body)
        if waits is not None:
            _require_feature(batch, *waits)
        batch.follow(body)
