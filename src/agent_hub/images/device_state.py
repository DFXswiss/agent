"""The field `vm_images` of `GET /v1/device/state` (ADR-2020 D-2020-8, package ML-05, second part, step 1; ADR-538
section 4c; rule E-76 and ADR-820: the hub decides, the device carries out).

The hub hands a device its part of the images of the VMs through its desired state instead of a poll of its own: the
images it may fetch and the retired ones it deletes, the image builds placed on it and, while it serves images itself,
the builds whose image it keeps. The value is exactly the answer of `GET /v1/device/images`, built by the same store
function (`agent_hub.images.store.device_view`), so the two never differ and the store stays the one place that decides
what a device builds, uploads and keeps; that route stays as it is.

Only while the switch `central_images` is on (the switch of the images' routes, `agent_hub.images.routes`), to a
platform device (as the route answers an organization's own device `403 forbidden`) that announced
`store.DEVICE_FEATURE` (it carries out builds) or `store.EXECUTOR_FEATURE` (it keeps images). Every other device gets no
field, and its answer is the one before this field. The device's kind and announced features come from the row the
device state keeps (`agent_hub.device.row`) and the switch from the hub's configuration, so for such a device the field
runs no statement and names no read (ADR-1191: the device state is violation V1 of the hub call inventory).

For a device that gets the field, its statements are those of the route, each bounded on its own (`store.LISTED_BUILDS`,
`store.KEPT`, `store.RETIRED_LISTED`, `store.EXECUTORS_MAX`; module docstring of `agent_hub.images.store`, **Reads**),
read in the device state's one transaction with one plan per statement for all values
(`agent_hub.device.routes.STATE_SNAPSHOT`). Those whose values are known before any section runs join the state read's
shared statements (`agent_hub.device.state.Section`): the serving executors and the images go out ahead with the reads
of the other areas (`store.view_reads`), and the builds placed on the device and those it keeps are counted with the
other lists, so an empty one takes no statement (`store.view_lists`); only the reads that depend on these rows follow
one after the other. `tests/platform/hub/images/test_device_state_images_timing.py` measures them at a production
volume. No device announces either feature yet: the runner of the second part announces them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub.db import kept
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import CENTRAL_IMAGES
from agent_hub.images import store

FIELD = "vm_images"
FEATURES = frozenset({store.DEVICE_FEATURE, store.EXECUTOR_FEATURE})
"""The features that give a platform device the field (module docstring)."""


def _gets(request: StateRequest) -> bool:
    """Whether the device of `request` gets the field (module docstring), without a statement."""
    row = request.device()  # kept for the request (`agent_hub.device.row`): no statement
    if row is None or row.kind != "platform" or not FEATURES & row.features:
        return False
    return request.config.features.enabled(CENTRAL_IMAGES)


def provide(request: StateRequest) -> Mapping[str, Any]:
    """`vm_images` for the device of `request` (module docstring): the read of `GET /v1/device/images`, or `OMIT`."""
    if not _gets(request):
        return {FIELD: OMIT}
    view = store.device_view(
        request.connection, request.device_id, now=request.now, online_seconds=request.config.device_online_seconds
    )
    return {FIELD: view}


def lists(request: StateRequest) -> Sequence[kept.Read]:
    """The builds placed on the device and, for an executor, those it keeps (`store.view_lists`); none for a device
    without the field."""
    if not _gets(request):
        return ()
    return store.view_lists(request.device_id, keeps=request.announced(store.EXECUTOR_FEATURE))


def ahead(request: StateRequest) -> Sequence[kept.Read]:
    """The serving executors and the images (`store.view_reads`); none for a device without the field."""
    return store.view_reads(request.device_id, request.now) if _gets(request) else ()


SECTION = Section(fields=(FIELD,), provide=provide, lists=lists, ahead=ahead)
