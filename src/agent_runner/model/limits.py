"""The access keys of this device and the latest quota reading of each (KOR-50, ADR-081 section 2; KONZEPT E-73,
ADR-818 sections 6 and 10).

**This device keeps no limit.** Until ADR-818 it marked a subscription access used up, blocked, deferred or not
covering a model, kept those marks in the table `runner.access_limit` and decided with them where a session runs. The
hub keeps the limits now (`hub.access_limit`, `agent_hub.models.limits`): the runner reports what its gateway observed
(`model.orders.observed`) and what its quota polls read (`quota.subscription`, `quota.operator`), and marks nothing.
The table `runner.access_limit` is neither read nor written any more; its rows stay where they are until the tables of
the runner are stripped (ADR-538 section 6).

What is left here is naming and measurement:

- an **access key** names one access of this device: `own:<owner_id>` (the owner's own Claude subscription),
  `operator:<entry>` (a token file of the operator's subscriptions or a further subscription `sub-<record ID>`) and
  `dfxkey:<device_id>` (the limited DFX key of an org device, ADR-081 section 7); `access_key(env, session, bound)` is
  the key of a session's current access, None for one that has none (an API key, the platform key of a platform
  device);
- `Limits` (one per daemon, `limits_for(context)`) holds the latest quota reading of each token file of the operator's
  subscriptions (`readings`, never a token); `note(context, key, reading)` stores one. The snapshot `operator_quota`
  reports them (`quota.operator`).

`PROBE_S` is the time after which a release this device does not know is tried again (`model.retry`: the continuation
of a turn a rate limit ended).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_runner.quota.reader import Reading

ATTRIBUTE = "model_limits"
PROBE_S = 900.0
OWN = "own:"
OPERATOR = "operator:"
DFX_KEY = "dfxkey:"


def own_key(owner_id: str) -> str:
    return OWN + owner_id


def operator_key(name: str) -> str:
    return OPERATOR + name


def dfx_key(device_id: str) -> str:
    return DFX_KEY + device_id


def access_key(env: Any, session: Any, bound: str | None) -> str | None:
    """The access key of a session's current access (`bound`: the entry of the organization's subscriptions it is
    bound to), None for an access without one (API key, platform key of a platform device)."""
    if session.model_access == "platform":
        return dfx_key(env.device_id) if env.device_kind == "org" else None
    if session.model_access == "subscription":
        return operator_key(bound) if bound is not None else own_key(session.owner_id or "")
    return None


@dataclass
class Limits:
    """The readings of one daemon (module docstring)."""

    readings: dict[str, Reading] = field(default_factory=dict)


def limits_for(context: Any) -> Limits:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Limits):
        return found
    created = Limits()
    setattr(context, ATTRIBUTE, created)
    return created


def note(context: Any, key: str, reading: Reading) -> None:
    """A quota reading of the access `key` (a quota poll): kept for the report, and nothing else - no mark is made
    and none is released (module docstring)."""
    limits_for(context).readings[key] = reading
