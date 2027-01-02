"""`GET /v1/health` (anon): `{"ok": true, "version": ..., "commit": ...}` while the database answers, else
`503 unavailable`. `commit` is the commit the hub image was built from (`AGENT_HUB_COMMIT`) or `unknown`.

`GET /v1/health/backup` (anon): the state of the daily backup of the hub database from the status file of the backup
script (`agent_hub.health.backup`): `200` with the state for `ok` and `degraded`, the error body
`503 backup_unhealthy` with the state as its `detail` for `failed`, `stale` and `unknown`, both cacheable for the
rest of the state's `backup.CACHE_SECONDS` (`max-age`, 0 for `unknown` without a stored state). The route reads only
the state that the job `health.backup_state` stored (`backup.STATES`): no file, no database, no wait (ADR-1191).
`404 not_found` while `AGENT_HUB_BACKUP_STATUS_DIR` is not set.

`GET /v1/health/subscriptions` (no session, but a dedicated read-only token): how many subscriptions of the one
organization `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` wait for their owner's login or check, by cause and blocker, and the
oldest since (`agent_hub.health.subscriptions`): counts and fixed words only. Only for the internal monitor that holds
the token: `Authorization: Bearer <token>` whose SHA-256 is `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`, compared in
constant time, else `401 unauthorized` before anything of the state is read - also before a `503`. `404 not_found`
while either setting is missing (the hub refuses to start with only one of them). `200` for `ok` and `waiting`,
`503 unavailable` while no state of the job is fresh; every answer `Cache-Control: no-store`, so no shared cache keeps
it. The route takes no parameter and reads only the state the job `health.subscription_state` stored."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from agent_hub import __version__
from agent_hub.errors import HubError
from agent_hub.health import backup, subscriptions
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter

PROBE_TIMEOUT_SECONDS = 2.0

router = HubRouter()


def _probe(context: HubContext) -> None:
    with context.pool.connection(timeout=PROBE_TIMEOUT_SECONDS) as connection:
        connection.execute("SELECT 1")


@router.get("/v1/health", auth="anon", right="anon")
async def health(context: Context) -> dict[str, Any]:
    try:
        await asyncio.to_thread(_probe, context)
    except Exception:
        raise HubError("unavailable") from None
    # Another hub probes this body and that of the backup below and takes them as closed (ADR-4755 point 2). A new field
    # goes first into `HEALTH_FIELDS` or `BACKUP_FIELDS` of `agent_hub.opssources.probe` and out to the hub that probes,
    # and only then into the answer of any other one, which would be shown as unreachable or its backup as unknown.
    return {"ok": True, "version": __version__, "commit": context.config.commit}


@router.get("/v1/health/backup", auth="anon", right="anon")
async def health_backup(context: Context) -> JSONResponse:
    directory = context.config.backup_status_dir
    if directory is None:
        raise HubError("not_found")
    served = backup.STATES.served(directory, context.clock())
    headers = {"Cache-Control": f"public, max-age={served.keep_seconds}"}
    if not served.state.healthy:
        raise HubError("backup_unhealthy", detail=served.state.body(), headers=headers)
    return JSONResponse(served.state.body(), headers=headers)


NO_STORE = {"Cache-Control": "no-store"}
BEARER = "bearer "


def _token_admitted(authorization: str | None, digest: bytes) -> bool:
    """`Authorization: Bearer <token>` whose SHA-256 is `digest`, compared in constant time; any other header, none,
    or a token of more than `subscriptions.MAX_TOKEN_CHARS` is refused."""
    if authorization is None or authorization[: len(BEARER)].lower() != BEARER:
        return False
    token = authorization[len(BEARER) :].strip()
    if not token or len(token) > subscriptions.MAX_TOKEN_CHARS:
        return False
    return hmac.compare_digest(hashlib.sha256(token.encode("utf-8", "surrogateescape")).digest(), digest)


@router.get("/v1/health/subscriptions", auth="anon", right="anon")
async def health_subscriptions(request: Request, context: Context) -> JSONResponse:
    org, digest = context.config.health_subscription_org, context.config.health_subscription_token_sha256
    if org is None or digest is None:
        raise HubError("not_found", headers=NO_STORE)
    if not _token_admitted(request.headers.get("authorization"), digest):
        raise HubError("unauthorized", headers={**NO_STORE, "WWW-Authenticate": "Bearer"})
    served = subscriptions.STATES.served(org, context.clock())
    if not served.state.known:
        raise HubError("unavailable", headers=NO_STORE)
    return JSONResponse(served.state.body(), headers=NO_STORE)
