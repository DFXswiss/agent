"""Reconcile steps of the central area:

- `central_minted` (order 72, after the credential changes of step 70 were read, so a disconnect the hub announced is
  revoked first): a central executor takes the minted GitHub tokens the runner devices handed to it, and a runner
  device hands its own over while the hub names the function `revocation` (`central.minted`, ADR-538 step P4).
- `central_channel` (order 73): a central executor reports the address of its archive channel, its setting
  `ARCHIVE_URL`, to a hub of `central.api` 3 (`central.channel`, ADR-538 section 4b point 3).

Without a desired state (pending device, hub not reached) nothing happens.
"""

from __future__ import annotations

from agent_runner.central import channel, minted
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep


async def minted_step(run: Run) -> None:
    if run.desired is None:
        return
    await minted.take(run.context, run.desired)
    await minted.hand_all(run.context, run.desired)


async def channel_step(run: Run) -> None:
    if run.desired is None:
        return
    await channel.report(run.context, run.desired)


STEPS = [ReconcileStep(72, "central_minted", minted_step), ReconcileStep(73, "central_channel", channel_step)]
