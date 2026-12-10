"""The session directories of a closed task in the guests of its workgroup VMs (ADR-776 section 2).

`purge(env, vms)` asks the guest of each session's workgroup VM to remove what is left of the ended session at once -
its directories (the workspace with its checkouts, the transcript, downloads and temporary files), its harness file,
its meta file, its system user, its rows in the guest's journal database and the draft pull-request state of the task
(`POST /v1/sessions/{id}/control {"action": "purge", "task_id": ...}`, the guest's `SessionManager.purge`; the runner
names the task, because the ADR-539 cleanup may have removed the session's meta file that names it). The request has
the control call's short timeout, because it runs inside the serialized reconcile run. It answers `(purged, left)`:

- a VM that is gone (no row, or `deleted`) took the session's directories and its journal with its disk: neither
  counted;
- a session the guest does not know (`404 not_found`: purged before, or the guest never had it) counts as purged;
- a VM that does not run, a VM no guest can be asked on (`env.client` None: the daemon has no session service), a
  guest that does not know the action yet (`guest_features.PURGE`, a golden before this
  change), a guest that asks to be asked again (`503 unavailable`: the runner has not acknowledged every journal
  record of the session yet, or its user could not be removed) and a guest that does not answer within the control
  timeout (`GuestUnreachable`: it may still be removing a large workspace, which it finishes; the next attempt then
  gets `404`) count as `left`: the wipe waits for them (`guest`) and fails loudly when they are still left after the
  hold (`held_guest`);
- any other refusal raises: the wipe attempt fails and is retried.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.subagents import guest_features
from agent_runner.vm import records as vm_records

PURGE = guest_features.Change("ADR-776")
"""The guest change that knows the control action `purge`."""
AGAIN = 503
"""The guest's answer for a session it cannot purge yet (`unavailable`): asked again by the next attempt."""


async def purge(env: Any, vms: Sequence[tuple[str, str]], task_id: str) -> tuple[int, int]:
    """Purge each `(session ID, VM ID)` of the task `task_id` in its guest (module docstring); `env` is the session
    area's environment."""
    purged = left = 0
    for session_id, vm_id in vms:
        row = await vm_records.get(env.db, vm_id)
        if row is None or row.state == "deleted":
            continue
        if row.state != "running" or env.client is None or not await guest_features.current_guest(env.db, vm_id, PURGE):
            left += 1
            continue
        try:
            async with await env.client(row) as guest:
                await guest.control(session_id, "purge", task_id=task_id)
        except GuestUnreachable:
            left += 1  # no answer in time: asked again by the next attempt, never a wait in the reconcile run
            continue
        except GuestRefused as refused:
            if refused.status == AGAIN:
                left += 1
                continue
            if refused.status != 404:
                raise
        purged += 1
    return purged, left
