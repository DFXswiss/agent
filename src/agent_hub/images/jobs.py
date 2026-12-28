"""The job of the images of the VMs (ADR-2020 D-2020-8, ML-05, an ADR-1316 job): `images.loop`, every
`INTERVAL_SECONDS`, one pass in transactions of its own (`agent_hub.images.store`, module docstring, **The job**): first
`store.run_pass` - the verification of the executors that keep images, which the requests read
(`store.verify_executors`), the lost, overdue and orphaned ones among the `store.LIVE_LIMIT` live builds checked longest
ago and the retirement of the images beyond the two newest of each kind whose lock is free -, then, while the switch
`vm_launcher` is on too, the launcher's deletes of retired images a device still holds (`store.delete_pass`), then,
last, the placement of the `store.PLACE_LIMIT` waiting builds tried longest ago (`place`), each build in a transaction
of its own (`store.place_pass`). Each reads its builds without a lock, by its own bounded selection, and claims only the
builds it changes, each only while it is free (`SKIP LOCKED`); the pass's own lock and the placement's lock are taken
only when free, the latter after the reads of what the live builds hold and of the candidates, and held through the
ranking, the claim and the write of one build to that transaction's commit, the audit lock with it, so a call that
appends an audit row waits for one build at most and goes on before the next. No statement of a pass waits for a lock.
Each pass binds the scheduler settings first (`agent_hub.scheduler.settings.bind`, as the central builds' job does), so
the hold of a refusal its placement reads is `AGENT_HUB_REFUSAL_HOLD_SECONDS` of the hub. Nothing runs while the feature
`central_images` is off; switched on again, the loss check reaches every live build in turn."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import CENTRAL_IMAGES, VM_LAUNCHER
from agent_hub.jobs import Job
from agent_hub.scheduler import settings

from . import store

LOG = store.LOG
INTERVAL_SECONDS = store.PASS_SECONDS


def place(pool: Any, clock: Callable[[], datetime], online_seconds: int) -> int | None:
    """The placement of a pass: up to `store.PLACE_LIMIT` waiting builds, each in a transaction of its own; the number
    placed, None while another pass runs. It ends early once no other build waits or another pass took the lock."""
    tried: set[UUID] = set()
    placed: int | None = None
    for _ in range(store.PLACE_LIMIT):
        known = len(tried)
        with transaction(pool) as connection:
            count = store.place_pass(connection, now=clock(), online_seconds=online_seconds, tried=tried)
        if count is not None:
            placed = (placed or 0) + count
        if len(tried) == known:
            break
    return placed


def loop(context: Any) -> store.Pass | None:
    """One pass (logged when it changed something); None while the feature is off or another pass runs."""
    features = context.config.features
    if not features.enabled(CENTRAL_IMAGES):
        return None
    settings.bind(context.config)  # the refusal hold of this pass is the configured one (`store._refusing`)
    root, online = context.config.platform_root_key, context.config.device_online_seconds
    with transaction(context.pool) as connection:
        done = store.run_pass(
            connection,
            root_key=root,
            now=context.clock(),
            online_seconds=online,
        )
    if done is None:
        return None
    if features.enabled(VM_LAUNCHER):
        with transaction(context.pool) as connection:
            done.deletes = store.delete_pass(connection, now=context.clock()) or 0
    done.placed = place(context.pool, context.clock, online) or 0
    if done.lost or done.placed or done.retired or done.deletes:
        LOG.info(
            "images.loop lost=%d placed=%d retired=%d deletes=%d", done.lost, done.placed, done.retired, done.deletes
        )
    return done


JOBS = (Job("images.loop", INTERVAL_SECONDS, loop),)
