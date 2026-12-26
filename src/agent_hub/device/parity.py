"""Whether the runner devices of the platform announce the same features (rule E-78: they are plain, interchangeable VM
hosts, and none has a role, task or right another one does not have).

What a runner announces (`agent_hub.device.features`) is what the hub may order it to do, so a feature only some devices
announce ties the work that needs it to them: such a device cannot be replaced by any other. This module compares the
announcements and names every difference; it chooses, places and refuses nothing.

**Compared** are the active devices of the kind `platform` that connected at least once (a device that never did has
announced nothing). A device of an organization keeps functions of its own until D-538-1 (A25 point 3), and the central
executor's host is no runner device (ADR-538 section 1): the caller leaves that host out.

**The common features** are those more than half of the compared devices announce. A device differs by each feature it
announces that is not common (`extra`) and by each common one it does not announce (`missing`). So no device differs
exactly when all of them announce the same: a feature some announce and others do not is either common, and then missing
on the others, or not common, and then extra where it is announced."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping

COMPARED_KIND = "platform"
"""The kind of the devices E-78 calls interchangeable (`hub.device.kind`)."""
COMPARED_STATE = "active"
"""The state of a device that takes work: one that is not certified takes none, whatever it announces."""


def compared(kind: str, state: str, announced: Collection[str]) -> bool:
    """Whether a runner device takes part in the comparison (module docstring)."""
    return kind == COMPARED_KIND and state == COMPARED_STATE and bool(announced)


def differences(announced: Mapping[str, Collection[str]]) -> dict[str, dict[str, list[str]]]:
    """Device ID -> `{extra, missing}`, each sorted, for every device of `announced` (device ID -> its features) that
    differs from the common features; empty exactly when every device announces the same."""
    kinds = {device: frozenset(features) for device, features in announced.items()}
    counts: Counter[str] = Counter()
    distinct = Counter(kinds.values())  # most devices announce the same, so each announcement is compared once
    for features, devices in distinct.items():
        counts.update(dict.fromkeys(features, devices))
    common = {feature for feature, count in counts.items() if 2 * count > len(kinds)}
    found = {
        features: {"extra": sorted(features - common), "missing": sorted(common - features)}
        for features in distinct
        if features != common
    }
    return {device: found[features] for device, features in kinds.items() if features in found}
