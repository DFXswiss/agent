"""The central executor's pass of the images of the VMs (ADR-2020 D-2020-8, package ML-05 part 2 step 2; ADR-538
section 4c; `contracts/changes/ML-05.md`; the transfers: `agent_runner.central.archive`, **The images of the VMs**).

- **When** (`images_step`, reconcile step `central_images`): only while the desired state carries `vm_images` and this
  installation acts as a central executor (`agent_runner.central.role.acting`). The hub hands the field only while its
  switch `central_images` is on, to a platform device that announced `central.images` or `vm.image_build`
  (`agent_hub.images.device_state`), and it lists stores and image addresses of an executor only while that executor
  announces `central.images` (`agent_hub.images.store.usable_channel`). No runner announces it yet
  (`agent_runner.sync.ws.features`), so this pass does nothing on any device today, and it starts no archive channel
  before the desired state names the field and the channel is provisioned (`buildseams.channel_ready`). Its work on
  the disk and under the channel's lock runs in a thread (`asyncio.to_thread`), never on the runner's loop: an upload
  thread holds that lock while it opens, writes and renames a part, and an image removed may be 64 GiB.
- **The uploads**: the entries of `stores` go to the archive channel (`archive.Channel.update_stores`), which takes the
  image of each entry only from the device the entry names, for its attempt, once that device reported it built, and
  keeps it under its SHA-256 (`archive.ImageStore`).
- **The reports** (`POST /v1/device/image-builds/{id}/report`, `report`): `stored` with the `sha256` and `size_bytes`
  of each entry whose image the executor keeps complete with exactly that size, and `refused` with its reason for each
  refusal the channel noted (`archive.REPORTED`) of an attempt the field still names and for which no `stored` is due.
  A report answered `503` (the hub holds the kind's publications), `429` or another `5xx` is sent again after the
  `Retry-After` it names, at the next pass without one, and so is a report whose transport failed; a report the hub
  answered otherwise is not sent again for that attempt. The image is found again on the disk after a restart, so a
  `stored` the daemon did not get to send goes out then; an image the executor keeps already from an earlier build of
  the same digest is reported `stored` as well (the hub ends such a build `duplicate_image` when that image is
  published).
- **Keeping** (`kept_images`): the executor keeps the images the field names as `current` or `previous` and the images
  of its stores, and the uploads of its stores; it removes every other file of its directory, a retired image too, only
  while the field is there, so a hub that stops sending it removes nothing.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.central import archive, buildrun, buildseams, role
from agent_runner.credentials import cache
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError

FIELD = "vm_images"
REPORT = "/v1/device/image-builds/{build}/report"
KEPT_STATES = frozenset({"current", "previous"})
"""The states of the images of the field an executor keeps; a `retired` one it removes."""
clock = time.monotonic
"""The clock of the waits the hub names (`Retry-After`)."""


@dataclass
class Reports:
    """The reports of one daemon: those the hub answered, the waits it named and the refusals the channel noted."""

    sent: set[tuple[str, int, str]] = field(default_factory=set)
    waits: dict[tuple[str, int, str], float] = field(default_factory=dict)
    refusals: dict[tuple[str, int], str] = field(default_factory=dict)

    def prune(self, attempts: set[tuple[str, int]]) -> None:
        """Forget everything of an attempt the field no longer names."""
        self.sent = {key for key in self.sent if key[:2] in attempts}
        self.waits = {key: until for key, until in self.waits.items() if key[:2] in attempts}
        self.refusals = {key: reason for key, reason in self.refusals.items() if key in attempts}


_reports: dict[int, Reports] = {}


def reports_of(context: Any) -> Reports:
    return _reports.setdefault(id(context), Reports())


def _attempt(store: Mapping[str, Any]) -> tuple[str, int]:
    return str(store.get("id")), int(store.get("placements") or 0)


def due(
    images: archive.ImageStore, stores: Iterable[Mapping[str, Any]], kept: Reports
) -> list[tuple[str, dict[str, Any]]]:
    """The reports of this pass (module docstring, **The reports**): `(build, body)`."""
    found: list[tuple[str, dict[str, Any]]] = []
    stored: set[tuple[str, int]] = set()
    unknown: set[tuple[str, int]] = set()
    listed = list(stores)
    for store in listed:
        sha256, size = store.get("sha256"), store.get("size_bytes")
        if store.get("state") != "built" or not isinstance(sha256, str) or not isinstance(size, int):
            continue
        try:
            kept_size = images.size(sha256)
        except OSError:
            unknown.add(_attempt(store))  # the disk failed: neither report this pass, the next one looks again
            continue
        if kept_size == size:
            build, placements = _attempt(store)
            stored.add((build, placements))
            found.append((build, {"event": "stored", "placements": placements, "sha256": sha256, "size_bytes": size}))
    for store in listed:
        attempt = _attempt(store)
        reason = kept.refusals.get(attempt)
        if reason is not None and attempt not in stored and attempt not in unknown:
            found.append((attempt[0], {"event": "refused", "placements": attempt[1], "reason": reason}))
    return found


async def send(context: Any, kept: Reports, build: str, body: Mapping[str, Any], now: float) -> None:
    """One report (module docstring, **The reports**), unless it was answered already or its wait has not ended."""
    key = (build, int(body["placements"]), str(body["event"]))
    if key in kept.sent or kept.waits.get(key, 0.0) > now:
        return
    try:
        await cache._sync(context).client.request("POST", REPORT.format(build=build), dict(body))
    except HubRefusal as refusal:
        if refusal.status == 429 or refusal.status >= 500:
            kept.waits[key] = clock() + (refusal.retry_after or 0)  # from the answer's arrival, not the request's start
            return
    except HubTransportError:
        return
    kept.sent.add(key)
    kept.waits.pop(key, None)


async def report(
    context: Any, channel: archive.Channel, images: archive.ImageStore, stores: list[Mapping[str, Any]]
) -> None:
    """The reports of the stores of this pass (module docstring, **The reports**); the channel's lock and the disk are
    taken in a thread, never on the runner's loop."""
    kept = reports_of(context)
    kept.refusals.update(await asyncio.to_thread(channel.taken_refusals))
    kept.prune({_attempt(store) for store in stores})
    for build, body in await asyncio.to_thread(due, images, stores, kept):
        await send(context, kept, build, body, clock())


def kept_images(section: Mapping[str, Any], stores: Iterable[Mapping[str, Any]]) -> set[str]:
    """The images the executor keeps (module docstring, **Keeping**), by SHA-256."""
    found = {
        str(image.get("sha256"))
        for image in section.get("images", [])
        if isinstance(image, Mapping) and image.get("state") in KEPT_STATES
    }
    return found | {store["sha256"] for store in stores if isinstance(store.get("sha256"), str)}


async def images_step(run: Run) -> None:
    """The pass (module docstring)."""
    context, desired = run.context, run.desired
    section = None if desired is None else desired.get(FIELD)
    if not isinstance(section, Mapping) or not role.acting(context, desired):
        existing = buildrun.existing(context)
        if existing is not None and existing.channel is not None:
            await asyncio.to_thread(existing.channel.update_stores, [])  # no field, no executor: it takes no upload
        return
    stores = [store for store in section.get("stores", []) if isinstance(store, Mapping)]
    found = await asyncio.to_thread(handed, context, stores)
    if found is None:
        return  # the channel is not provisioned (`ARCHIVE_URL`, `ARCHIVE_LISTEN`, `ARCHIVE_TLS`): nothing to take
    channel, images = found
    await report(context, channel, images, stores)
    await asyncio.to_thread(images.keep, kept_images(section, stores), [_attempt(store)[0] for store in stores])


def handed(context: Any, stores: list[Mapping[str, Any]]) -> tuple[archive.Channel, archive.ImageStore] | None:
    """The channel (started on its first use, `buildrun.channel_of`) handed the stores of this pass, and the store of
    its images with its directory (made on first use, `buildrun.images_of`); None while the channel is not provisioned
    (`buildseams.channel_ready`, which loads the TLS material), and a channel already running then takes no upload any
    more. In a thread, since all of it takes the disk or the channel's lock, which its upload threads hold while they
    open, write and rename a part."""
    if not buildseams.channel_ready(context):
        existing = buildrun.existing(context)
        if existing is not None and existing.channel is not None:
            existing.channel.update_stores([])
        return None
    channel = buildrun.channel_of(context, buildrun.state_of(context))
    channel.update_stores(stores)
    return channel, archive.ImageStore(buildrun.images_of(context))
