"""The guest stand of the VMs (HOT-38): the oldest guest this runner supports, the VMs below it, and the figures of
`agent-runner status` and `doctor` (VMs per stand, disk of the golden images).

**Minimum.** The runner adapts what it sends to older guests down to `MIN_GUEST`, the stand of ADR-088 (0.3.0,
`subagents.guest_features.CURRENT`); nothing older is adapted to, and from that stand on every guest has the context
export of KOR-33 (guest 0.2.0 exists with and without it, HOT-24). A guest below it does not understand the current
runner: after release 37 a VM on golden 0.2.0 logged `speaker_unsupported`, refused `server/discover`, could not export
a context (`not_found`, outcome `impossible`), and a session started there never answered. Such a VM is
**unsupported** - but only while the newest `ready` golden reaches the minimum: on a device whose golden is not rebuilt
yet no VM could do better, and nothing changes (`Stand.enforced`). The guest version of a VM is the one of its golden
record (`runner.vm.golden_version` -> `runner.golden.guest_version`); a VM whose golden the store does not know, or a
version that does not read as `major.minor.patch`, counts as below the minimum (`guest_features.knows`).

Consequences: `VmManager.ensure_vm` never starts or resumes a session on an unsupported VM (the session gets a current
VM instead), and the switch to the newest golden may replace such a VM without the state its guest cannot export
(`vm.golden_switch`, `GoldenSwitch.outgrown`).

**Figures** (`golden_uses`, read by `status` and `doctor` from the store and the Lima home without a `limactl` call):
per golden version named by a golden row or by a VM that is not `deleted` - its guest version, state, number of VMs,
whether its guest is supported, and the space its instance takes on disk (`allocated_bytes`: the allocated blocks of
the instance directory, so the sparse disk images count with what they really use; None when the directory cannot be
read). `unused` are the goldens the clean-up removes (`vm.golden_cleanup`): neither the current nor the previous one,
not `building` and named by no VM.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner.subagents import guest_features
from agent_runner.vm.lima import SHARED_PREFIX

MIN_GUEST = guest_features.CURRENT
"""The oldest guest version this runner supports (module docstring)."""
MIN_GUEST_TEXT = ".".join(str(part) for part in MIN_GUEST)
BLOCK_BYTES = 512
"""`st_blocks` counts 512-byte units (POSIX)."""

_GOLDENS = "SELECT version, guest_version, state, lima_name, built_at FROM runner.golden"
_READY = "SELECT version FROM runner.golden WHERE state = 'ready' ORDER BY built_at DESC, version DESC LIMIT 1"
_VMS = "SELECT golden_version, count(*) AS n FROM runner.vm WHERE state <> 'deleted' GROUP BY golden_version"


def below(guest_version: str | None) -> bool:
    """Whether `guest_version` is below the minimum (also when it is unknown or unreadable)."""
    return not guest_features.knows(guest_version, MIN_GUEST)


MIN_CHANGES = frozenset({"ADR-538-P3-relay"})
"""The guest changes the minimum stand requires besides `MIN_GUEST` (ADR-538 section 4, step P3): a guest with a boot
key that opens the session grant of the central model relay. A VM of an older golden keeps the former provisioning
until it is replaced (`vm replace` as it becomes idle) - but only on a device whose newest ready golden has them."""


@dataclass(frozen=True)
class Stand:
    """The guest versions and changes of the goldens of the store and the newest `ready` golden."""

    guests: Mapping[str, str]
    """Golden version -> guest version."""
    ready: str | None
    changes: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """Golden version -> the guest changes of its guest (`runner.golden.guest_changes`)."""

    def guest(self, golden_version: str) -> str | None:
        return self.guests.get(golden_version)

    def _below(self, golden_version: str) -> bool:
        return below(self.guest(golden_version)) or not MIN_CHANGES <= self.changes.get(golden_version, frozenset())

    @property
    def enforced(self) -> bool:
        """The newest ready golden reaches the minimum: a VM below it can be replaced by a supported one."""
        return self.ready is not None and not self._below(self.ready)

    def unsupported(self, golden_version: str) -> bool:
        """A VM of `golden_version` runs a guest below the minimum while a supported golden is ready."""
        return self.enforced and self._below(golden_version)


async def load(db: Any) -> Stand:
    """The stand of the store (`db`: the daemon's pool)."""
    async with db.connection() as conn:
        cursor = await conn.execute("SELECT version, guest_version, guest_changes FROM runner.golden")
        rows = await cursor.fetchall()
        cursor = await conn.execute(_READY)
        row = await cursor.fetchone()
    guests = {str(version): str(guest) for version, guest, _changes in rows}
    changes = {str(version): frozenset(str(name) for name in found or ()) for version, _guest, found in rows}
    return Stand(guests=guests, ready=None if row is None else str(row[0]), changes=changes)


# -- figures (status, doctor) --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GoldenUse:
    """One golden version of the device (module docstring)."""

    version: str
    guest_version: str | None
    state: str
    """The row's state; `unknown` for a version only a VM names."""
    vms: int
    supported: bool
    current: bool
    previous: bool
    bytes: int | None
    """Space of its instance on disk; None when unknown (no own instance, or unreadable)."""

    @property
    def unused(self) -> bool:
        """What the clean-up removes: no VM, not current or previous, not being built, a row of the store."""
        return self.vms == 0 and not self.current and not self.previous and self.state not in ("building", "unknown")

    @property
    def role(self) -> str:
        """`current`, `previous`, `unused` (removed by the clean-up) or `kept` (in use, being built, or no row)."""
        if self.current:
            return "current"
        if self.previous:
            return "previous"
        return "unused" if self.unused else "kept"


def allocated_bytes(path: Path) -> int | None:
    """The allocated size of everything below `path` (links not followed); None when `path` is no directory or a part
    of it cannot be read."""
    if not path.is_dir() or path.is_symlink():
        return None
    total = 0
    try:
        for directory, dirnames, filenames in os.walk(path, onerror=_raise):
            for name in [*dirnames, *filenames]:
                total += os.lstat(os.path.join(directory, name)).st_blocks * BLOCK_BYTES
    except OSError:
        return None
    return total


def _raise(error: OSError) -> None:
    raise error


def newest_first(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Golden rows newest first by `built_at`, then version (rows without `built_at` count as oldest)."""
    return sorted(
        rows, key=lambda row: (row["built_at"] is not None, row["built_at"] or 0, row["version"]), reverse=True
    )


def previous_of(rows: Sequence[Mapping[str, Any]], current: str | None) -> str | None:
    """The previous golden: the newest row that is neither the current one nor being built."""
    candidates = [row for row in newest_first(rows) if row["version"] != current and row["state"] != "building"]
    return str(candidates[0]["version"]) if candidates else None


def golden_uses(conn: Any, lima_home: Path) -> list[GoldenUse]:
    """The figures of every golden version (module docstring), current first, then newest first; `conn` is a
    synchronous psycopg connection."""
    rows = [
        {"version": str(r[0]), "guest_version": str(r[1]), "state": str(r[2]), "lima_name": str(r[3]), "built_at": r[4]}
        for r in conn.execute(_GOLDENS).fetchall()
    ]
    ready = conn.execute(_READY).fetchone()
    current = None if ready is None else str(ready[0])
    vms = {str(version): int(count) for version, count in conn.execute(_VMS).fetchall()}
    guests = {row["version"]: row["guest_version"] for row in rows}
    previous = previous_of(rows, current)

    def use(version: str, state: str, size: int | None) -> GoldenUse:
        return GoldenUse(
            version=version,
            guest_version=guests.get(version),
            state=state,
            vms=vms.get(version, 0),
            supported=not below(guests.get(version)),
            current=version == current,
            previous=version == previous,
            bytes=size,
        )

    found: list[GoldenUse] = []
    for row in rows:
        name = row["lima_name"]
        size = None if name.startswith(SHARED_PREFIX) else allocated_bytes(lima_home / name)
        found.append(use(row["version"], row["state"], size))
    found.extend(use(version, "unknown", None) for version in sorted(set(vms) - set(guests)))
    order = {row["version"]: index for index, row in enumerate(newest_first(rows))}
    found.sort(key=lambda item: (not item.current, order.get(item.version, len(order))))
    return found
