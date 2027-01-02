"""Routes of the laptop bridge (ADR-904 section 4, stage S4a; 03-api.md sections 4.1, 4.5 and 6.1; `service`).

- `POST /v1/device/host/request` (`device:session`): the runner asks the hub to carry out one attempt of a host
  operation (`service.TYPES`) of a session on the device; its first ask carries the sealed parameters, which the hub
  holds only in memory (`relay`). The hub admits it (`service.admit`) and then holds the request up to `HOLD` seconds
  for the bridge's answer: `{outcome: "ok", answer}` (the bridge's sealed envelope, which
  the device verifies and opens), `{outcome: "failed", code, message}`, or `{outcome: "pending"}` - the device asks
  again with the same body (the hub, not the device, decides how long the request lives: `service.TAKE`,
  `service.ANSWER` and the session's `wait_seconds`).
- `GET /v1/me/host` (`user`): the caller's bridge (switch, last poll, connected, releases).
- `PUT /v1/me/host` (`user`, the user's personal agent or hosted orchestrator): `agent-platform host on|off`; with
  `gate` instead of `enabled` an order of the hosted orchestrator for the gate of the user's laptop (`_gate`, ADR-5576),
  handed to the laptop's bridge with its next poll.
- `POST /v1/me/host/poll` (`user`, the user's personal agent or hosted orchestrator): the bridge's long poll; it holds
  up to `HOLD` seconds until a request of the user waits and hands it over with its sealed parameters (`service.poll`;
  `relay: true` names a bridge that takes them).
- `POST /v1/me/host/answer` (`user`, the user's personal agent or hosted orchestrator): the bridge's answer to a
  request it took, held only in memory until the device takes it (`relay`).
- `PUT /v1/workgroups/{wg}/host` (`wg:write`, the person, the user's personal agent or hosted orchestrator): the owner
  releases the bridge to a workgroup or takes it back.

The pipeline admits every active agent of the user on a browser route (`agent_hub.agents.scope`), also the agent a
platform session holds (`hub.agent.session_id`: a hosted orchestrator or a hosted session). The agent of an ordinary
session would act for the session, not for the person at the laptop: it could switch the bridge on again after the
owner switched it off, release it to a workgroup, or take and answer the owner's requests in place of the laptop. These
four writes therefore refuse it (`403 forbidden` with `personal_agent_only`; ADR-904 section 4, Review 2 of #1038).

The hosted orchestrator is the person's agent with full access, so it sets what its person sets: the switch and the
release (ADR-5429). The handler decides once more after the rows of the act are locked
(`agent_hub.agents.ownact.acted`): an orchestrator revoked meanwhile changes nothing, the act is audited `agent.proof`
with the agent and the person, and the person is told after the commit. The same holds where it takes a request and
answers it (`poll`, `answer`; ADR-5552): the taking and the recorded answer are each its own act (`host_take`,
`host_answer`, the target the operation), decided after the request's row is locked; a poll that takes nothing writes
nothing. What it takes it carries out on its own computer, apart from its tool and key (`agent_guest.bridge`).

The waits run on the event loop with short transactions in worker threads; no transaction is held while waiting.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.agents import ownact
from agent_hub.audit import recorder
from agent_hub.auth.fields import Uuid7
from agent_hub.auth.keys import Principal
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.hostbridge import gates, service
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications import rules
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
HOLD = 20.0
"""Seconds one request of the device or of the bridge is held at most (below the device's request timeout of 30 s)."""
STEP = 0.5
"""Seconds between two looks at the stored state while a request is held."""
MAX_ANSWER_BODY = 1024 * 1024
"""Bytes of the bridge's answer: one sealed envelope of at most 256 KiB of ciphertext (04-crypto.md section 4.3)."""


class DeviceRequest(BaseModel):
    """Body of `POST /v1/device/host/request`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: Uuid7
    session_id: Uuid7
    attempt: int = Field(ge=1, le=4)
    wait_seconds: int = Field(ge=0, le=service.MAX_WAIT_SECONDS)
    params: dict[str, Any] | None = None
    """The first ask of an attempt: the whole parameters, sealed by the device (`service.PARAMS_KIND`), held only in
    the hub's memory (`relay`)."""


class GateOrder(BaseModel):
    """What an order for the gate of the person's laptop names (`agent_platform.hostorder`). The hub reads who sent it
    and passes it on; the laptop verifies and bounds it."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: Uuid7
    user: Uuid7
    agent: Uuid7
    action: Literal["confirm", "allow", "revoke"]
    state: Literal["on", "off"] | None = None
    task: Uuid7 | None = None
    category: Literal["shell", "files", "applescript", "browser"] | None = None
    minutes: int | None = Field(default=None, ge=1, le=480)


class Gate(BaseModel):
    """An order with the agent's own signature over it (`agent_runner.crypto.agent.act_text`, act `host_gate`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    order: GateOrder
    challenge: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    expires: str = Field(min_length=24, max_length=24)
    sig: str = Field(min_length=86, max_length=86, pattern=r"^[A-Za-z0-9_-]+$")


class SwitchRequest(BaseModel):
    """Body of `PUT /v1/me/host`: exactly one of `enabled` (the switch) and `gate` (an order for the laptop's gate)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool | None = None
    gate: Gate | None = None


class PollRequest(BaseModel):
    """Body of `POST /v1/me/host/poll`: `relay` true from a bridge that takes the sealed parameters with the request
    (`service.poll`); an older bridge sends an empty body and gets no request."""

    model_config = ConfigDict(extra="forbid", strict=True)
    relay: Literal[True] | None = None


class AnswerRequest(BaseModel):
    """Body of `POST /v1/me/host/answer`: exactly one of `answer` (the sealed envelope) and `reason`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: Uuid7
    attempt: int = Field(ge=1, le=4)
    answer: dict[str, Any] | None = None
    reason: (
        Literal[
            "denied",
            "refused_tool",
            "unverified",
            "invalid",
            "not_found",
            "no_permission",
            "too_large",
            "failed",
            "hub_error",
            "no_browser",
        ]
        | None
    ) = None


class ReleaseRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/host`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


def _agent(principal: CurrentPrincipal) -> tuple[UUID, UUID]:
    """The user and agent of a request of the user's agent tool; `403 forbidden` for a browser session (the bridge is
    a part of the agent tool, ADR-904 section 4). The handler checks in its transaction that the agent is the user's
    personal one or the user's hosted orchestrator (`service.require_owners`)."""
    agent = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    if not isinstance(agent, UUID):
        raise HubError("forbidden", detail={"reason": "agent_only"})
    return cast(UUID, principal.principal_id), agent


def _admit(context: HubContext, device: UUID, request: service.Request) -> dict[str, Any] | None:
    with context.pool.connection() as connection, connection.transaction():
        try:
            written = service.admit(connection, device, request, context.clock())
        except service.Refused as refused:
            return service.failed(refused.code, refused.message)
    # "a session wants your laptop" (stage S4b): to the owner's browsers and installed apps after the commit
    rules.publish_rows(written, context.pool)
    return None


def _settle(context: HubContext, request: service.Request) -> dict[str, Any] | None:
    with context.pool.connection() as connection, connection.transaction():
        return service.settle(connection, request, context.clock())


@router.post("/v1/device/host/request", auth="device", right="device:session", max_body=MAX_ANSWER_BODY, long_poll=True)
async def post_request(context: Context, principal: ActiveDevice, body: DeviceRequest) -> dict[str, Any]:
    request = service.Request(
        UUID(body.operation_id), UUID(body.session_id), body.attempt, body.wait_seconds, body.params
    )
    # a repeat that finds the request still open or already ended writes nothing; every change writes `host.use`
    recorder.unchanged()
    refused = await asyncio.to_thread(_admit, context, device_id(principal), request)
    if refused is not None:
        return refused
    until = time.monotonic() + HOLD
    while True:
        found = await asyncio.to_thread(_settle, context, request)
        if found is not None:
            return found
        if time.monotonic() >= until:
            return {"outcome": "pending"}
        await asyncio.sleep(STEP)


def _view(context: HubContext, user: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return service.view(connection, user, context.clock())


@router.get("/v1/me/host", auth="browser", right="user", read_resource="me.host")
async def get_host(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(_view, context, cast(UUID, principal.principal_id))


def _switch(context: HubContext, principal: Principal, enabled: bool) -> dict[str, Any]:
    user, agent = _agent(principal)
    now = context.clock()
    told: list[rules.Notification] = []
    with context.pool.connection() as connection, connection.transaction():
        own = service.require_owners(connection, user, agent)
        found = service.switch(connection, user, agent, enabled, now)
        if not own:
            # the hosted orchestrator: decided after the rows of the switch are locked, a refusal rolls it back
            told = ownact.acted(connection, principal, ownact.HOST_SWITCH, user, now)
    rules.publish_rows(told, context.pool)
    return found


def _gate(context: HubContext, principal: Principal, gate: Gate) -> dict[str, Any]:
    """An order of the person's hosted orchestrator for the gate of the person's laptop (ADR-5576): the agent's own
    act (`host_gate`, the target the order), decided inside the transaction, audited with agent and person and told to
    the person. The order then waits in memory for the laptop's next poll (`gates`); the hub sets nothing on the
    laptop."""
    user, agent = _agent(principal)
    order = gate.order
    if order.user != str(user) or order.agent != str(agent):
        raise HubError("request_invalid", detail={"pointers": ["/gate/order"]})
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        if service.require_owners(connection, user, agent):
            # the agent on a computer of the person sets that computer's gate there, never through the hub
            raise HubError("forbidden", detail={"reason": "gate_on_this_computer"})
        found = service.view(connection, user, now)
        told = ownact.acted(connection, principal, ownact.HOST_GATE, order.id, now)
    gates.GATES.put(user, gate.model_dump(exclude_none=True), now)
    rules.publish_rows(told, context.pool)
    return found


@router.put("/v1/me/host", auth="browser", right="user")
async def put_host(context: Context, principal: CurrentPrincipal, body: SwitchRequest) -> dict[str, Any]:
    _agent(principal)
    if (body.enabled is None) == (body.gate is None):
        raise HubError("request_invalid", detail={"pointers": ["/enabled", "/gate"]})
    if body.gate is not None:
        return await asyncio.to_thread(_gate, context, principal, body.gate)
    return await asyncio.to_thread(_switch, context, principal, body.enabled is True)


def _poll(context: HubContext, principal: Principal, relayed: bool) -> dict[str, Any]:
    user, agent = _agent(principal)
    now = context.clock()
    told: list[rules.Notification] = []
    with context.pool.connection() as connection:
        with connection.transaction():
            own = service.require_owners(connection, user, agent)
            found = service.poll(connection, user, agent, now, relayed=relayed)
            if not own and found["request"] is not None:
                # the hosted orchestrator takes a request (ADR-5552): decided after the rows of the taking are
                # locked; a refusal rolls the taking back, and the request waits for the next poll of a bridge
                told = ownact.acted(connection, principal, ownact.HOST_TAKE, found["request"]["operation_id"], now)
        service.handed(found)  # only once the request is marked taken and audited for good
    rules.publish_rows(told, context.pool)
    if own and found["enabled"]:
        # the bridge on a computer of the person: the orders of the person's hosted orchestrator for its gate
        orders = gates.GATES.take(user, now)
        if orders:
            found = {**found, "gate": orders}
    return found


@router.post("/v1/me/host/poll", auth="browser", right="user", long_poll=True)
async def post_poll(context: Context, principal: CurrentPrincipal, body: PollRequest) -> dict[str, Any]:
    _agent(principal)
    until = time.monotonic() + HOLD
    while True:
        found = await asyncio.to_thread(_poll, context, principal, body.relay is True)
        if found["request"] is not None or "gate" in found or not found["enabled"] or time.monotonic() >= until:
            return found
        await asyncio.sleep(STEP)


def _answer(context: HubContext, principal: Principal, body: AnswerRequest) -> dict[str, Any]:
    user, agent = _agent(principal)
    now = context.clock()
    told: list[rules.Notification] = []
    with context.pool.connection() as connection, connection.transaction():
        own = service.require_owners(connection, user, agent)
        found = service.answer(
            connection,
            user,
            agent,
            UUID(body.operation_id),
            body.attempt,
            sealed=body.answer,
            reason=body.reason,
            now=now,
        )
        if not own and found.get("recorded") is True:
            # the hosted orchestrator's answer to the request it took (ADR-5552), decided after its row is locked
            told = ownact.acted(connection, principal, ownact.HOST_ANSWER, body.operation_id, now)
    rules.publish_rows(told, context.pool)
    return found


@router.post("/v1/me/host/answer", auth="browser", right="user", max_body=MAX_ANSWER_BODY)
async def post_answer(context: Context, principal: CurrentPrincipal, body: AnswerRequest) -> dict[str, Any]:
    _agent(principal)
    if (body.answer is None) == (body.reason is None):
        raise HubError("request_invalid", detail={"pointers": ["/answer", "/reason"]})
    recorder.unchanged()  # `recorded: false` changes nothing; a recorded answer writes `host.use`
    return await asyncio.to_thread(_answer, context, principal, body)


def _release(context: HubContext, principal: Principal, wg: UUID, enabled: bool) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()
    told: list[rules.Notification] = []
    # the person (a browser session with the user's passkey), the user's personal agent tool or the user's hosted
    # orchestrator, never the agent of another session (`service.require_owners`)
    agent = _agent(principal)[1] if principal.kind == "agent" else None
    with context.pool.connection() as connection, connection.transaction():
        own = agent is None or service.require_owners(connection, user, agent)
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg)
        found = service.set_release(connection, user, wg, enabled, now)
        if not own:
            told = ownact.acted(connection, principal, ownact.HOST_RELEASE, wg, now)
    rules.publish_rows(told, context.pool)
    return found


@router.put("/v1/workgroups/{wg}/host", auth="browser", right="wg:write")
async def put_release(context: Context, principal: CurrentPrincipal, wg: str, body: ReleaseRequest) -> dict[str, Any]:
    return await asyncio.to_thread(_release, context, principal, path_id(wg), body.enabled)
