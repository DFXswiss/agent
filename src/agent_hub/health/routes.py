"""`GET /v1/health` (anon): `{"ok": true, "version": ..., "commit": ...}` while the database answers, else
`503 unavailable`. `commit` is the commit the hub image was built from (`AGENT_HUB_COMMIT`) or `unknown`.

`GET /v1/health/backup` (anon): the state of the daily backup of the hub database from the status file of the backup
script (`agent_hub.health.backup`): `200` with the state for `ok` and `degraded`, the error body
`503 backup_unhealthy` with the state as its `detail` for `failed`, `stale` and `unknown`, both cacheable for the
rest of the state's `backup.CACHE_SECONDS` (`max-age`, 0 for `unknown` of a hung read); the file is read in a worker
thread, at most one read at a time, and waiting requests await it on the event loop (`backup.StateCache`); no
database access. `404 not_found` while `AGENT_HUB_BACKUP_STATUS_DIR` is not set."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi.responses import JSONResponse

from agent_hub import __version__
from agent_hub.errors import HubError
from agent_hub.health import backup
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter

PROBE_TIMEOUT_SECONDS = 2.0

router = HubRouter()
backup_states = backup.StateCache()
"""The backup states of this hub process (`backup.StateCache`)."""


def _probe(context: HubContext) -> None:
    with context.pool.connection(timeout=PROBE_TIMEOUT_SECONDS) as connection:
        connection.execute("SELECT 1")


@router.get("/v1/health", auth="anon", right="anon")
async def health(context: Context) -> dict[str, Any]:
    try:
        await asyncio.to_thread(_probe, context)
    except Exception:
        raise HubError("unavailable") from None
    return {"ok": True, "version": __version__, "commit": context.config.commit}


@router.get("/v1/health/backup", auth="anon", right="anon")
async def health_backup(context: Context) -> JSONResponse:
    directory = context.config.backup_status_dir
    if directory is None:
        raise HubError("not_found")
    served = await backup_states.state(directory, context.clock)
    headers = {"Cache-Control": f"public, max-age={served.keep_seconds}"}
    if not served.state.healthy:
        raise HubError("backup_unhealthy", detail=served.state.body(), headers=headers)
    return JSONResponse(served.state.body(), headers=headers)
