"""The access keys of this device (KOR-50, ADR-081 section 2; KONZEPT E-73, ADR-818 sections 6 and 10).

**This device keeps no limit.** Until ADR-818 it marked a subscription access used up, blocked, deferred or not
covering a model, kept those marks in the table `runner.access_limit` and decided with them where a session runs. The
hub keeps the limits now (`hub.access_limit`, `agent_hub.models.limits`): the runner reports what its gateway observed
(`model.orders.observed`) and what its quota polls read (`quota.subscription`), and marks nothing. The table
`runner.access_limit` is neither read nor written any more; its rows stay where they are until the tables of the runner
are stripped (ADR-538 section 6).

What is left here is naming: an **access key** names one access of this device: `own:<owner_id>` (the owner's own
Claude subscription), `operator:<entry>` (a further subscription `sub-<record ID>` of the organization's pool) and
`dfxkey:<device_id>` (the limited DFX key of an org device, ADR-081 section 7); `access_key(env, session, bound)` is the
key of a session's current access, None for one that has none (an API key, the platform key of a platform device).

`PROBE_S` is the time after which a release this device does not know is tried again (`model.retry`: the continuation
of a turn a rate limit ended).
"""

from __future__ import annotations

from typing import Any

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
