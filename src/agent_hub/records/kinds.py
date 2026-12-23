"""The switches of the kinds of record (docs/platform/pull-request-records.md, "Order of the work"): every kind but
`review` is built behind a switch of its own (`KIND_SWITCHES`, one line of `src/agent_hub/features.json` each), and all
of them start together in the one activation.

One path for every kind:

- `stored(switches, kind)`: the hub stores records of the kind - `pull_records` and the kind's switch are on.
- `decides(switches, kind)`: the record alone counts - `records_decide` is on as well; the kind's comment is not posted
  and its readers read the record from the hub.
- `limits(switches)`: what the device state publishes of them (`agent_hub.operations.device_state`), per kind
  `<kind>_record` (`stored`) and `<kind>_decides` (`decides`), so a runner sends the kind's facts and reads its records
  only while the hub takes them; with a switch off the runner works exactly as before.

A kind of a later step adds its line to `KIND_SWITCHES` and nothing else here.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_hub.features import PULL_RECORDS, PULL_RECORDS_LOCAL_CI, RECORDS_DECIDE, Switches

KIND_SWITCHES: Mapping[str, str] = {"local_ci": PULL_RECORDS_LOCAL_CI}
"""The switch of each kind of record built behind one (`review` has none: it follows `pull_records` alone)."""


def stored(switches: Switches, kind: str) -> bool:
    """The hub stores records of `kind`: `pull_records` and the kind's switch are on."""
    return bool(switches.enabled(PULL_RECORDS) and switches.enabled(KIND_SWITCHES[kind]))


def decides(switches: Switches, kind: str) -> bool:
    """The record of `kind` alone counts: `stored` and `records_decide` is on."""
    return stored(switches, kind) and bool(switches.enabled(RECORDS_DECIDE))


def limits(switches: Switches) -> dict[str, bool]:
    """The flags of every kind the device state publishes in `limits` (module docstring)."""
    found: dict[str, bool] = {}
    for kind in KIND_SWITCHES:
        found[f"{kind}_record"] = stored(switches, kind)
        found[f"{kind}_decides"] = decides(switches, kind)
    return found
