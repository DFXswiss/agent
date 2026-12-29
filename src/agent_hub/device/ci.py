"""The CI checks of a task for a device (`GET /v1/device/tasks/{task}/ci?before&ref&limit`, ADR-691; ADR-080
clarification of 2026-12-16).

The platform tool `get_task` with `ci` (03-api.md section 8.1) lets a session read the platform's CI checks of its
task's pull requests - state, exit code and, for a red check, the masked failure tail of its `ci.check` event - like a
person reads them on the task's tab CI. The device pull never delivers `ci.check` (`agent_hub.device.pull.WG_KINDS`:
no inbox keeps them), so the runner of the session asks for exactly the task's newest ones here and opens them itself;
the hub never decrypts.

- The right is `device:wg`: the device is assigned to the task's workgroup (`DeviceView.reads_wg`), the same right as
  `GET /v1/device/tasks/{task}`; an unknown task or one of another workgroup is `404 not_found`. Who may read the
  task reads its CI, as on the tab CI (06-web.md section 5.4a).
- The answer is the task's `ci.check` events of its workgroup scope newest first (`agent_hub.events.read.read_events`
  with `before`: the `event_task_kind (task_id, scope_id, kind, scope_seq)` index yields exactly them, in order), at
  most `limit` (default `PAGE_DEFAULT`, at most `PAGE_MAX`) and at most `PAGE_BYTES` of stored event bytes, and none
  beyond the statement that passes `agent_hub.events.read.PAGE_SECONDS` (ADR-1191), in the form of the device pull
  (`{scope_id, scope_seq, received_at, event}`, `more`) with `next_before`, the `before` of the next older page. So a
  page may hold fewer than `limit` events while `more` is true; the reader goes on at `next_before`.
- With `ref` only the events of that run (ADR-889, addendum of 2026-12-29): `event_kind_ref (kind, ref)` yields its few
  events, so a run is found however many newer events the task has.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.events.read import head, read_events

Connection = psycopg.Connection[Any]
KIND = "ci.check"
PAGE_DEFAULT = 50
PAGE_MAX = 200
PAGE_BYTES = 1024 * 1024
"""Stored event bytes of one page at most (beyond its first event): a `ci.check` event carries at most an 8 KiB tail,
so a page of `PAGE_MAX` events stays below it in practice."""


def task_checks(
    connection: Connection, view: DeviceView, task: UUID, *, before: int | None, limit: int, run: UUID | None = None
) -> dict[str, Any]:
    """The task's newest `ci.check` events below `before`, with `run` that run's alone (module docstring)."""
    row = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
    if row is None or not view.reads_wg(row[0]):
        raise HubError("not_found")
    wg = row[0]
    below = head(connection, wg) + 1 if before is None else before
    page = read_events(
        connection,
        wg,
        kinds=[KIND],
        task=task,
        ref=None if run is None else str(run),
        before=below,
        limit=limit,
        max_bytes=PAGE_BYTES,
    )
    return {
        "events": [{"scope_id": str(wg), **event} for event in page.events],
        "more": page.next_before is not None,
        "next_before": page.next_before,
    }
