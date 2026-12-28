"""The rows the token files of a device left at the hub: until 2026-12-27 a token file was a subscription of its own
(ADR-538), kept by the `operator_quota` snapshots of its device and shown by the key `operator:<label>`. The migration
`20261227165119_no_token_files` empties most of these tables; a test writes such rows again to prove that no read of the
hub shows them (`hub.operator_sample` runs out by its retention, `hub.access_limit` keeps its rows)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import steps
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import window

EMPTIED = ("operator_quota", "operator_course", "operator_newest", "operator_step", "operator_step_gap")
"""The tables the migration empties."""
KEPT = ("operator_sample", "access_limit")
"""The tables whose rows it leaves."""


def write_leftovers(execute: Callable[..., object], device: str, org: str, label: str, now: datetime) -> None:
    """A row of the token file `label` of `device` in every table of `EMPTIED` and `KEPT`, as the hub before the
    migration wrote them: read a minute before `now` and used up, refused by the provider without an end."""
    read = now - timedelta(minutes=1)
    entry = {
        "label": label,
        "state": "exhausted",
        "readable": False,
        "limited_at": format_time(read),
        "until": None,
        "fetched_at": format_time(read),
        "windows": [window("seven_day", 100, format_time(now + timedelta(hours=2)))],
    }
    execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s, %s)",
        device,
        read,
        Jsonb([entry]),
        now,
    )
    execute(
        "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, %s, %s, %s, %s)",
        device,
        label,
        bucket_start(read),
        read,
        Jsonb(entry),
    )
    execute(
        "INSERT INTO hub.operator_newest (device_id, label, read, at, starts, general, fable)"
        " VALUES (%s, %s, true, %s, ARRAY[%s::timestamptz], ARRAY[0::float8], ARRAY[0::float8])",
        device,
        label,
        read,
        read,
    )
    for length in steps.STEPS:
        start = datetime.fromtimestamp(int(read.timestamp()) // length * length, read.tzinfo)
        execute(
            "INSERT INTO hub.operator_course (device_id, label, step, since, at, read, general, fable) VALUES"
            " (%s, %s, %s, %s, ARRAY[%s::timestamptz], ARRAY[true], ARRAY[0::float8], ARRAY[0::float8])",
            device,
            label,
            length,
            start,
            read,
        )
        execute(
            "INSERT INTO hub.operator_step (device_id, label, step, ts, at, read, general, fable)"
            " VALUES (%s, %s, %s, %s, %s, true, 0, 0)",
            device,
            label,
            length,
            start,
            read,
        )
    execute(
        "INSERT INTO hub.operator_step_gap (device_id, label, bucket) VALUES (%s, %s, %s)",
        device,
        label,
        bucket_start(read),
    )
    execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'blocked', %s, NULL, %s, %s, %s, %s)",
        new_id(),
        f"operator:{label}",
        read,
        org,
        new_id(),
        device,
        now,
    )
