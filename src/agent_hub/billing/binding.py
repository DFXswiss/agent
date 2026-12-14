"""The configuration of the running hub for the billing parts that get none (ADR-062, like `agent_hub.usage.binding`).

The outbox handlers, the scheduler and the budget hook receive the transaction and the hub time but not the hub
configuration; billing needs one setting of it, `AGENT_HUB_BILLING_START_CREDIT_USD`, and the switch of the feature
`referral` (ADR-1104, `agent_hub.features`). `bind(config)` keeps both for the process: the job `billing.reconcile`
binds them at start (`at_start`, before the first request) and on every run, the requests of this area and the
operator commands bind them again. Before the first binding the start credit is 0 (the safe side: an org without an
account then counts as exhausted only while billing is active, and the at-start job binds before any request) and the
referral is off (nothing is credited).
"""

from __future__ import annotations

import threading
from decimal import Decimal

from agent_hub.config import HubConfig
from agent_hub.features import REFERRAL

_lock = threading.Lock()
_state: dict[str, Decimal] = {}
_switches: dict[str, bool] = {}


def bind(config: HubConfig) -> None:
    """Keep the start credit and the referral switch of the running hub."""
    with _lock:
        _state["start"] = config.billing_start_credit_usd
        _switches[REFERRAL] = config.features.enabled(REFERRAL)


def unbind() -> None:
    """Forget the bound settings (tests)."""
    with _lock:
        _state.clear()
        _switches.clear()


def start_credit() -> Decimal:
    """`AGENT_HUB_BILLING_START_CREDIT_USD` in USD (0 before the first binding)."""
    return _state.get("start", Decimal(0))


def referral_on() -> bool:
    """The feature `referral` is on in this hub's environment (off before the first binding)."""
    return _switches.get(REFERRAL, False)
