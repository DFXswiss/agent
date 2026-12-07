"""The session directories of a closed task in the guests of its workgroup VMs (ADR-724 section 2).

`purge(env, vms)` asks the guest of each session's workgroup VM to remove what is left of the ended session at once -
its directories (the workspace with its checkouts, the transcript, downloads and temporary files), its harness file,
its meta file and its system user (`POST /v1/sessions/{id}/control {"action": "purge"}`, the guest's
`SessionManager.purge`, the same removal as the ADR-539 cleanup). It answers `(purged, left)`:

- a VM that is gone (no row, or `deleted`) took the session's directories with its disk: neither counted;
- a session the guest does not know any more (`404 not_found`: the ADR-539 cleanup removed it already) counts as
  purged;
- a VM that does not run, or whose guest does not know the action yet (`guest_features.PURGE`, a golden before this
  change), is `left`: its guest removes the session within an hour of its final state at its next run, at the latest
  seven days after its end (ADR-539);
- any other failure (the guest unreachable, a refusal) raises: the wipe attempt fails and is retried.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agent_runner.guestlink.errors import GuestRefused
from agent_runner.subagents import guest_features
from agent_runner.vm import records as vm_records

PURGE = guest_features.Change("ADR-724")
"""The guest change that knows the control action `purge`."""


async def purge(env: Any, vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
    """Purge each `(session ID, VM ID)` in its guest (module docstring); `env` is the session area's environment."""
    purged = left = 0
    for session_id, vm_id in vms:
        row = await vm_records.get(env.db, vm_id)
        if row is None or row.state == "deleted":
            continue
        if row.state != "running" or not await guest_features.current_guest(env.db, vm_id, PURGE):
            left += 1
            continue
        try:
            async with await env.client(row) as guest:
                await guest.control(session_id, "purge")
        except GuestRefused as refused:
            if refused.status != 404:
                raise
        purged += 1
    return purged, left
