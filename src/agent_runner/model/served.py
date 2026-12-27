"""Which subscription record served a request (ADR-103 section 1; 05-runner.md section 10.4).

The `usage` handler (`model.usage`) adds `subscription_id` to its item towards a hub whose device state has
`subscriptions.api >= 2` (`api`), so the hub can show who used how much of which subscription. Metadata only: the
record ID, never a token or a name.

A session may move to another subscription while a request of it still runs, or before the journal hands its record
over. So the record is bound to the request itself, never read from what the session runs on when the record is
processed (guest change `USAGE-SERVED-BY`):

- direct form: every delivery names the record its credential was opened from (`marked`, `record_of`), the gateway
  keeps it with that very credential and names it in the `usage` record of each request the credential served;
- relay form: the central relay names in its answer the record whose credential served the request
  (`relay.server`), because it follows the session's newest order under one grant;
- `named(body)` reads it from the record. A `usage` record that names none - a token file of the operator, an access
  that is no subscription, a guest without the change, an entry from before it - is attributed to no subscription: the
  session may have moved since, and nothing is guessed.

The hub keeps a row only for a record that may serve the session (`agent_hub.subscriptions.outbox`), so a guest cannot
book its use on a foreign subscription.

`runner.session.served_record` (the record of the session's last order) is neither written nor read any more.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_runner.model.access import Stamp
from agent_runner.model.operator import SHARED_PREFIX
from agent_runner.subagents import guest_features

API = 2
FIELD = "subscription_id"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def api(desired: Mapping[str, Any] | None) -> bool:
    """The hub announces `subscriptions.api >= 2` in its device state."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= API


def _record_id(value: object) -> str | None:
    return value if isinstance(value, str) and _UUID_RE.fullmatch(value) else None


def record_of(stamp: Stamp) -> str | None:
    """The subscription record the provisioning `stamp` was opened from: the one of a pool entry `sub-<record ID>`
    (None for a token file), else the login's own; None for an access that is no subscription."""
    if stamp.access != "subscription":
        return None
    if stamp.operator is not None:
        name = stamp.operator[0]
        return _record_id(name[len(SHARED_PREFIX) :]) if name.startswith(SHARED_PREFIX) else None
    return _record_id(stamp.record or stamp.opened)


async def marked(env: Any, vm_id: str | None, stamp: Stamp, body: Mapping[str, Any]) -> Mapping[str, Any]:
    """The credential `body` of `stamp` as it is put to the guest of `vm_id`, with the record it was opened from; as it
    is in the relay form, without a record, and for a guest that does not know the field (its contract is closed)."""
    record = None if "relay" in body else record_of(stamp)
    if record is None or not await guest_features.current_guest(env.db, vm_id, guest_features.SERVED_BY):
        return body
    return {**body, FIELD: record}


def named(body: Mapping[str, Any]) -> str | None:
    """The subscription record a `usage` record names for its request, None without one (module docstring)."""
    return _record_id(body.get(FIELD))
