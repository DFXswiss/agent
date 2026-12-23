"""The job of the images of the VMs (ADR-2020 D-2020-8, ML-05, an ADR-1316 job): `images.loop`, every
`INTERVAL_SECONDS`, one pass of `store.run_pass` in one transaction - the lost and overdue builds, the placement of the
waiting ones, the retirement of the images beyond the two newest of a kind and, while the switch `vm_launcher` is on
too, the launcher's deletes of retired images a device still holds. No statement of a pass waits for a lock
(`store.lock`, the placement's lock taken only when free, `SKIP LOCKED`). Nothing runs while the feature
`central_images` is off."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.features import CENTRAL_IMAGES, VM_LAUNCHER
from agent_hub.jobs import Job

from . import store

LOG = logging.getLogger("agent_hub.images")
INTERVAL_SECONDS = 30.0


def loop(context: Any) -> store.Pass | None:
    """One pass (logged when it changed something); None while the feature is off or another pass runs."""
    features = context.config.features
    if not features.enabled(CENTRAL_IMAGES):
        return None
    with transaction(context.pool) as connection:
        done = store.run_pass(
            connection,
            root_key=context.config.platform_root_key,
            now=context.clock(),
            online_seconds=context.config.device_online_seconds,
            launcher=features.enabled(VM_LAUNCHER),
        )
    if done is not None and (done.lost or done.placed or done.retired or done.deletes):
        LOG.info(
            "images.loop lost=%d placed=%d retired=%d deletes=%d", done.lost, done.placed, done.retired, done.deletes
        )
    return done


JOBS = (Job("images.loop", INTERVAL_SECONDS, loop),)
