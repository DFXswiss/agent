"""One page of the full log of a platform CI check for `get_task` with `ci_log` (03-api.md section 8.1; ADR-889,
amendment of 2026-12-29).

The hub stores no log: it asks the devices of the workgroup and hands on the page the one that ran the check sealed
(`GET /v1/device/workgroups/{wg}/ci-logs/{job}`, `agent_hub.cilogs`). This device asks until the page is there, at most
`WAIT_S` (the tool answers within ten seconds), and opens it itself (`ci.logpage`). Who may read the task reads the log
of its checks (`common.known_task`): the page names the check's task in its signed header, and one of another task is
refused, whatever job the session names.

The answer is `{state, job_id, offset, next_offset, size, missing, text}`: `ready` with the page; `asked` (no text) when
the device has not answered yet, so the same call again reads it; `not_kept` when no device keeps this log (a check
older than the logs' age, of a wiped task or without output); `no_answer` when a device that may keep it is offline.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from urllib.parse import quote

from agent_runner.ci import logpage
from agent_runner.orgs.book import book_for
from agent_runner.orgs.keys import load_scope_key
from agent_runner.queries import common
from agent_runner.queries.device_api import HUB_INVALID, HUB_UNAVAILABLE
from agent_runner.queries.rights import ReadScope
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

JOB_ID_RE = re.compile(r"^j-[0-9a-f]{12}$")
STATES = frozenset({"asked", "ready", "not_kept", "no_answer"})
OFFSET_MAX = 2**40
WAIT_S = 7.0
STEP_S = 0.5


async def _ask(context: Any, wg_id: str, job: str, offset: int) -> dict[str, Any]:
    sync = runtime(context)
    if sync is None:
        raise HUB_UNAVAILABLE
    target = f"/v1/device/workgroups/{quote(wg_id)}/ci-logs/{quote(job)}?offset={offset}"
    try:
        answer = await sync.client.request("GET", target)
    except (HubRefusal, HubTransportError) as failed:
        context.log.write(f"runner.queries ci_log_failed job={job} error={type(failed).__name__}\n")
        context.log.flush()
        raise HUB_UNAVAILABLE from None
    if answer.get("state") not in STATES or not isinstance(answer.get("id"), str):
        raise HUB_INVALID
    return dict(answer)


async def page(call: Any, scope: ReadScope, task_id: str, wg_id: str, *, job: str, offset: int) -> dict[str, Any]:
    """The `ci_log` of `get_task` (module docstring)."""
    until = time.monotonic() + WAIT_S
    answer = await _ask(call.context, wg_id, job, offset)
    while answer["state"] == "asked" and time.monotonic() < until:
        await asyncio.sleep(STEP_S)
        answer = await _ask(call.context, wg_id, job, offset)
    if answer["state"] != "ready":
        empty = {"next_offset": None, "size": None, "missing": None, "text": None}
        return {"state": answer["state"], "job_id": job, "offset": offset, **empty}
    try:
        header = logpage.header_of(answer["sealed"], org=scope.org_id, wg=wg_id, task=task_id, read=answer["id"])
        async with common.store(call.context) as (conn, storage_key):
            key = await load_scope_key(conn, storage_key, "wg", wg_id, int(str(header["epoch"])))
        book = book_for(call.context)
        body = logpage.open_page(
            book.log(scope.org_id),
            key,
            answer["sealed"],
            header,
            excluded=book.excluded(scope.org_id),
            job=job,
            offset=offset,
        )
    except logpage.Unverified:
        raise HUB_INVALID from None
    return {"state": "ready", **body}
