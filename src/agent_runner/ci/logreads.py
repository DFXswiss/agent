"""Reconcile step of the pages of CI logs a reader asks for (ADR-889, amendment of 2026-12-29; `agent_hub.cilogs`).

The hub names in `ci_log_reads` of the device state the pages somebody with the right to read the workgroup waits for:
`{id, org_id, wg_id, job_id, offset}`. This device answers each with `POST /v1/device/ci-logs`:

- it kept the log (`ci.logs`): the page, sealed in the event format of 04-crypto.md section 4.3 with the kind `ci.log`
  under the workgroup key, signed by this device, its `ref` the read and its `task` the check's task - never stored or
  sent as an event, the hub holds it in memory only until the reader took it;
- it kept none, or it holds no key of the workgroup: `sealed` null, so the hub knows without waiting.

The right to read is the hub's decision (KONZEPT E-76). A read the hub no longer holds is `404` and done; a transport
failure is asked again with the next pass, as long as the hub names the read.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_runner import bulkio
from agent_runner.ci import logs
from agent_runner.crypto.ids import uuid7
from agent_runner.orgs.db import session as db_session
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.outbox import event_draft
from agent_runner.sync.runtime import runtime

FIELD = "ci_log_reads"
TARGET = "/v1/device/ci-logs"
KIND = "ci.log"


def body_of(job_id: str, found: logs.Page) -> dict[str, object]:
    """The sealed body of a page (`contracts/changes/CI-LOG.md`)."""
    return {
        "job_id": job_id,
        "offset": found.offset,
        "next_offset": found.next_offset,
        "size": found.size,
        "missing": found.missing,
        "text": found.text,
    }


async def _sealed(context: Any, sync: Any, root: Path, read: Mapping[str, Any]) -> dict[str, object] | None:
    wg_id, job_id = str(read["wg_id"]), str(read["job_id"])
    found = await bulkio.run(logs.page, root, wg_id, job_id, int(read["offset"]))
    if found is None:
        return None
    draft = event_draft(
        id=uuid7(),
        org=str(read["org_id"]),
        scope="wg",
        scope_id=wg_id,
        wg=wg_id,
        task=found.task_id,
        kind=KIND,
        ref=str(read["id"]),
        ts=time_text(time.time()),
        body=body_of(job_id, found),
    )
    async with db_session(context.pool) as conn:
        sealed: dict[str, object] | None = await sync.pusher.sealer.seal(conn, draft)
    return sealed


async def device_step(run: Any) -> None:
    desired, context = run.desired, run.context
    reads = desired.get(FIELD) if isinstance(desired, Mapping) else None
    if not isinstance(reads, list) or not reads:
        return
    sync = runtime(context)
    if sync is None:
        return
    root = logs.root_of(context.config.home)
    for read in reads:
        body = {"id": str(read["id"]), "sealed": await _sealed(context, sync, root, read)}
        try:
            await sync.client.request("POST", TARGET, body)
        except (HubRefusal, HubTransportError) as failed:
            context.log.write(f"runner.ci log_read_failed read={read['id']} error={type(failed).__name__}\n")
            context.log.flush()
