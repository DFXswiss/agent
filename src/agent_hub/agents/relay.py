"""The hub side of the central model relay for the relayed provider families (ADR-1027; ADR-538 section 3).

The keys and logins of the families `openai` and `google` never reach a runner device (KONZEPT E-62; the owner's
decision 1 of 2026-12-12): they are sealed only to the central executor's key (`openai_api_key`,
`openai_subscription`, `google_api_key`, `google_subscription`), and a session of such a family reaches its model only
through the central model relay of ADR-538 section 3, which the central executor runs. The runner never opens, checks,
stores or provisions such a credential.

**The order of such a session** (ADR-818 section 5: the hub decides the access of every session) names the relay and
nothing a runner could open: `{kind: "relay", relay: {url, grant, family}}` (`RelayOrder.as_json`) - the relay's
address and a grant the central executor issues for this one session, which the relay checks; never a credential, a
record ID, a subscription or a token file. No other access is ever ordered for a relayed family: no Claude record, no
DFX access, no record of another family (`agent_hub.models.access`, `_relayed`).

**The owner's record** (`has_record`): the relay injects the owner's record of the pinned family and kind
(`credential_kind`: `<family>_<kind>`, the injection rows of ADR-538 section 3a as #1030 reserves them). The hub asks the
credential store whether the owner holds a usable one - live and sealed to a valid central executor
(`agent_hub.model_credentials.store.has_usable`) - before it names the relay; without one the start fails with
`combination_unavailable` and the detail `credential`. Only the record of exactly the pinned kind counts: never a Claude
record, never the other kind of the family.

**While no relay is there** `order_for` answers None, and the start fails visibly with `combination_unavailable` and
the detail `relay`; nothing falls back. develop has neither the relay nor a central executor that issues session
grants: the change that deploys them makes `order_for` answer the order and widens the stored order
(`hub.session_access.kind`) and the device state by the kind `relay` - until then no such order exists anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import Combination
from agent_hub.model_credentials import store

RELAY_KIND = "relay"
"""The `kind` of an order for a relayed family (never one of the access kinds a runner provisions)."""


@dataclass(frozen=True)
class RelayOrder:
    """The order of a session of a relayed family (module docstring)."""

    url: str
    grant: str
    family: str

    def as_json(self) -> dict[str, Any]:
        """The order's access as the device state will carry it: the relay, never a credential."""
        return {"kind": RELAY_KIND, "relay": {"url": self.url, "grant": self.grant, "family": self.family}}


def credential_kind(combination: Combination) -> str:
    """The credential kind the relay injects for a relayed combination (module docstring): `openai_api_key`,
    `openai_subscription`, `google_api_key` or `google_subscription`."""
    assert combination.relayed  # only a relayed family has a record of the central executor
    return f"{combination.family}_{combination.kind}"


def has_record(connection: psycopg.Connection[Any], owner: UUID, combination: Combination, root_key: bytes) -> bool:
    """The owner holds a usable record of exactly the pinned kind (module docstring)."""
    return store.has_usable(connection, owner, credential_kind(combination), root_key)


def order_for(session: UUID, family: str) -> RelayOrder | None:
    """The relay order of a session of `family`: None while no relay is deployed and no central executor issues a
    grant for it (module docstring) - always, for now."""
    del session, family  # named by the deployed relay's grant; there is none yet
    return None
