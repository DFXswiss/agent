"""`metrics` frames of the browser live channel (03-api.md section 5, 08-monitoring.md section 6).

Every `FRAME_SECONDS` (15 s, the sampling interval) the job `monitoring.metrics_frames` publishes the newest sample of
every entity sampled within the last `FRESH_SECONDS` through `agent_hub.stream.publish` to the browsers of the orgs that
see it; the stream (HUB-07) delivers `metrics` frames only to streams opened with `monitoring=1` and applies the
workgroup filter. The rights are those of the overview (`agent_hub.monitoring.read`):

- device samples go to every org the device is an active member of, in frames without a workgroup (a shared
  platform device thus reaches each of its orgs, but only with the device sample);
- VM and session samples go to the org of their workgroup in frames published with `wg_id=` that workgroup, so only
  readers of the workgroup receive them (a frame with VM or session samples and no `wg_id=` would reach nobody);
- work VM samples (KOR-29) go like the samples of the session their newest sample names.

A frame holds `{samples:[{entity_kind, entity_id, sample}]}` (`contracts/ws/sse/metrics.json`; each sample with its
network rates `net_rx_rate`/`net_tx_rate`, as in the overview; a VM's and a work VM's item adds the `cpu_state` of its
sample, CPU-HEALTH) and is split so that
its JSON stays within `FRAME_BYTES`: the bus between hub processes carries a frame in one PostgreSQL notification
(< 7900 bytes, `agent_hub.stream.bus`), a larger one would turn into a resync. Each hub process runs the job; with
several processes a stream can receive a sample more than once, which the client tolerates (it keeps the newest
sample per entity).
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.monitoring.read import CPU_KINDS, LATEST_COLUMNS, PREVIOUS, cpu_state, latest_select, sample_json
from agent_hub.stream.publish import Audience, publish

Connection = psycopg.Connection[Any]
FRAME_SECONDS = 15.0
FRESH_SECONDS = 30
FRAME_BYTES = 7000
Item = dict[str, Any]
Target = tuple[UUID, UUID | None]
"""`(org, workgroup)`: the audience of a frame and its workgroup restriction (None for device samples)."""


def _size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=True))


def frames_of(items: Iterable[Item], limit: int = FRAME_BYTES) -> list[dict[str, Any]]:
    """The data of the frames that carry `items` in order, each within `limit` bytes of JSON."""
    frames: list[dict[str, Any]] = []
    current: list[Item] = []
    size = _size({"samples": []})
    for item in items:
        extra = _size(item) + (1 if current else 0)
        if current and size + extra > limit:
            frames.append({"samples": current})
            current, size = [], _size({"samples": []})
            extra = _size(item)
        current.append(item)
        size += extra
    if current:
        frames.append({"samples": current})
    return frames


KINDS = ("device", "vm", "session", "workvm")
"""The sampled entity kinds (the CHECK of `hub.metric_sample.entity_kind`), as literals of `FRESH_KEYS` so the planner
reads `metric_latest_recent` once per kind."""
FRESH_KEYS = (
    "SELECT entity_kind, entity_id, ts FROM hub.metric_latest WHERE entity_kind IN ({kinds}) AND ts > %s"
    " ORDER BY entity_kind, entity_id"
).format(kinds=", ".join(f"'{kind}'" for kind in KINDS))
"""The key of the newest sample of every entity sampled since `%s`, from `hub.metric_latest` (an index-only scan of
`metric_latest_recent`; the table is kept by the outbox handler in the transaction of the samples): one row per fresh
entity, never the raw samples of the window (rule E-87, ADR-1191: the window's `DISTINCT ON` read every sample)."""
FRESH = (
    "SELECT n.entity_kind, n.entity_id, n.ts, {columns}, prev.ts, prev.net_rx_bytes, prev.net_tx_bytes"
    " FROM unnest(%s::text[], %s::text[], %s::timestamptz[]) AS l(entity_kind, entity_id, ts)"
    " JOIN hub.metric_sample n ON n.entity_kind = l.entity_kind AND n.entity_id = l.entity_id AND n.ts = l.ts{previous}"
    " ORDER BY n.entity_kind, n.entity_id"
).format(columns=latest_select("n"), previous=PREVIOUS.format(kind="n.entity_kind", id="n.entity_id", ts="n.ts"))
"""The samples of a slice of `FRESH_KEYS` by their primary key, with the sample before each (`PREVIOUS`)."""
SLICE = 100
"""Entities per slice of a run (`publish_metrics`): a slice's reads, frames and publication take a few milliseconds."""
YIELD = 3.0
"""The pause after each slice, as a multiple of the slice's own time: a run takes at most a quarter of the core (and of
the interpreter lock) while requests run beside it. One overview request that overlapped a whole unsliced run took
118 to 180 ms on one core instead of 54 to 65 ms (#2152, ADR-1191)."""
Key = tuple[str, str, datetime]
WORKVM_AUDIENCE = (
    "SELECT l.entity_id, s.org_id, s.wg_id FROM hub.metric_latest l JOIN hub.session s ON s.id = l.session_id"
    " WHERE l.entity_kind = 'workvm' AND l.entity_id = ANY(%s::text[])"
)
"""The org and workgroup of the session the newest sample of each work VM names, by the primary key of
`hub.metric_latest` (never the work VM's raw samples: a `DISTINCT ON` over them took 110 to 200 ms for 2,200 work VMs
beside requests on one core)."""


def fresh_keys(connection: Connection, now: datetime) -> list[Key]:
    """The key of the newest sample of every entity sampled within `FRESH_SECONDS` (`FRESH_KEYS`), in order."""
    rows = connection.execute(FRESH_KEYS, (now - timedelta(seconds=FRESH_SECONDS),)).fetchall()
    return [(str(row[0]), str(row[1]), row[2]) for row in rows]


def fresh_samples(connection: Connection, now: datetime) -> list[tuple[str, str, Item]]:
    """`samples_of` every key of `fresh_keys`, in one read (the job reads them in slices, `publish_metrics`)."""
    return samples_of(connection, fresh_keys(connection, now), now)


def samples_of(connection: Connection, keys: list[Key], now: datetime) -> list[tuple[str, str, Item]]:
    """`(entity_kind, entity_id, item)` of the samples of `keys` (`FRESH`), with each one's network rates since the
    sample before it (`agent_hub.monitoring.read.net_rates`); a VM's and a work VM's item also carries the `cpu_state`
    of that sample as the overview computes it (CPU-HEALTH), so the page never shows a live sample beside the state of
    an older one."""
    width = len(LATEST_COLUMNS)
    columns = ([key[0] for key in keys], [key[1] for key in keys], [key[2] for key in keys])
    rows = connection.execute(FRESH, columns).fetchall()
    found = [
        (
            str(row[0]),
            str(row[1]),
            {
                "entity_kind": row[0],
                "entity_id": row[1],
                "sample": sample_json(row[2], row[3 : 3 + width], row[3 + width :]),
            },
        )
        for row in rows
    ]
    for entity_kind, _entity_id, item in found:
        if entity_kind in CPU_KINDS:
            item["cpu_state"] = cpu_state(item["sample"], now, entity_kind)
    return found


def _ids(found: list[tuple[str, str, Item]], kind: str) -> list[str]:
    return [entity_id for entity_kind, entity_id, _ in found if entity_kind == kind]


def targets(connection: Connection, found: list[tuple[str, str, Item]]) -> dict[Target, list[Item]]:
    """The samples per `(org, workgroup)` audience (module docstring), in the order of `found`."""
    devices: dict[str, list[UUID]] = defaultdict(list)
    for device_id, org in connection.execute(
        "SELECT principal_id, org_id FROM hub.org_member WHERE principal_id = ANY(%s::uuid[]) AND kind = 'device'"
        " AND removed_seq IS NULL ORDER BY org_id",
        (_ids(found, "device"),),
    ):
        devices[str(device_id)].append(org)
    scoped: dict[tuple[str, str], Target] = {}
    for vm_id, org, wg in connection.execute(
        "SELECT v.id, w.org_id, w.id FROM hub.vm v JOIN hub.wg w ON w.id = v.wg_id WHERE v.id = ANY(%s::text[])",
        (_ids(found, "vm"),),
    ):
        scoped[("vm", str(vm_id))] = (org, wg)
    for session_id, org, wg in connection.execute(
        "SELECT id, org_id, wg_id FROM hub.session WHERE id = ANY(%s::uuid[])", (_ids(found, "session"),)
    ):
        scoped[("session", str(session_id))] = (org, wg)
    for workvm_id, org, wg in connection.execute(WORKVM_AUDIENCE, (_ids(found, "workvm"),)):
        scoped[("workvm", str(workvm_id))] = (org, wg)
    out: dict[Target, list[Item]] = defaultdict(list)
    for kind, entity_id, item in found:
        if kind == "device":
            for org in devices.get(entity_id, []):
                out[(org, None)].append(item)
        elif (kind, entity_id) in scoped:
            out[scoped[(kind, entity_id)]].append(item)
    return dict(out)


def publish_metrics(context: Any, pause: Callable[[float], object] = time.sleep) -> int:
    """One tick of the job: the keys of the fresh entities, then per slice of `SLICE` entities their samples, their
    audiences and the publication of their `metrics` frames, each slice followed by a pause of `YIELD` times its own
    time (the pool's connection given back meanwhile), so the requests the process answers keep the core; the number of
    frames."""
    now = context.clock()
    with context.pool.connection() as connection:
        keys = fresh_keys(connection, now)
    count = 0
    for start in range(0, len(keys), SLICE):
        begun = time.perf_counter()
        with context.pool.connection() as connection:
            found = targets(connection, samples_of(connection, keys[start : start + SLICE], now))
        for (org, wg), items in found.items():
            for data in frames_of(items):
                publish(Audience("org", org), "metrics", data, wg_id=wg)
                count += 1
        if start + SLICE < len(keys):
            pause(YIELD * (time.perf_counter() - begun))
    return count
