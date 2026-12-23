"""The switches of the kinds of record (docs/platform/pull-request-records.md, "Order of the work"): every kind but
`review` is built behind a switch of its own (`KIND_SWITCHES`, one line of `src/agent_hub/features.json` each), and all
of them start together in the one activation.

One path for every kind (`local_ci`, `closing`, `notice`, `release`, `visual_review`):

- `stored(switches, kind)`: the hub stores records of the kind - `pull_records` and the kind's switch are on.
- `ends(switches, kind)`: the kind's comment ends - `records_decide` and the kind's switch are on, also with
  `pull_records` off; its readers read records only (for `visual_review`: the visual review comment is refused and the
  carry of ADR-1525 reads the records).
- `decides(switches, kind)`: the record alone counts - `stored` and `ends`; the kind's comment is not posted and its
  readers read the record from the hub.
- `level(switches, kind)`: the same as one of `OFF`, `STORE` and `DECIDE`, for a caller that tells the three apart
  (the closing record of the coordinator, the notices of the guard of open pull requests).
- `limits(switches)`: what the device state publishes of them (`agent_hub.operations.device_state`), per kind the flags
  of `LIMITS`: `<kind>_record` (`stored`) and `<kind>_decides` (`decides`), so a runner sends the kind's facts and reads
  its records only while the hub takes them; with a switch off the runner works exactly as before. A kind that names no
  flag there is told apart by the runner from `limits.api` alone, and its hub ignores what it sends while it is off.

A kind of a later step adds its line to `KIND_SWITCHES` (and, when a runner reads its flags, to `LIMITS`) and nothing
else here.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_hub.features import (
    PULL_RECORDS,
    PULL_RECORDS_CLOSING,
    PULL_RECORDS_LOCAL_CI,
    PULL_RECORDS_NOTICE,
    PULL_RECORDS_RELEASE,
    PULL_RECORDS_VISUAL_REVIEW,
    RECORDS_DECIDE,
    Switches,
)

OFF, STORE, DECIDE = "off", "store", "decide"
"""The levels of a kind (`level`)."""
KIND_SWITCHES: Mapping[str, str] = {
    "local_ci": PULL_RECORDS_LOCAL_CI,
    "closing": PULL_RECORDS_CLOSING,
    "notice": PULL_RECORDS_NOTICE,
    "release": PULL_RECORDS_RELEASE,
    "visual_review": PULL_RECORDS_VISUAL_REVIEW,
}
"""The switch of each kind of record built behind one (`review` has none: it follows `pull_records` alone)."""
LIMITS: Mapping[str, tuple[str, ...]] = {"local_ci": ("record", "decides"), "release": ("record",)}
"""The flags of `limits` per kind whose facts or records a runner gates on them (module docstring)."""


def stored(switches: Switches | None, kind: str) -> bool:
    """The hub stores records of `kind`: `pull_records` and the kind's switch are on."""
    if switches is None:
        return False
    return bool(switches.enabled(PULL_RECORDS) and switches.enabled(KIND_SWITCHES[kind]))


def ends(switches: Switches | None, kind: str) -> bool:
    """The comment of `kind` ends: `records_decide` and the kind's switch are on (module docstring)."""
    if switches is None:
        return False
    return bool(switches.enabled(RECORDS_DECIDE) and switches.enabled(KIND_SWITCHES[kind]))


def decides(switches: Switches | None, kind: str) -> bool:
    """The record of `kind` alone counts: `stored` and `ends` (a record that alone counts must be stored)."""
    return stored(switches, kind) and ends(switches, kind)


def level(switches: Switches | None, kind: str) -> str:
    """`OFF`, `STORE` or `DECIDE` of `kind` (module docstring)."""
    if not stored(switches, kind):
        return OFF
    return DECIDE if decides(switches, kind) else STORE


def limits(switches: Switches) -> dict[str, bool]:
    """The flags of every kind the device state publishes in `limits` (module docstring)."""
    found: dict[str, bool] = {}
    for kind, flags in LIMITS.items():
        if "record" in flags:
            found[f"{kind}_record"] = stored(switches, kind)
        if "decides" in flags:
            found[f"{kind}_decides"] = decides(switches, kind)
    return found
