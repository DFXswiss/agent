"""Removal of the workspaces of ended and moved sessions on the workgroup VMs (ADR-541, 05-runner.md section 6.3).

The guest keeps the sandbox of an ended session (`/srv/sessions/<id>`: workspace, home, transcript) 7 days, and that
of a `suspended` session for good - also after the session moved to another VM and continues there from its
checkpoint. On 2026-12-03 that filled the 20 GiB disks of two VMs of the DFX workgroup: about 280 directories, 193
of sessions that had ended more than 2 hours before (166 subagents, 27 main sessions with a complete checkpoint), and
directories of sessions that had moved away; every new session on those VMs failed with `sandbox_failed`. The guest
cannot tell which of them still matter: the runner can.

`WorkspacePass.run_pass()` (task `vm-idle`, every `INTERVAL_S`) goes through every running workgroup VM whose guest
knows the control action `remove` (the guest change `ADR-541`, `guest_features`; a VM of an older golden keeps the
guest's retention and is passed over) and asks its guest to remove the sandboxes of

1. the sessions that **ended on it** (`stopped`, `failed`) at least `GRACE_S` and at most `RETENTION_S` ago (older
   ones the guest's own retention removed already), and
2. the sessions its guest reports `suspended` (`GET /v1/metrics`) whose row names **another VM** - they moved and
   continue there - or that ended meanwhile.

It never removes the sandbox of a session the runner does not know, of a session that lives on this VM (working,
idle, suspended here: its row names this VM and it has not ended), nor that of a main session whose newest checkpoint
is not complete (`Retire.checkpoints`, the rule of the golden switch, ADR-093: due, dropped, missing, incomplete or
impossible) - its workspace may be the only copy; a later pass looks again. A subagent has no checkpoint (ADR-072):
once it ended or moved its workspace is read by nobody again, and its result went to its parent. The guest refuses
every session whose agent runs (`state_conflict`), so a session that started again meanwhile keeps its sandbox.

At most `BATCH` sandboxes per VM and pass. A removal the guest refused for another reason, or a guest that cannot be
reached, ends the VM's turn; the next pass tries again. A sandbox removed (or already gone, `not_found`) is not asked
for again by this daemon. Each VM with something to do logs one line:
`runner.vm.workspaces vm_id= removed= failed= kept= [held=<reason>:<count>,...] [more=]`.

A VM whose disk stays short after this - resting sessions without a complete checkpoint, or a disk filled outside
`/srv/sessions` - takes no new session (`vm.room`), is reported (`runner.alert vm_disk_low`, `agent-runner-vm-disk-low`)
and is replaced once it stopped and its sessions may move (`vm.lifecycle`).
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import TYPE_CHECKING

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.subagents import guest_features
from agent_runner.vm import records, room
from agent_runner.vm.records import SessionAt, VmRow

if TYPE_CHECKING:
    from agent_runner.vm.lifecycle import VmManager

INTERVAL_S = 600.0
GRACE_S = 3600.0
"""An ended session keeps its sandbox at least this long: its final checkpoint is taken in the meantime (a due one
holds it anyway), and a failure can still be looked at; a disk fills in hours, not minutes."""
RETENTION_S = 7 * 24 * 3600.0
"""The guest removes the sandboxes of sessions that ended this long ago itself (`agent_guest.sessions`)."""
BATCH = 200
ENDED = frozenset({"stopped", "failed"})
REMOVE = guest_features.Change("ADR-541")
"""The guest change that knows the control action `remove`."""


class WorkspacePass:
    def __init__(self, manager: VmManager) -> None:
        self.manager = manager
        self.done: dict[str, set[str]] = {}
        """Per VM the sessions whose sandbox is gone (not asked for again)."""

    async def run_pass(self) -> int:
        """Remove the sandboxes the module docstring names on every running workgroup VM; the number removed."""
        env = self.manager.env
        rows = [row for row in await records.live(env.db, "running") if row.wg_id is not None]
        self.done = {vm_id: found for vm_id, found in self.done.items() if vm_id in {row.id for row in rows}}
        removed = 0
        for row in rows:
            if await guest_features.current_guest(env.db, row.id, REMOVE):
                removed += await self._vm(row)
        return removed

    async def _candidates(self, row: VmRow) -> list[SessionAt]:
        """The ended and moved sessions of the VM (module docstring, points 1 and 2), not yet removed."""
        env = self.manager.env
        now = env.now()
        ended = await records.ended_on(
            env.db, row.id, after=now - timedelta(seconds=RETENTION_S), before=now - timedelta(seconds=GRACE_S)
        )
        metrics = await room.measure(env.client, row)
        resting = [] if metrics is None else [item.session_id for item in metrics.sessions if item.state == "suspended"]
        known = await records.sessions_at(env.db, resting)
        moved = [
            known[session_id]
            for session_id in resting
            if session_id in known and (known[session_id].vm_id != row.id or known[session_id].state in ENDED)
        ]
        found = {session.id: session for session in [*ended, *moved]}
        done = self.done.setdefault(row.id, set())
        done &= set(found)  # forget what left the window
        return [session for session_id, session in found.items() if session_id not in done]

    async def _vm(self, row: VmRow) -> int:
        candidates = await self._candidates(row)
        if not candidates:
            return 0
        mains = [session.id for session in candidates if session.depth == 0]
        holds = await self.manager.retire.checkpoints(row, mains) if mains else {}
        held = Counter(reason for reason in holds.values() if reason is not None)
        wanted = [session.id for session in candidates if holds.get(session.id) is None]
        removed, failed = await self._remove(row, wanted[:BATCH])
        fields: dict[str, str | int] = {"vm_id": row.id, "removed": removed, "failed": failed, "kept": held.total()}
        if held:
            fields["held"] = ",".join(f"{reason}:{count}" for reason, count in sorted(held.items()))
        if len(wanted) > BATCH:
            fields["more"] = len(wanted) - BATCH
        self.manager.env.log("vm.workspaces", fields)
        return removed

    async def _remove(self, row: VmRow, session_ids: list[str]) -> tuple[int, int]:
        """`(removed, failed)`: ask the guest to remove each sandbox; the first failure ends the VM's turn."""
        if not session_ids:
            return 0, 0
        try:
            client = await self.manager.env.client(row)
        except RunnerError:
            return 0, 1
        done = self.done.setdefault(row.id, set())
        removed = 0
        async with client as guest:
            for session_id in session_ids:
                try:
                    await guest.control(session_id, "remove")
                except GuestRefused as refused:
                    if refused.error != "not_found":
                        return removed, 1
                except GuestError:
                    return removed, 1
                else:
                    removed += 1
                done.add(session_id)
        return removed, 0
