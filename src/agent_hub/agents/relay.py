"""The hub side of the central model relay for the relayed provider family (ADR-1027; ADR-538 sections 3 and 3a).

The keys and logins of the family `google` never reach a runner device (KONZEPT E-62; the owner's decision 1 of
2026-12-12): they are sealed only to the central executor's key (`google_api_key`, `google_subscription`), and a
session of that family reaches its model only through the central model relay of ADR-538 section 3, which the central
executor runs. The runner never opens, checks, stores or provisions such a credential.

The family `openai` is no relayed family any more (the owner decision of 2026-12-14, recorded in ADR-1027 and
ADR-538): the second agent program runs exactly like the first, its records are the organization's subscription
under its credential key (ADR-1882 as amended on 2026-12-21) and the owner's records under `CK`, and its access order
takes the organization's first and walks `own` over the owner's after it (`agent_hub.models.access`). The relay serves
its sessions as it serves the first program's - only while a central executor serves it online
(`agent_hub.central.relay`) -; nothing of this module decides its access.

**The protocol is the relay's** (`agent_hub.central.relay`; this module builds none of it): a valid central executor
that announced `CENTRAL_FEATURE` lists the live sessions of platform devices whose runner announced `RUNNER_FEATURE`,
each with its access order and its family (the task's pinned family: the hub binds such a session to no Claude family,
`agent_hub.models.access.bind`), issues a session grant sealed to the guest's boot key, and the hub hands that opaque
grant to the session's runner as `sessions[].relay` of the device state. The access order of such a session names the
pinned access kind and nothing a runner could open; no Claude record, no DFX access, no record of another family or
kind is ever ordered for it (`agent_hub.models.access._fixed`).

**The owner's record** (`has_record`): the relay injects the owner's record of the pinned family and kind
(`credential_kind`: `<family>_<kind>`, the injection rows of ADR-538 section 3a as #1030 reserves them). The hub asks
the credential store whether the owner holds a usable one - live and sealed to a valid central executor
(`agent_hub.model_credentials.store.has_usable`) - before anything else; without one the start fails with
`combination_unavailable` and the detail `credential`. Only the record of exactly the pinned kind counts: never a
Claude record, never the other kind of the family.

**The relay order** (`deployed`): while a valid central executor serves the relay (#1030's `serves`: certified,
announcing `central.relay`, online) and the session's device is a platform device whose runner announced
`RUNNER_FEATURE`, the access order names the pinned kind (`agent_hub.models.access._pinned_order`); the runner carries
it out in the relay form (#1030's `agent_runner.model.relay`: the grant sealed to the guest's boot key, no secret).
Otherwise the start fails visibly with `combination_unavailable` and the detail `relay`; nothing falls back. The kind
`subscription` of `google` stays `relay` until the owner decides the open points b and c of ADR-1027 section 12 (the
credential store's `relay_serves`).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import Combination
from agent_hub.central import relay as central_relay
from agent_hub.central import store as central_store
from agent_hub.model_credentials import store

CENTRAL_FEATURE = central_relay.FEATURE
"""The feature a central executor announces when it runs the relay (#1030, `agent_hub.central.relay.FEATURE`)."""
RUNNER_FEATURE = central_relay.RUNNER_FEATURE
"""The feature a runner announces when its guests reach the relay (#1030, `agent_hub.central.relay.RUNNER_FEATURE`)."""


def credential_kind(combination: Combination) -> str:
    """The credential kind the relay injects for a relayed combination (module docstring): `google_api_key` or
    `google_subscription`."""
    assert combination.relayed  # only a relayed family has a record of the central executor
    return combination.credential_kind


def has_record(connection: psycopg.Connection[Any], owner: UUID, combination: Combination, root_key: bytes) -> bool:
    """The owner holds a usable record of exactly the pinned kind (module docstring)."""
    return store.has_usable(connection, owner, credential_kind(combination), root_key)


RELAY_FUNCTION = central_relay.RELAY
"""The function `relay` of the device state's `central.functions` (#1030): named while a central executor serves it."""


def serving(connection: psycopg.Connection[Any], root_key: bytes, online: central_relay.Online) -> bool:
    """A valid central executor serves the relay now (#1030's `agent_hub.central.relay.serves`: certified, announces
    `central.relay`, online). Any of them serves every listed session (ADR-538 section 1)."""
    return any(
        central_relay.serves(connection, executor, root_key, online)
        for executor in central_store.executors(connection, root_key)
    )


def runs_relay(connection: psycopg.Connection[Any], device: UUID) -> bool:
    """The session's device is a platform device whose runner announced `model.relay` (#1030's `RUNNER_FEATURE`):
    only its sessions are listed to the relay and get a grant (`agent_hub.central.relay.LIVE_FROM`)."""
    row = connection.execute(
        "SELECT kind = 'platform' AND %s = ANY(features) FROM hub.device WHERE id = %s", (RUNNER_FEATURE, device)
    ).fetchone()
    return row is not None and bool(row[0])


def deployed(
    connection: psycopg.Connection[Any],
    combination: Combination,
    device: UUID,
    root_key: bytes,
    online: central_relay.Online,
) -> bool:
    """The relay serves a session of the relayed `combination` on `device` now (module docstring): never a
    subscription kind (`store.relay_serves`, the owner's open point), and an API key only while a central executor
    serves the relay online and the session's device reaches it. False for a family that is not relayed (`openai`):
    its access is decided by the walk over the owner's own record, never by this."""
    return (
        combination.relayed
        and store.relay_serves(credential_kind(combination))
        and runs_relay(connection, device)
        and serving(connection, root_key, online)
    )
