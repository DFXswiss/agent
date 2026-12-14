"""The live frame `repo_overview` when a possible reader comes or goes (ADR-1035 section 2).

Whether an organization has a reader depends on the presence of the central executors (`store.reader_of`), and the
watched list and the overview answer `read_error` `no_reader` while there is none. The stream area announces every
change of a device's online state as the signal `device.presence` (`device_id`, `online`): a connection, the end of a
connection and the job `stream.presence_expire`, which ends the presence of a device whose heartbeat stopped
(`agent_hub.stream.presence`). When such a device is a valid central executor that announced `central.repo_overview`,
the subscriber sends the frame `repo_overview` (`{org_id, wg_id}`) for every workgroup with an active watched entry of
an organization the device is a member of (only there can it be the reader), so an open page reads the list again
without a reload. It is bounded: one frame per such workgroup (at most `store.WATCH_MAX` entries per organization),
only for such a device, and nothing while the feature is off.

Signals carry identifiers only and no app context: like the reconcile hints of the device area, the subscriber reads
with the pool of the hub context bound there (`agent_hub.device.signals.bound`) and sends nothing before one is bound.
It only queues the work on one background thread (the emitter may run on the event loop); a failure there is logged.
`wait` drains the queue (tests, shutdown).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.device import signals as device_signals
from agent_hub.features import REPO_OVERVIEW
from agent_hub.repos import store
from agent_hub.stream.publish import Audience, publish

LOG = logging.getLogger("agent_hub.repos")
FRAME = "repo_overview"
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="repos-presence")
_pending: list[Future[None]] = []


def frames(context: Any, device: UUID) -> None:
    """Send the frame for every watched workgroup when `device` may be a reader (module docstring)."""
    if context.pool.closed:
        return
    try:
        with transaction(context.pool) as connection:
            if not store.may_read(connection, device, context.config.platform_root_key):
                return
            found = store.watched_wgs(connection, device)
        for org, wg in found:
            publish(Audience("org", org), FRAME, {"org_id": str(org), "wg_id": str(wg)}, wg_id=wg)
    except Exception:
        LOG.error("the repository overview frames of a presence change could not be sent", exc_info=True)


def on_presence(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence`: queue the frames (never blocks the emitter)."""
    context = device_signals.bound()
    if context is None or not context.config.features.enabled(REPO_OVERVIEW):
        return
    _pending[:] = [future for future in _pending if not future.done()]
    _pending.append(_worker.submit(frames, context, UUID(str(ids["device_id"]))))


def wait() -> None:
    """Wait until every queued send has run."""
    while _pending:
        _pending.pop(0).result()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {"device.presence": [on_presence]}
