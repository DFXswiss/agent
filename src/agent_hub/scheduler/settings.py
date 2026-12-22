"""The scheduler settings of the running hub for the code paths that get no configuration (ADR-075, ADR-049).

The re-scheduling of follow-ups and refusal attempts (`agent_hub.sessions.prompts`, `agent_hub.sessions.retry`) runs
inside the device and outbox handlers, which receive the transaction but not the hub configuration. `bind(config)`
keeps `AGENT_HUB_CAPACITY_REFUSALS` and `AGENT_HUB_REFUSAL_HOLD_SECONDS` for the process:
the job `scheduler.reschedule` binds them at every run (also once before the first request) and the task routes bind
them on every request. Before the first binding the defaults apply (they only make the scheduler more generous).

The placement of a session and the creation of a child session decide the session's model access
(`agent_hub.models.access.decide`, ADR-818 section 1) and get no configuration either: `bind` also keeps what that
decision needs of it (`access()`: the platform root key, which verifies the platform log, the model catalog and the
key of the stored record verdicts, `agent_hub.models.verdict_key`, derived once per process).
Before the first binding there is none, and no decision is made (the log line `access.undecided`).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from agent_hub.config import (
    DEFAULT_CAPACITY_REFUSALS,
    DEFAULT_REFUSAL_HOLD_SECONDS,
    HubConfig,
    ModelCatalog,
)
from agent_hub.features import OFF, Switches
from agent_hub.models import verdict_key
from agent_hub.models.verdict_key import VerdictKey

_lock = threading.Lock()
_state: dict[str, Any] = {}


@dataclass(frozen=True)
class AccessSettings:
    """What the decision of a session's model access needs of the hub configuration (module docstring)."""

    root_key: bytes = field(repr=False)
    catalog: ModelCatalog
    features: Switches = OFF
    """The hub's feature switches: whether a task's pinned combination holds (ADR-1027, `agent_hub.agents.pinning`)."""
    verdict_key: VerdictKey | None = field(default=None, repr=False)
    """The MAC key of the stored record verdicts (`agent_hub.models.verdict_key`, ADR-1963); None: no stored verdict
    is read or written, every candidate is judged in the request."""


def bind(config: HubConfig) -> None:
    """Keep the settings of the running hub (module docstring)."""
    key = verdict_key.derive(config.signing_key, config.hub_key_id)
    with _lock:
        _state["refusals"] = config.capacity_refusals
        _state["hold"] = config.refusal_hold_seconds
        _state["access"] = AccessSettings(config.platform_root_key, config.model_catalog, config.features, key)


def unbind() -> None:
    """Forget the bound settings (tests)."""
    with _lock:
        _state.clear()


def capacity_refusals() -> int:
    """`AGENT_HUB_CAPACITY_REFUSALS`."""
    found: int = _state.get("refusals", DEFAULT_CAPACITY_REFUSALS)
    return found


def refusal_hold_seconds() -> int:
    """`AGENT_HUB_REFUSAL_HOLD_SECONDS`."""
    found: int = _state.get("hold", DEFAULT_REFUSAL_HOLD_SECONDS)
    return found


def access() -> AccessSettings | None:
    """What the decision of a session's model access needs (`AccessSettings`); None before the first binding."""
    found: AccessSettings | None = _state.get("access")
    return found
