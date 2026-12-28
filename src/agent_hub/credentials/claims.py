"""The one device that may ask the provider for a renewal of a subscription login now (ADR-092 section 2).

The provider replaces the refresh token with every renewal: of two devices that send the same one, the second is refused
or ends the login. The device the hub elects for an owner (`agent_hub.usage.polling`) renews, but the election can move
while its request is under way, or between its reading and its renewal. So the device claims the renewal right before it
asks the provider (`POST /v1/device/renewal-claims`), one rule for every subscription of either agent program:

- only the elected device gets a claim, and only on the stored version it is about to renew;
- while a claim is younger than `CLAIM_S`, no other device gets one on the record, also not on a later version: a record
  that is only sealed again keeps the refresh token the first device is replacing. The same device may claim again;
- nobody returns a claim. The device that holds one may write its renewal after the election moved, until `FINISH`
  (`may_finish`, read by `renewal.may_renew`), and after `CLAIM_S` the elected device takes over a renewal that never
  arrived. A device asks the provider only within a minute of its claim (`agent_runner.quota.claims`).

`running` tells the one write that would leave such a renewal without a record: a person's primary record that loses its
mark (`agent_hub.subscriptions.routes`).

The caller holds the owner's lock (`records.lock_owner`), which every write of a record takes as well: of two claims,
or of a claim and a write, one is decided after the other.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

CLAIM_S = 900
"""How long a claim keeps the other devices from the renewal: longer than a request to the provider and the first tries
of its write, shorter than the time a login is renewed before it expires."""
FINISH = timedelta(days=7)
"""How long the device of a claim may write the renewal it made with it."""

_OTHER = "SELECT 1 FROM hub.renewal_claim WHERE credential_id = %s AND device_id <> %s AND claimed_at > %s LIMIT 1"
_CLAIM = (
    "INSERT INTO hub.renewal_claim (credential_id, device_id, version, claimed_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (credential_id, device_id) DO UPDATE SET version = EXCLUDED.version,"
    " claimed_at = EXCLUDED.claimed_at"
)
_RUNNING = "SELECT 1 FROM hub.renewal_claim WHERE credential_id = %s AND version = %s AND claimed_at > %s LIMIT 1"
_FINISH = "SELECT 1 FROM hub.renewal_claim WHERE credential_id = %s AND device_id = %s AND claimed_at > %s"


def take(connection: Any, *, record: UUID, device: UUID, version: int, now: datetime) -> bool:
    """The device claims the renewal of the record at `version`; False while another device holds a claim on it."""
    if connection.execute(_OTHER, (record, device, now - timedelta(seconds=CLAIM_S))).fetchone() is not None:
        return False
    connection.execute(_CLAIM, (record, device, version, now))
    return True


def may_finish(connection: Any, record: UUID, device: UUID, now: datetime) -> bool:
    """The device claimed a renewal of the record that it may still write."""
    return connection.execute(_FINISH, (record, device, now - FINISH)).fetchone() is not None


def running(connection: Any, record: UUID, version: int, now: datetime) -> bool:
    """A device claimed the renewal of `version` of the record less than `CLAIM_S` ago. A renewal that arrived made the
    next version, so its claim names an older one and holds nothing back."""
    return connection.execute(_RUNNING, (record, version, now - timedelta(seconds=CLAIM_S))).fetchone() is not None
