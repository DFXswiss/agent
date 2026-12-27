"""Reconcile steps of the central area:

- `central_minted` (order 72, after the credential changes of step 70 were read, so a disconnect the hub announced is
  revoked first): a central executor takes the minted GitHub tokens the runner devices handed to it, and a runner
  device hands its own over while the hub names the function `revocation` (`central.minted`, ADR-538 step P4).
- `central_channel` (order 73): a central executor reports the address of its archive channel, its setting
  `ARCHIVE_URL`, to a hub of `central.api` 3 (`central.channel`, ADR-538 section 4b point 3).
- `central_builds` (order 74): a central executor with the setting `CENTRAL_BUILDS` and its archive channel carries out
  the steps of the image builds the hub orders in `central.builds` (`central.buildrun`, ADR-538 section 4c).
- `central_images` (order 74, after `central_builds`): a central executor takes the images of the VMs the build devices
  upload for the stores the hub names in `vm_images`, reports them `stored` or `refused` and serves them under their
  SHA-256 (`central.imagerun`, ADR-2020 D-2020-8, ML-05 part 2 step 2); nothing while the desired state names no
  `vm_images`, which no executor gets before it announces `central.images`.
- `central_device_builds` (order 75): a runner device carries out the builds the hub placed on it in `central_builds`
  (`ci.central_build`, ADR-538 section 4c point 3).
- `central_operations` (order 76): a central executor answers the pre-checks, posts and re-delivers the results of the
  operation protocol and ends the operations the hub routed to it (`central.operations`, `central.execution`, ADR-538
  section 4b, step P4 part 6). It acts only while a valid central certificate names this installation (`role.acting`);
  no executor is certified in production until a person has approved the activation of the container mode of the
  logins on the hub host (ADR-538 section 7 step 5), so there it makes no call and writes nothing.

Without a desired state (pending device, hub not reached) nothing happens.
"""

from __future__ import annotations

from agent_runner.central import buildrun, channel, execution, imagerun, minted
from agent_runner.ci import central_build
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


async def operations_step(run: Run) -> None:
    await execution.run(run.context, run.desired)


STEPS = [
    ReconcileStep(72, "central_minted", minted_step),
    ReconcileStep(73, "central_channel", channel_step),
    ReconcileStep(74, "central_builds", buildrun.builds_step),
    ReconcileStep(74, "central_images", imagerun.images_step),
    ReconcileStep(75, "central_device_builds", central_build.device_step),
    ReconcileStep(76, "central_operations", operations_step),
]
