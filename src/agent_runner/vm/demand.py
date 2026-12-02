"""The demand for a golden on an own device (`vm.on_demand`): the marker `<runner home>/golden-wanted`. Standard
library only - the root helper (`install.root.maintain`) reads it, too."""

from __future__ import annotations

import os
from pathlib import Path

MARKER = "golden-wanted"
ON_DEMAND = "on_demand"
"""The golden state `maintain` publishes for an own device without demand (`agent_platform.ownmac.readiness`)."""


def marker(home: Path) -> Path:
    return home / MARKER


def wanted(home: Path) -> bool:
    """True when a VM session asked for a golden on this device (or one ran there)."""
    return marker(home).is_file()


def mark(home: Path) -> bool:
    """Write the marker (0600, never through a link); False when it exists already."""
    try:
        descriptor = os.open(marker(home), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return False
    os.close(descriptor)
    return True
