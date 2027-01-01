"""Routes of the registered operations sources (ADR-4755; 03-api.md sections 4 and 6.1).

| Route | Right |
|---|---|
| `POST /v1/platform/ops-sources` | `platform:operator`: a new source, its report token answered once |
| `GET /v1/platform/ops-sources` | `platform:admin`: every source with its stored results, never a token |
| `POST /v1/platform/ops-sources/{id}/retire` | `platform:operator` |
| `POST /v1/ops/reports` | `anon`: the report token of a source as `Authorization: Bearer <token>` |

The three platform routes check the role again inside their transaction. The list reads stored rows only
(`store.listed`); no route contacts an environment, which only the job `ops.probe` does.

**A report** (`agent_hub.opssources.reports`, body at most `MAX_BODY`) is judged only after its token: a missing,
unknown or retired token, and a token whose source may not send the reported kind, all get the same `401 unauthorized`
without a detail, so an answer tells nothing about which sources exist. A body that is none of the three is `400
request_invalid`, also without a detail. An accepted report overwrites the one row of its source and kind
(`store.put`), never by an older measurement, and answers `{status}`: `stored`, or `superseded` when a newer one is
there. The pages are told of every stored report after the commit, never of a superseded one.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.opssources import store
from agent_hub.opssources.probe import origin_valid
from agent_hub.opssources.reports import REPORT, in_time
from agent_hub.platform.fleet import is_admin, require_admin

router = HubRouter()
PATH = "/v1/platform/ops-sources"
OPERATOR_ROLES = ("operator",)
MAX_BODY = 65_536
"""The largest report the hub reads, a larger one is `413 size_exceeded`: 200 single tests of a run with names of the
full length in ASCII (`reports.MAX_LISTED`); every other report has fewer than 400 bytes."""
BEARER = "bearer "
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class SourceRequest(BaseModel):
    """Body of `POST /v1/platform/ops-sources`; `origin` exactly for a `hub_env`, `log_store` only for one (without it
    the environment has a log store) and `interval_seconds` only for `live_tests` (without it a day)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["hub_env", "live_tests"]
    name: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
    origin: Annotated[str, StringConstraints(max_length=267)] | None = None
    log_store: bool | None = None
    interval_seconds: Annotated[int, Field(ge=store.MIN_INTERVAL, le=store.DAY)] | None = None

    def registered(self) -> tuple[bool | None, int | None]:
        """`(log_store, interval_seconds)` as the row holds them: each set exactly for its kind. A field is left out or
        has a value: the schema refuses a null."""
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise HubError("request_invalid")
        if self.kind == store.HUB_ENV:  # it has an address and maybe a log store
            if self.origin is None or self.interval_seconds is not None:
                raise HubError("request_invalid")
            return self.log_store is not False, None
        if self.origin is not None or self.log_store is not None:
            raise HubError("request_invalid")
        return None, self.interval_seconds or store.DAY


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


def _audited(connection: Any, now: Any, user: UUID, action: str, *, source: UUID, kind: str) -> None:
    """The audit row: the source by its ID and kind, never its name or origin, which stand only in its own row."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            target_kind="ops_source",
            target_id=str(source),
            detail={"kind": kind},
        ),
    )


@router.post(PATH, auth="browser", right="platform:operator")
async def post_source(body: SourceRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = _user(principal), context.clock()
    log_store, interval_seconds = body.registered()
    if body.origin is not None and not origin_valid(body.origin):
        raise HubError("request_invalid")

    def work(connection: Any) -> tuple[UUID, str, list[UUID]]:
        if not is_admin(connection, user, OPERATOR_ROLES):
            raise HubError("forbidden")
        source, token = store.create(
            connection,
            body.kind,
            body.name,
            body.origin,
            log_store=log_store,
            interval_seconds=interval_seconds,
            user=user,
            now=now,
        )
        _audited(connection, now, user, "ops_source.create", source=source, kind=body.kind)
        return source, token, store.readers(connection)

    source, token, users = await _in_transaction(context, work)
    store.announce(users)
    return {"id": str(source), "kind": body.kind, "name": body.name, "origin": body.origin, "token": token}


@router.get(PATH, auth="browser", right="platform:admin", read_resource="platform.ops_sources")
async def get_sources(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = _user(principal), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        require_admin(connection, user)
        return store.listed(connection, now)

    return await _in_transaction(context, work)


@router.post(PATH + "/{id}/retire", auth="browser", right="platform:operator")
async def retire_source(id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = _user(principal), context.clock()
    if _UUID_RE.fullmatch(id) is None:
        raise HubError("not_found")
    source = UUID(id)

    def work(connection: Any) -> list[UUID]:
        if not is_admin(connection, user, OPERATOR_ROLES):
            raise HubError("forbidden")
        ended = store.retire(connection, source, now)
        if ended is None:
            raise HubError("not_found")
        _audited(connection, now, user, "ops_source.retire", source=source, kind=ended)
        return store.readers(connection)

    store.announce(await _in_transaction(context, work))
    return {"id": id, "retired": True}


def _token(authorization: str | None) -> str | None:
    """The token of `Authorization: Bearer <token>`, None for any other header, none, or one that is too long."""
    if authorization is None or authorization[: len(BEARER)].lower() != BEARER:
        return None
    token = authorization[len(BEARER) :].strip()
    return token if 0 < len(token) <= store.MAX_TOKEN_CHARS else None


def _refused() -> HubError:
    """The one refusal of every token that may not store the report (module docstring)."""
    return HubError("unauthorized", headers={"WWW-Authenticate": "Bearer"})


@router.post("/v1/ops/reports", auth="anon", right="anon", max_body=MAX_BODY)
async def post_report(request: Request, context: Context) -> dict[str, Any]:
    token, raw, now = _token(request.headers.get("authorization")), await request.body(), context.clock()
    if token is None:
        raise _refused()

    def work(connection: Any) -> tuple[str, list[UUID] | None]:
        source = store.by_token(connection, token)
        if source is None:
            raise _refused()
        try:
            result = REPORT.validate_json(raw).result()
        except ValidationError:
            result = None
        if result is None:
            raise HubError("request_invalid")
        if result.kind not in store.reported(source):
            raise _refused()
        if not in_time(result, now):
            raise HubError("request_invalid")
        if not store.put(connection, source.id, result, now, interval_seconds=source.interval_seconds):
            return "superseded", None
        return "stored", store.readers(connection)

    status, users = await _in_transaction(context, work)
    store.announce(users)
    return {"status": status}
