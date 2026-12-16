"""The occupancy of a device: the automatic work it runs or has been given (ADR-1452, KONZEPT E-71 as changed on
2026-12-16).

The owner's objective: all work running on Agent is distributed symmetrically across all eligible runners. The hub
therefore counts, for every candidate device at the moment of a placement, its **work units** across every
organization and workgroup (a device serves several of them, ADR-471), read from the database in the placing
transaction (`counts`):

- every session placed on the device in a state that takes a place (`OCCUPYING`: `requested` with a device - a
  session placed and not yet started, the *reserved* work - up to `stopping`; a child is a session like any other);
- every central image build placed on the device that has not ended (`BUILD_STATES`, its newest row,
  `agent_hub.centralbuilds`);
- every run handed to the device that has not ended (`hub.ci_handover`, `booked` or `running`; none is handed since
  the ADR-631 addendum of 2026-12-12, so this counts only rows of before).

Work VMs, test runs and the CI VMs of a session start on the session's device (ADR-059 decision 11, a required
affinity): they are part of their session's unit and never placed by the hub on their own, so they count through it.

**Reserved work and herding.** A placement and the write of its device happen in one transaction; `counts` takes the
transaction lock `LOCK` first (`pg_advisory_xact_lock`), so a second placement waits until the first one committed and
then counts it. Requests that arrive together between two heartbeats are therefore counted one after the other and
never all land on the same device (the burst of ADR-819 section 7 is gone). The lock is taken after the row locks of
the work being placed (task, session) and the paths write after it only rows they already hold or create.

**Completions and changing eligibility** need no bookkeeping of their own: a session that ended (`stopped`, `failed`,
`suspended`) leaves `OCCUPYING`, a build that ended leaves `BUILD_STATES`, and a device that is not eligible is no
candidate; every placement counts anew from the database.

**Weight** (`weights`): devices of different size take work in proportion to their CPU cores (`cpus` of the reported
capacity) - but only when every device of the decision reports them; otherwise every device weighs 1, so a device that
does not report its cores never weighs as much as 36 others. Equal devices weigh the same, so equal work differs by at
most one between them.

**Ties** (`spread`): among devices with the same occupancy after the placement (and the same load score) the hub takes
the device with the smallest rendezvous hash of the work's key, the decision's round (the total occupancy of the
eligible devices) and the device ID - deterministic for the same inputs, and without a fixed bias towards any device
ID: the round changes with every placement, so equal devices take turns.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]

LOCK = 1452_0001
"""The transaction lock of every automatic placement (`counts`)."""
OCCUPYING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "working",
    "idle",
    "resuming",
    "stopping",
)
"""Session states that take a place on their device (`agent_hub.scheduler.load.OCCUPYING`, the same list)."""
BUILD_STATES = ("building", "upload")
"""The states of a central build that runs on its device (`agent_hub.centralbuilds.loop`)."""
HANDED_STATES = ("booked", "running")
"""The states of a handed run that has not ended (`hub.ci_handover`)."""

COUNTS = (
    "SELECT d.id::text,"
    " (SELECT count(*) FROM hub.session s WHERE s.device_id = d.id AND s.state = ANY(%(occupying)s))"
    " + (SELECT count(*) FROM hub.central_build b WHERE b.device_id = d.id AND b.state = ANY(%(builds)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.central_build n WHERE n.id = b.id AND n.seq > b.seq))"
    " + (SELECT count(*) FROM hub.ci_handover h WHERE h.target_id = d.id AND h.state = ANY(%(handed)s))"
    " FROM unnest(%(devices)s::uuid[]) AS d(id)"
)
"""One row per device: its work units (module docstring). The sessions are read through `session_device_live`, the
handed runs through `ci_handover_target`, the newest row of a build through the primary key."""


def lock(connection: Connection) -> None:
    """Take the transaction lock of the placements (module docstring); a second call in the same transaction waits
    for nothing."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))


def counts(connection: Connection, device_ids: Sequence[str], *, locked: bool = True) -> dict[str, int]:
    """The work units of each device (module docstring), after the placement lock unless `locked` is false (a read
    that places nothing)."""
    if not device_ids:
        return {}
    if locked:
        lock(connection)
    rows = connection.execute(
        COUNTS,
        {
            "occupying": list(OCCUPYING),
            "builds": list(BUILD_STATES),
            "handed": list(HANDED_STATES),
            "devices": list(device_ids),
        },
    ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


def cores(capacity: object) -> int:
    """The CPU cores a device reports (`cpus` of its stored capacity); 0 when it reports none or the capacity is
    malformed."""
    if not isinstance(capacity, Mapping):
        return 0
    value = capacity.get("cpus")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 0
    return value


def weights(reported: Mapping[str, int]) -> dict[str, int]:
    """The weight of every device of one decision (module docstring): its cores when every device reports them, else
    1 for each."""
    if reported and all(value > 0 for value in reported.values()):
        return dict(reported)
    return {device: 1 for device in reported}


def after(occupancy: int, weight: int) -> Fraction:
    """The share of the device once it takes the work: its work units plus the new one, per weight. The smallest
    share takes the work, so equal devices stay within one unit of each other."""
    return Fraction(occupancy + 1, max(weight, 1))


def spread(work: str, round_: int, device_id: str) -> int:
    """The rendezvous hash of the work's key, the decision's round and a device (module docstring): the tie key,
    smaller first."""
    digest = hashlib.sha256(f"{work}\x1f{round_}\x1f{device_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def text(rows: Iterable[tuple[str, int, int]]) -> str:
    """`occupied=<device>:<units>/<weight>,...` of the placement log, in the order of the decision (`-` for none)."""
    return f"occupied={','.join(f'{device}:{units}/{weight}' for device, units, weight in rows) or '-'}"
