"""The configuration of the running hub for the parts of this area that get none (ADR-031, ADR-030).

The budget hook of the operation registration (`agent_hub.operations.limits.BudgetRequest`) and the outbox handlers
(`agent_hub.outbox.base.ItemContext`) receive the transaction and the hub time, but not the hub configuration. They need
settings of it: `PLATFORM_BUDGET_USD_PER_ORG_DAY` (budget hook), `DEVICE_ONLINE_SECONDS` (which device polls a
quota, `quota` items; the placement of a child as well), `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` (whether a first child may
wait for a device, `agent_hub.operations.placement.task_full`) and `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` (the same
for the waiting first children of its parent's device, `agent_hub.operations.placement.device_full`), the platform
root key (which central executors take the measurement, ADR-538 step P2: `agent_hub.central.store.measuring`) and the
feature switches (which credential kinds make an owner, `agent_hub.usage.polling.subscription_kinds`). `bind(config)`
keeps them for the process: the job
`usage.bind_config` binds them before the app serves its first request (`at_start`, KOR-06; and hourly again), and
every request of this area binds them again (`GET /v1/device/state`, which every runner fetches on connect and at
least every 30 s, and `GET /v1/me/quotas`).

Before the first binding the budget hook fails closed (`budget.check`: `503 unavailable`, never "unlimited"); the
online window is the default and no root key is known (`root_key` None: no central executor is judged, so the
election of before holds).
"""

from __future__ import annotations

import threading
from collections.abc import Collection
from decimal import Decimal
from typing import Any
from uuid import UUID

from agent_hub.central import store as central_store
from agent_hub.config import (
    DEFAULT_DEVICE_ONLINE_SECONDS,
    DEFAULT_SUBAGENT_MAX_DEVICE_WAITING,
    DEFAULT_SUBAGENT_MAX_TASK_LIVE,
    HubConfig,
)
from agent_hub.features import MULTI_AGENT, OFF, Switches

_lock = threading.Lock()
_state: dict[str, Any] = {}


def bind(config: HubConfig) -> None:
    """Keep the settings of the running hub (module docstring)."""
    with _lock:
        _state["limit"] = config.platform_budget_usd_per_org_day
        _state["window"] = config.device_online_seconds
        _state["root"] = config.platform_root_key
        _state["features"] = config.features
        _state["task_live"] = config.subagent_limits.max_task_live
        _state["device_waiting"] = config.subagent_limits.max_device_waiting


def unbind() -> None:
    """Forget the bound settings (tests)."""
    with _lock:
        _state.clear()


def bound() -> bool:
    """True once `bind` ran in this process."""
    return "limit" in _state


def budget_limit() -> Decimal | None:
    """`PLATFORM_BUDGET_USD_PER_ORG_DAY` in USD; None when unlimited or not bound yet."""
    limit: Decimal | None = _state.get("limit")
    return limit


def online_window() -> int:
    """`DEVICE_ONLINE_SECONDS` (the default before the first binding)."""
    window: int = _state.get("window", DEFAULT_DEVICE_ONLINE_SECONDS)
    return window


def task_live_max() -> int:
    """`AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` (`agent_hub.operations.placement.task_full`; the default before the first
    binding)."""
    bound: int = _state.get("task_live", DEFAULT_SUBAGENT_MAX_TASK_LIVE)
    return bound


def device_waiting_max() -> int:
    """`AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` (`agent_hub.operations.placement.device_full`; the default before the
    first binding)."""
    bound: int = _state.get("device_waiting", DEFAULT_SUBAGENT_MAX_DEVICE_WAITING)
    return bound


def root_key() -> bytes | None:
    """The platform root key of the running hub; None before the first binding."""
    root: bytes | None = _state.get("root")
    return root


def features() -> Switches:
    """The feature switches of the running hub (`agent_hub.features`); every feature off before the first binding, so
    a `quota` item of an owner of the second program's login alone is refused until the switches are known."""
    found: Switches = _state.get("features", OFF)
    return found


def family_ignored(family: str | None) -> bool:
    """A `quota` item of the second program's login (`family`) is ignored while `multi_agent` is off in the bound
    switches (condition 3 of the owner decision of 2026-12-14): the one predicate of the usage area's handler
    (`agent_hub.usage.outbox.handle_quota`, nothing stored) and of the models area's (`agent_hub.models.outbox.
    quota_read`, no limit ended and no decision left), so the two cannot drift apart."""
    return family is not None and not features().enabled(MULTI_AGENT)


def family_refused(family: str | None, device: UUID, central: Collection[UUID]) -> bool:
    """A `quota` item of the second program's login (`family`) from a device that is no central executor taking the
    measurement (`central`, `agent_hub.central.store.measuring`) is refused like a device that does not poll the owner
    (`403 forbidden`): only a central executor reads that login's quota, never a device that provides VMs (rule E-62;
    decision of 2026-12-22, variant B, ADR-1027). Without a central executor no device reads it. The one predicate of
    the usage area's handler (`agent_hub.usage.outbox.handle_quota`, nothing stored) and of the models area's
    (`agent_hub.models.outbox.quota_read`, no limit ended and no decision left), so the two cannot drift apart."""
    return family is not None and device not in central


def measuring(item: Any) -> list[UUID]:
    """The central executors that take the measurement for one outbox item (`agent_hub.central.store.measuring` under
    the bound root key), read once per item: the first handler of the item's chain reads them and keeps them on the
    item context (`agent_hub.outbox.base.ItemContext.measuring`), every later one takes that list (rule E-87: the usage
    area's `handle_quota` and the models area's `quota_read` judge `family_refused` with the same list, read once)."""
    found: list[UUID] | None = getattr(item, "measuring", None)
    if found is None:
        found = central_store.measuring(item.connection, root_key())
        item.measuring = found
    return found
