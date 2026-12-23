"""The flags of the kinds of record the hub publishes in its device state (docs/platform/pull-request-records.md, "Order
of the work"; hub side `agent_hub.records.kinds`).

Every kind of record but `review` is built behind a switch of its own. The hub publishes per kind `limits.<kind>_record`
(it stores records of the kind) and `limits.<kind>_decides` (the record alone counts); this device follows them and
decides nothing about the switches:

- `stored(desired, kind)`: the device names the kind's facts in a registration only while `<kind>_record` is exactly
  true (`agent_runner.operations.local_ci_record.hub_takes`).
- `decides(desired, kind)`: `<kind>_decides` is exactly true. `take(desired)` keeps it from every device state the
  runner fetches (`agent_runner.reconcile.state.fetch_state`), and `held(kind)` gives the newest one to the guard's code
  of the gates, which reads the kind's records from the hub only while it is true (`agent_runner.github.a38_local_ci`).

Absent (an older hub), false or any other value: the flag is off and the device works exactly as before. A kind of a
later step adds its name to `KINDS` and nothing else here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

KINDS = ("local_ci",)
"""The kinds of record built behind a switch of their own (`agent_hub.records.kinds.KIND_SWITCHES`)."""

_HELD: dict[str, bool] = {}
"""`<kind>_decides` of the newest device state (`take`): off before the first one, as after a restart."""


def _flag(desired: Mapping[str, Any] | None, name: str) -> bool:
    """`limits.<name>` of the device state `desired` is exactly true."""
    found = desired.get("limits") if isinstance(desired, Mapping) else None
    return isinstance(found, Mapping) and found.get(name) is True


def stored(desired: Mapping[str, Any] | None, kind: str) -> bool:
    """The hub stores records of `kind`: `limits.<kind>_record` is exactly true."""
    return _flag(desired, f"{kind}_record")


def decides(desired: Mapping[str, Any] | None, kind: str) -> bool:
    """The record of `kind` alone counts: `limits.<kind>_decides` is exactly true."""
    return _flag(desired, f"{kind}_decides")


def take(desired: Mapping[str, Any] | None) -> None:
    """Keep `<kind>_decides` of every kind from the device state `desired` (None: no state, nothing changes)."""
    if desired is not None:
        for kind in KINDS:
            _HELD[kind] = decides(desired, kind)


def held(kind: str) -> bool:
    """`<kind>_decides` of the newest device state (`take`); false before the first one."""
    return _HELD.get(kind, False)
