"""The golden of an own device only on demand (rule of HOT-50: when something needs a VM, one is made; ADR-074,
ADR-308; 05-runner.md section 3.2).

An own device (kind `org`) builds no golden and keeps no warm VM as long as nobody starts a VM session there: its
owner may only want local sessions (tmux, ADR-308), which need neither - a Mac of 32 GB kept a pool VM of 8 GiB and a
golden of 20 GiB for nothing. A platform device keeps building at once (`maintain`) and keeps its pool (ADR-009
addendum).

- The demand is the marker `<runner home>/golden-wanted` (0600, `vm.demand`). The runner writes it when a session needs
  a new VM and no golden is ready (`OnDemand.want`, from `VmManager.ensure_vm`): the session fails `capacity_exhausted`
  `golden` as before - the hub places the next attempt, here once the golden is ready or on another device - and the
  build starts at once (`agent-runner image build`, one at a time, `build`). The maintenance run
  (`install.root.maintain`) builds and renews the golden of an own device only while the marker exists; without it it
  publishes the golden state `on_demand`.
- Heartbeat (`VmManager.report`): an own device without a golden and without demand reports its real room, so the hub
  may place a VM session on it - that placement is the demand; while the demand waits for the build it reports no room,
  as every device without a golden (KOR-67).
- Pool: it fills only from a ready golden (`VmManager.refill`), so an own device keeps a warm VM only after its first VM
  session; without a golden it logs nothing (a platform device logs `vm.pool_no_golden`).
- Clean-up after the update (`OnDemand.clean_pass`, task `vm-pool`): an own device without the marker on which no VM
  session ever ran (no row of `runner.session`, no workgroup VM) deletes its pool VMs and its goldens - instances, rows
  and build records - and logs `vm.on_demand_removed {vms, goldens}`; one where a VM session ran gets the marker, so it
  keeps its golden. Nothing is removed while a release runs (`golden.BUILD_LOCK`, a `building` row), and a golden's
  row goes only while no VM names it (checked in the same statement), before its instance.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_runner.vm import records
from agent_runner.vm.demand import mark, wanted
from agent_runner.vm.golden import BUILD_LOCK
from agent_runner.vm.lima import SHARED_PREFIX, LimaError

if TYPE_CHECKING:
    from agent_runner.vm.pool import VmEnv


def _no_build() -> Any:
    return None


@dataclass
class OnDemand:
    """The on-demand golden of one own device's VM manager (module docstring)."""

    env: VmEnv
    home: Path
    build: Callable[[], Any] = _no_build
    """Start `agent-runner image build` in the background; returns a handle with `poll()` (None while it runs)."""
    running: Any = field(default=None, repr=False)

    def is_wanted(self) -> bool:
        return wanted(self.home)

    async def want(self) -> None:
        """A session needs a new VM and no golden is ready: write the demand and start the build (once at a time)."""
        if mark(self.home):
            self.env.log("vm.golden_wanted", {})
        if self.running is not None and self.running.poll() is None:
            return
        self.running = await asyncio.to_thread(self.build)

    async def clean_pass(self) -> dict[str, int]:
        """Remove the pool VMs and goldens of an own device nobody asked for (module docstring); what was removed."""
        env = self.env
        if self.is_wanted():
            return {}
        async with env.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT (SELECT count(*) FROM runner.session), (SELECT count(*) FROM runner.vm"
                " WHERE state <> 'deleted' AND wg_id IS NOT NULL)"
            )
            row = await cursor.fetchone()
        sessions, vms = (0, 0) if row is None else (int(row[0]), int(row[1]))
        if sessions or vms:
            mark(self.home)  # a VM session ran here: its golden is wanted from now on
            env.log("vm.golden_wanted", {"reason": "used"})
            return {}
        goldens = await self._goldens()
        if goldens is None:
            return {}
        removed_vms = 0
        for vm in await records.live(env.db, "pool"):
            if await env.delete(vm, expect=("pool",)) is not None:
                removed_vms += 1
        removed_goldens = 0
        for version, name in goldens:
            if await self._remove(version, name):
                removed_goldens += 1
        if removed_vms or removed_goldens:
            env.log("vm.on_demand_removed", {"vms": removed_vms, "goldens": removed_goldens})
        return {"vms": removed_vms, "goldens": removed_goldens}

    async def _goldens(self) -> list[tuple[str, str]] | None:
        """`(version, lima_name)` of every golden; None while a release runs (the build lock, a `building` row)."""
        async with self.env.db.connection() as conn:
            cursor = await conn.execute("SELECT pg_try_advisory_lock(%s)", (BUILD_LOCK,))
            locked = await cursor.fetchone()
            if locked is None or not locked[0]:
                return None
            await conn.execute("SELECT pg_advisory_unlock(%s)", (BUILD_LOCK,))
            rows = await (await conn.execute("SELECT version, lima_name, state FROM runner.golden")).fetchall()
        if any(state == "building" for _version, _name, state in rows):
            return None
        return [(str(version), str(name)) for version, name, _state in rows]

    async def _remove(self, version: str, name: str) -> bool:
        """The row first - only while no VM names the golden, in the same statement - then its instance and record;
        an instance Lima cannot delete is logged (`vm.golden_remove_failed`, the row is gone: the reconciliation of
        unknown instances does not touch goldens, the next build makes a new one)."""
        env = self.env
        async with env.db.connection() as conn:
            cursor = await conn.execute(
                "DELETE FROM runner.golden g WHERE g.version = %s AND NOT EXISTS (SELECT 1 FROM runner.vm v"
                " WHERE v.golden_version = g.version AND v.state <> 'deleted') RETURNING g.version",
                (version,),
            )
            gone = await cursor.fetchone()
        if gone is None:
            return False
        try:
            if env.lima.owns(name) and not name.startswith(SHARED_PREFIX):
                await env.destroy(name)
        except LimaError as exc:
            env.log("vm.golden_remove_failed", {"version": version, "code": exc.code})
        if env.golden_records is not None:
            with contextlib.suppress(OSError):
                (env.golden_records / f"{version}.json").unlink(missing_ok=True)
        env.log("vm.golden_removed", {"version": version, "lima_name": name})
        return True
