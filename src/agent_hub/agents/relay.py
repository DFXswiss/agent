"""The hub side of the central model relay for the relayed provider families (ADR-1027; ADR-538 sections 3 and 3a).

The keys and logins of the families `openai` and `google` never reach a runner device (KONZEPT E-62; the owner's
decision 1 of 2026-12-12): they are sealed only to the central executor's key (`openai_api_key`,
`openai_subscription`, `google_api_key`, `google_subscription`), and a session of such a family reaches its model only
through the central model relay of ADR-538 section 3, which the central executor runs. The runner never opens, checks,
stores or provisions such a credential.

**The protocol is the relay's** (pull request #1030, `agent_hub.central.relay` there; this module builds none of it):
a valid central executor that announced `CENTRAL_FEATURE` lists the live sessions of platform devices whose runner
announced `RUNNER_FEATURE`, each with its access order and its family (`hub.session.bound_family`, which the pin sets
to the pinned family), issues a session grant sealed to the guest's boot key, and the hub hands that opaque grant to
the session's runner as `sessions[].relay` of the device state. The access order of such a session names the pinned
access kind and nothing a runner could open; no Claude record, no DFX access, no record of another family or kind is
ever ordered for it (`agent_hub.models.access._fixed`).

**The owner's record** (`has_record`): the relay injects the owner's record of the pinned family and kind
(`credential_kind`: `<family>_<kind>`, the injection rows of ADR-538 section 3a as #1030 reserves them). The hub asks
the credential store whether the owner holds a usable one - live and sealed to a valid central executor
(`agent_hub.model_credentials.store.has_usable`) - before anything else; without one the start fails with
`combination_unavailable` and the detail `credential`. Only the record of exactly the pinned kind counts: never a
Claude record, never the other kind of the family.

**While the relay is not deployed** (`deployed`: False until #1030 is in the base branch and this module asks its
`serves` for the organization's central executor and the device's `RUNNER_FEATURE`) the start fails visibly with
`combination_unavailable` and the detail `relay`; nothing falls back. The kind `subscription` of both families stays
`relay` until the owner decides the open points b and c of ADR-1027 section 12, also once the relay is deployed (the
credential store's `relay_serves`).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import Combination
from agent_hub.model_credentials import store

CENTRAL_FEATURE = "central.relay"
"""The feature a central executor announces when it runs the relay (#1030, `agent_hub.central.relay.FEATURE`)."""
RUNNER_FEATURE = "model.relay"
"""The feature a runner announces when its guests reach the relay (#1030, `agent_hub.central.relay.RUNNER_FEATURE`)."""


def credential_kind(combination: Combination) -> str:
    """The credential kind the relay injects for a relayed combination (module docstring): `openai_api_key`,
    `openai_subscription`, `google_api_key` or `google_subscription`."""
    assert combination.relayed  # only a relayed family has a record of the central executor
    return f"{combination.family}_{combination.kind}"


def has_record(connection: psycopg.Connection[Any], owner: UUID, combination: Combination, root_key: bytes) -> bool:
    """The owner holds a usable record of exactly the pinned kind (module docstring)."""
    return store.has_usable(connection, owner, credential_kind(combination), root_key)


RELAY_IN_BASE = False
"""Whether the central model relay of #1030 is part of this hub (module docstring): False until it is in the base
branch; the change that connects it replaces this flag by #1030's `agent_hub.central.relay.serves` for the
organization's central executor."""


def deployed(combination: Combination) -> bool:
    """The relay serves sessions of `combination` (module docstring): never a subscription kind
    (`store.relay_serves`, the owner's open point), and an API key only once the relay is in the base branch."""
    return store.relay_serves(credential_kind(combination)) and RELAY_IN_BASE
