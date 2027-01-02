"""Whether the machine of the Linux-only guest tests is a guest of the platform (ADR-5552, the probe of the bridge).

A guest is a VM of the work image: it has the guest's files (`GUEST_FILES`, `images/files`) and the account of the
orchestrator's agent tool (`ORCHESTRATOR`, `images/provision/install.sh`). The guest test VM of `make
platform-ci-linux` is one when it is a clone of the golden image (`GUEST_CI_GOLDEN`); the same VM from the plain Ubuntu
template and a test VM of the platform are another Linux. A run on another Linux proves the unit's properties on that
kernel and says in its last lines that it did not run on a real guest; with `REQUIRED` set it fails instead.
"""

from __future__ import annotations

import os
import pwd

GUEST_FILES = "/usr/local/lib/agent-guest"
ORCHESTRATOR = "agent-orch"
REQUIRED = "AGENT_BRIDGE_PROBE_REAL_GUEST"
"""Set to 1 by a run that must be one on a real guest (`scripts/guest-ci.sh` with a golden image)."""


def missing() -> list[str]:
    """The parts of a guest this machine lacks, by name; empty on a real guest."""
    found = []
    if not os.path.isdir(GUEST_FILES):
        found.append(GUEST_FILES)
    try:
        pwd.getpwnam(ORCHESTRATOR)
    except KeyError:
        found.append(f"the account {ORCHESTRATOR}")
    return found


def required() -> bool:
    return os.environ.get(REQUIRED, "") == "1"


def verdict() -> str:
    """One line for the end of a run: where the probe ran."""
    lacking = missing()
    if not lacking:
        return "bridge probe: this machine is a guest of the platform (the work image)"
    return (
        "bridge probe: this machine is NOT a guest of the platform (missing: "
        + ", ".join(lacking)
        + "); the probe did not run on a real guest"
    )
