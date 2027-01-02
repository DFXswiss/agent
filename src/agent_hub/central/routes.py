"""Routes of the central certificate (03-api.md section 4.16a, ADR-538 section 1; the rules live in
`agent_hub.central.store`) and of the renewals handed to a central executor (03-api.md section 4.16a, ADR-538 section
6, step P2; `agent_hub.central.renewals`).

- `GET /v1/platform/central` (`root`, read `platform.central`): every stored central certificate and the devices
  whose certificate is valid now;
- `POST /v1/platform/central` (`root`, audit `platform_central.put`): a root-signed central certificate of a platform
  device;
- `POST /v1/device/relay-grants` (`device:session`): the session grants a central executor issued for the central
  model relay (ADR-538 section 3a, `agent_hub.central.relay`);
- `POST /v1/device/run-relay-grants` (`device:session`): the grants a central executor issued for placed test runs that
  asked for model access (ADR-2970, `agent_hub.central.runs`);
- `POST|GET /v1/platform/central-secrets` (`root`) and `GET /v1/device/central-secrets` (a central executor): the
  operator's secrets sealed to the central executors (ADR-538 section 5, `agent_hub.central.secrets`);
- `POST|GET /v1/platform/build-rules` (`root`): the operator's root-signed build rules of the image builds, stored in
  clear (ADR-538 section 4c point 1, `agent_hub.central.build_rules`).

After a stored certificate every active platform device gets the hint `reconcile`, so it reads the flag of its desired
state (`central`) without waiting for the next reconcile.

- `POST /v1/device/renewal-handovers` (`device`): a platform device hands a pending renewal of a further subscription
  to the central executors, sealed to each one's device key; the executors named get the hint `reconcile`;
- `POST /v1/device/renewal-handovers/confirm` (`device`): the central executor a hand-over is addressed to confirms it;
  the handing device gets the hint `reconcile`.
- `POST /v1/device/minted-handovers` (`device`, step P4): a platform device hands the hash of a GitHub token it minted
  to the central executors that take the revocation, sealed to each one's device key
  (`agent_hub.central.minted`); the executors named get the hint `reconcile`;
- `POST /v1/device/minted-handovers/confirm` (`device`): the central executor a hand-over is addressed to confirms its
  copy; the handing device gets the hint `reconcile`.

The operation protocol (ADR-538 section 4b, step P4; the rules live in `agent_hub.central.transfers`):

- `POST /v1/device/central-checks/route` (`device`): the central executor the hub names for an operation's pre-check;
- `POST /v1/device/central-checks` (`device`): the pre-check request with its sealed items; the executor gets the hint
  `reconcile`;
- `POST /v1/device/central-transfers/answer` (`device`): a value of the executor (`check`,
  `gitstate`, `result`, `result_gone`); the session's device gets the hint `reconcile`;
- `POST /v1/device/central-transfers/peek` and `/take` (`device`): the receiver reads a value and takes it;
- `POST /v1/device/central-transfers/redeliver` (`device`): the session's current device asks for a result again;
  the executor gets the hint `reconcile`.

Their audit is the pipeline's generic row (`agent_hub.audit.generic_routes`): the hub's record of the protocol
(`hub.central_route`, `hub.central_transfer`) is their trace.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from agent_hub.auth.fields import not_null
from agent_hub.central import build_rules, minted, relay, renewals, runs, secrets, store, transfers
from agent_hub.db.pool import transaction
from agent_hub.device.features import RENEWAL_HEADER, renewal_abilities
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.models import listnames
from agent_hub.platformkey.store import platform_devices
from agent_hub.stream.publish import hint

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
SIG_PATTERN = r"^[A-Za-z0-9_-]{85}[AQgw]$"
SEALED_PATTERN = r"^[A-Za-z0-9_-]+$"
SEALED_MIN, SEALED_MAX = 64, 262144
GENERATION_PATTERN = r"^[0-9a-f]{64}$"
Id = Annotated[StrictStr, Field(pattern=UUID_PATTERN)]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CertBody(Closed):
    device: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    seq: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    v: Annotated[StrictInt, Field(ge=1, le=1)]


class Certificate(Closed):
    cert: CertBody
    sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)]


class RootRequest(Closed):
    certificate: Certificate


class HandoverItem(Closed):
    """One central executor's copy of a handed-over renewal (04-crypto.md section 4.15c)."""

    device: Id
    seq: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    sealed: Annotated[StrictStr, Field(pattern=SEALED_PATTERN, min_length=SEALED_MIN, max_length=SEALED_MAX)]
    sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)]
    generation_sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)] | None = None

    @field_validator("generation_sig", mode="before")
    @classmethod
    def _generation_sig_not_null(cls, value: object) -> object:
        return not_null(value)


class HandoverRequest(Closed):
    """Body of `POST /v1/device/renewal-handovers`; `generation` with a `generation_sig` in every item, or neither (a
    runner of an older release, `agent_hub.central.renewals`). Either is left out, never null (`not_null`)."""

    subscription_id: Id
    owner_id: Id
    base_version: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    generation: Annotated[StrictStr, Field(pattern=GENERATION_PATTERN)] | None = None
    items: Annotated[list[HandoverItem], Field(min_length=1, max_length=renewals.MAX_ITEMS)]

    @field_validator("generation", mode="before")
    @classmethod
    def _generation_not_null(cls, value: object) -> object:
        return not_null(value)


class ConfirmRequest(Closed):
    """Body of `POST /v1/device/renewal-handovers/confirm`."""

    handover_id: Id
    outcome: Literal["written", "gone", "superseded", "refused"]


async def _run[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


@router.get("/v1/platform/central", auth="root", right="root", read_resource="platform.central")
async def get_root(context: Context) -> dict[str, Any]:
    root = context.config.platform_root_key
    return await _run(context, lambda connection: store.root_view(connection, root))


@router.post("/v1/platform/central", auth="root", right="root")
async def post_root(context: Context, body: RootRequest) -> dict[str, Any]:
    now, root = context.clock(), context.config.platform_root_key
    certificate = body.certificate.model_dump()

    def work(connection: Any) -> tuple[dict[str, bool], list[UUID]]:
        answer = store.put_certificate(connection, root=root, certificate=certificate, now=now)
        return answer, sorted(platform_devices(connection))

    answer, devices = await _run(context, work)
    if answer["stored"]:
        # committed: which central executors count decides what the devices of every organization open, so the stored
        # model lists are computed again (ADR-5092; memory only, no statement)
        listnames.named(everyone=True)
        for device in devices:
            hint(device, "reconcile")
    return answer


KEY_PATTERN = r"^[A-Za-z0-9_-]{43}$"
GRANT_SEALED_PATTERN = r"^[A-Za-z0-9_-]{64,4096}$"


class GrantItem(Closed):
    session_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    grant_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    boot_key: Annotated[StrictStr, Field(pattern=KEY_PATTERN)]
    sealed: Annotated[StrictStr, Field(pattern=GRANT_SEALED_PATTERN)]


class GrantsRequest(Closed):
    items: Annotated[list[GrantItem], Field(min_length=1, max_length=500)]


@router.post("/v1/device/relay-grants", auth="device", right="device:session")
async def post_relay_grants(context: Context, principal: ActiveDevice, body: GrantsRequest) -> dict[str, Any]:
    """The grants a central executor issued (ADR-538 section 3a, `agent_hub.central.relay.store_grants`); each runner
    whose session got one is told to read its desired state (`reconcile`)."""
    now, root, executor = context.clock(), context.config.platform_root_key, device_id(principal)
    items = [item.model_dump() for item in body.items]
    online = relay.Online(now, context.config.device_online_seconds)

    def work(connection: Any) -> tuple[dict[str, Any], list[UUID]]:
        answer = relay.store_grants(connection, executor, root, items, online)
        stored = set(answer["stored"])
        sessions = [item["session_id"] for item in items if item["grant_id"] in stored]
        rows = connection.execute(
            "SELECT DISTINCT device_id FROM hub.session WHERE id = ANY(%s::uuid[]) AND device_id IS NOT NULL",
            (sessions,),
        ).fetchall()
        return answer, sorted(row[0] for row in rows)

    answer, devices = await _run(context, work)
    for device in devices:
        hint(device, "reconcile")
    return answer


RUN_KEY_PATTERN = r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$"


class RunGrantItem(Closed):
    placement_id: Id
    grant_id: Id
    run_key: Annotated[StrictStr, Field(pattern=RUN_KEY_PATTERN)]
    sealed: Annotated[StrictStr, Field(pattern=GRANT_SEALED_PATTERN)]


class RunGrantsRequest(Closed):
    """Body of `POST /v1/device/run-relay-grants`."""

    items: Annotated[list[RunGrantItem], Field(min_length=1, max_length=100)]


@router.post("/v1/device/run-relay-grants", auth="device", right="device:session")
async def post_run_relay_grants(context: Context, principal: ActiveDevice, body: RunGrantsRequest) -> dict[str, Any]:
    """The grants a central executor issued for placed test runs (`agent_hub.central.runs.store_grants`). The run's
    target asks for its grant every few seconds, so nobody is told."""
    now, root, executor = context.clock(), context.config.platform_root_key, device_id(principal)
    items = [item.model_dump() for item in body.items]
    online = relay.Online(now, context.config.device_online_seconds)
    return await _run(context, lambda connection: runs.store_grants(connection, executor, root, items, online))


SECRET_SIG_PATTERN = r"^[A-Za-z0-9_-]{85}[AQgw]$"
TIME_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$"


class SecretItem(Closed):
    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    version: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]
    kind: Annotated[
        StrictStr,
        Field(
            pattern=(
                r"^(platform_model_key|platform_management_key|operator_subscription|registry_token"
                r"|github_app)$"
            )
        ),
    ]
    name: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
    created_at: Annotated[StrictStr, Field(pattern=TIME_PATTERN)]
    device: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    sealed: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9_-]{64,8192}$")]
    sig: Annotated[StrictStr, Field(pattern=SECRET_SIG_PATTERN)]


class SecretsRequest(Closed):
    items: Annotated[list[SecretItem], Field(min_length=1, max_length=100)]


@router.post("/v1/platform/central-secrets", auth="root", right="root")
async def post_secrets(context: Context, body: SecretsRequest) -> dict[str, Any]:
    """The operator's secrets sealed to the central executors (ADR-538 section 5, `agent_hub.central.secrets`). Once one
    is stored every active platform device is told to read its desired state (`reconcile`): the executors that got
    one read them, and the flag `secrets` of every device may change with them (`store.functions`)."""
    now, root = context.clock(), context.config.platform_root_key
    items = [item.model_dump() for item in body.items]

    def work(connection: Any) -> tuple[dict[str, Any], list[UUID]]:
        answer = secrets.store_items(connection, root, items, now)
        stored = any(entry["result"] == secrets.STORED for entry in answer["results"])
        return answer, sorted(platform_devices(connection)) if stored else []

    answer, devices = await _run(context, work)
    for device in devices:
        hint(device, "reconcile")
    return answer


@router.get("/v1/platform/central-secrets", auth="root", right="root", read_resource="platform.central_secrets")
async def get_secrets(context: Context) -> dict[str, Any]:
    return await _run(context, secrets.listing)


class SocketCredentials(Closed):
    """Where an external image rule's executor reads its credentials: its own device's secrets socket, by the names of
    the values (`agent_hub.central.buildrule`, `credentials`); no value is held by the hub."""

    source: Literal["socket"]
    app_id: StrictInt
    token_host: StrictStr
    registry_token: StrictStr
    registry_username: StrictStr
    signing_key: StrictStr
    app_key: StrictStr


class BuildRuleBody(Closed):
    """The rule of a branch rule, or with `kind` `external` of an external image rule (`agent_hub.central.buildrule`):
    the fields a rule does not name stay unset, so the stored rule is exactly the signed one (`model_dump` with
    `exclude_unset`); `buildrule.rule_refusal` decides which set of fields a kind takes."""

    task: StrictStr
    repo: StrictStr
    branch: StrictStr
    app: StrictStr
    registry: StrictStr
    image: StrictStr
    tag: StrictStr | None = None
    cpus: StrictInt
    timeout_seconds: StrictInt
    max_bytes: StrictInt
    kind: Literal["external"] | None = None
    path: StrictStr | None = None
    sources: Annotated[list[StrictStr], Field(max_length=16)] | None = None
    fail_on: StrictStr | None = None
    credentials: SocketCredentials | None = None


class BuildRuleItem(Closed):
    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    version: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]
    label: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
    removed: StrictBool
    rule: BuildRuleBody | None
    created_at: Annotated[StrictStr, Field(pattern=TIME_PATTERN)]
    sig: Annotated[StrictStr, Field(pattern=SECRET_SIG_PATTERN)]


class BuildRuleRequest(Closed):
    item: BuildRuleItem


@router.post("/v1/platform/build-rules", auth="root", right="root")
async def post_build_rule(context: Context, body: BuildRuleRequest) -> dict[str, Any]:
    """One version of a root-signed build rule (ADR-538 section 4c point 1, `agent_hub.central.build_rules`)."""
    now, root = context.clock(), context.config.platform_root_key
    item = body.item.model_dump(exclude_unset=True)  # the signed fields exactly: a branch rule names no `kind`
    return await _run(context, lambda connection: build_rules.store(connection, root, item, now))


@router.get("/v1/platform/build-rules", auth="root", right="root", read_resource="platform.build_rules")
async def get_build_rules(context: Context) -> dict[str, Any]:
    """The newest version of every build rule (`build_rules.listing`) and the newest image every external rule
    published with its signed digest and revision tag (`agent_hub.centralbuilds.store.published`, amendment of
    #1632)."""

    def listing(connection: Any) -> dict[str, Any]:
        from agent_hub.centralbuilds import store as builds  # noqa: PLC0415 - the build loop imports the central area

        return {**build_rules.listing(connection), **builds.published(connection)}

    return await _run(context, listing)


@router.get("/v1/device/central-secrets", auth="device", right="device:session", read_resource="device.central_secrets")
async def get_device_secrets(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    root, device = context.config.platform_root_key, device_id(principal)
    return await _run(context, lambda connection: secrets.for_device(connection, device, root))


@router.post("/v1/device/renewal-handovers", auth="device", right="device", max_body=EVENT_BATCH_BYTES)
async def post_handover(
    request: Request, context: Context, principal: ActiveDevice, body: HandoverRequest
) -> dict[str, Any]:
    device, now, root = device_id(principal), context.clock(), context.config.platform_root_key
    items = [item.model_dump() for item in body.items]
    named = renewal_abilities(request.headers.get(RENEWAL_HEADER))
    answer = await _run(
        context,
        lambda connection: renewals.hand_over(
            connection,
            device=device,
            root_key=root,
            subscription=UUID(body.subscription_id),
            owner=UUID(body.owner_id),
            base_version=body.base_version,
            generation=body.generation,
            items=items,
            named=named,
            now=now,
        ),
    )
    if answer["handed"] and not answer["confirmed"]:
        for item in items:
            hint(UUID(item["device"]), "reconcile")
    return answer


@router.post("/v1/device/renewal-handovers/confirm", auth="device", right="device")
async def post_confirm(context: Context, principal: ActiveDevice, body: ConfirmRequest) -> dict[str, Any]:
    executor, now, root = device_id(principal), context.clock(), context.config.platform_root_key
    sender = await _run(
        context,
        lambda connection: renewals.confirm(
            connection,
            executor=executor,
            root_key=root,
            handover=UUID(body.handover_id),
            outcome=body.outcome,
            now=now,
        ),
    )
    hint(sender, "reconcile")
    return {}


MINTED_SEALED_PATTERN = r"^[A-Za-z0-9_-]{64,1024}$"
REF_PATTERN = r"^[0-9a-f]{64}$"


class MintedItem(Closed):
    """One central executor's copy of a handed-over minted token (04-crypto.md section 4.15h)."""

    device: Id
    seq: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    sealed: Annotated[StrictStr, Field(pattern=MINTED_SEALED_PATTERN)]
    sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)]


class MintedRequest(Closed):
    """Body of `POST /v1/device/minted-handovers`."""

    owner_id: Id
    ref: Annotated[StrictStr, Field(pattern=REF_PATTERN)]
    items: Annotated[list[MintedItem], Field(min_length=1, max_length=minted.MAX_ITEMS)]


class MintedConfirmRequest(Closed):
    """Body of `POST /v1/device/minted-handovers/confirm`."""

    handover_id: Id
    outcome: Literal["kept", "refused"]


@router.post("/v1/device/minted-handovers", auth="device", right="device")
async def post_minted(context: Context, principal: ActiveDevice, body: MintedRequest) -> dict[str, Any]:
    device, now, root = device_id(principal), context.clock(), context.config.platform_root_key
    items = [item.model_dump() for item in body.items]
    answer = await _run(
        context,
        lambda connection: minted.hand_over(
            connection, device=device, root_key=root, owner=UUID(body.owner_id), ref=body.ref, items=items, now=now
        ),
    )
    if answer["handed"] and answer["outcome"] is None:  # an open copy: its executors read it now
        for item in items:
            hint(UUID(item["device"]), "reconcile")
    return answer


@router.post("/v1/device/minted-handovers/confirm", auth="device", right="device")
async def post_minted_confirm(context: Context, principal: ActiveDevice, body: MintedConfirmRequest) -> dict[str, Any]:
    executor, now, root = device_id(principal), context.clock(), context.config.platform_root_key
    sender = await _run(
        context,
        lambda connection: minted.confirm(
            connection,
            executor=executor,
            root_key=root,
            handover=UUID(body.handover_id),
            outcome=body.outcome,
            now=now,
        ),
    )
    hint(sender, "reconcile")
    return {}


# -- the operation protocol (ADR-538 section 4b, `agent_hub.central.transfers`) ------------------------------------

B64U_PATTERN = r"^[A-Za-z0-9_-]+$"
OPERATION_TYPE_PATTERN = r"^[a-z][a-z_]*(\.[a-z][a-z_]*)+$"
B64u = Annotated[StrictStr, Field(pattern=B64U_PATTERN, min_length=2)]
"""A value of the relay; its bound (`transfers.VALUE_CHARS`) is checked by `transfers`, whose refusal names the chunked
form, within the default body limit of 1 MiB."""
KeySealed = Annotated[StrictStr, Field(pattern=B64U_PATTERN, min_length=43, max_length=transfers.KEY_CHARS)]


def _presence(context: HubContext) -> transfers.Presence:
    return transfers.Presence(
        root_key=context.config.platform_root_key,
        now=context.clock(),
        online_seconds=context.config.device_online_seconds,
    )


class RouteRequest(Closed):
    """Body of `POST /v1/device/central-checks/route`."""

    operation_id: Id
    session_id: Id
    type: Annotated[StrictStr, Field(pattern=OPERATION_TYPE_PATTERN, max_length=64)]


class ItemFields(Closed):
    kind: Literal["params", "gitstate"]
    operation_id: Id
    sender: Literal["guest", "runner"]
    session_id: Id
    v: Literal[1]


class ItemKey(Closed):
    device: Id
    seq: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    sealed: KeySealed


class CentralItem(Closed):
    """An item sealed to the central executor the route named (04-crypto.md section 4.15g)."""

    fields: ItemFields
    content: B64u
    keys: Annotated[list[ItemKey], Field(min_length=1, max_length=1)]


class ChecksRequest(Closed):
    """Body of `POST /v1/device/central-checks`."""

    operation_id: Id
    items: Annotated[list[CentralItem], Field(min_length=1, max_length=2)]


class KeyItem(Closed):
    """The key item of a data key, signed by the executor (04-crypto.md section 4.15f)."""

    sealed: KeySealed
    sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)]


class AnswerRequest(Closed):
    """Body of `POST /v1/device/central-transfers/answer`."""

    operation_id: Id
    kind: Literal["check", "gitstate", "result", "result_gone"]
    sealed: B64u | None = None
    key: KeyItem | None = None
    sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)] | None = None


class ReadRequest(Closed):
    """Body of `POST /v1/device/central-transfers/peek` and `/take`."""

    operation_id: Id
    kind: Literal["params", "check", "gitstate", "result"]


class RedeliverRequest(Closed):
    """Body of `POST /v1/device/central-transfers/redeliver`."""

    operation_id: Id
    boot_key: Annotated[StrictStr, Field(pattern=KEY_PATTERN)]
    boot_sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)]


@router.post("/v1/device/central-checks/route", auth="device", right="device")
async def post_check_route(context: Context, principal: ActiveDevice, body: RouteRequest) -> dict[str, Any]:
    device, presence = device_id(principal), _presence(context)
    return await _run(
        context,
        lambda connection: transfers.route(
            connection,
            device,
            operation=UUID(body.operation_id),
            session=UUID(body.session_id),
            operation_type=body.type,
            presence=presence,
        ),
    )


@router.post("/v1/device/central-checks", auth="device", right="device")
async def post_checks(context: Context, principal: ActiveDevice, body: ChecksRequest) -> dict[str, Any]:
    device, now = device_id(principal), context.clock()
    items = [item.model_dump() for item in body.items]
    executor = await _run(
        context,
        lambda connection: transfers.check_request(
            connection, device, operation=UUID(body.operation_id), items=items, now=now
        ),
    )
    hint(executor, "reconcile")
    return {}


@router.post("/v1/device/central-transfers/answer", auth="device", right="device")
async def post_transfer_answer(context: Context, principal: ActiveDevice, body: AnswerRequest) -> dict[str, Any]:
    executor, now = device_id(principal), context.clock()
    key = None if body.key is None else body.key.model_dump()
    recipient = await _run(
        context,
        lambda connection: transfers.answer(
            connection,
            executor,
            operation=UUID(body.operation_id),
            kind=body.kind,
            value=(body.sealed, key, body.sig),
            now=now,
        ),
    )
    hint(recipient, "reconcile")
    return {}


@router.post("/v1/device/central-transfers/peek", auth="device", right="device")
async def post_transfer_peek(context: Context, principal: ActiveDevice, body: ReadRequest) -> dict[str, Any]:
    device, presence = device_id(principal), _presence(context)
    return await _run(
        context,
        lambda connection: transfers.peek(
            connection, device, operation=UUID(body.operation_id), kind=body.kind, presence=presence
        ),
    )


@router.post("/v1/device/central-transfers/take", auth="device", right="device")
async def post_transfer_take(context: Context, principal: ActiveDevice, body: ReadRequest) -> dict[str, Any]:
    device, now = device_id(principal), context.clock()
    await _run(
        context,
        lambda connection: transfers.take(
            connection, device, operation=UUID(body.operation_id), kind=body.kind, now=now
        ),
    )
    return {}


@router.post("/v1/device/central-transfers/redeliver", auth="device", right="device")
async def post_transfer_redeliver(context: Context, principal: ActiveDevice, body: RedeliverRequest) -> dict[str, Any]:
    device, now = device_id(principal), context.clock()
    executor = await _run(
        context,
        lambda connection: transfers.redeliver(
            connection,
            device,
            operation=UUID(body.operation_id),
            boot_key=body.boot_key,
            boot_sig=body.boot_sig,
            now=now,
        ),
    )
    hint(executor, "reconcile")
    return {}
