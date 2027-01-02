"""Routes of the requests area (03-api.md sections 4.1, 4.10 and 6.1).

| Route | Right |
|---|---|
| `GET /v1/me/devices` | `user`: the devices eligible for the user's device requests and `CK` |
| `POST /v1/device-requests` | `user`, the device in `GET /v1/me/devices`; with `org_id` an admin of that org |
| `GET /v1/device-requests/{id}` | `owner`: the user of the request |
| `GET /v1/device/requests/{id}` | `device_addressed` |
| `POST /v1/device/requests/{id}/responses` | `device_addressed` |
| `POST /v1/device/requests/{id}/picture` | `device_addressed` |
| `POST /v1/device/requests/{id}/release-review` | `device_addressed` |
| `POST /v1/device/sign-in-places` | `device_eligible`: which automatic sign-ins may run (`places`) |

`POST /v1/device/requests/{id}/person-act` is a route of the acts of a person on GitHub (`agent_hub.personacts`).

A request of `POST /v1/device-requests` that signs an account of the person's own in at its provider
(`store.PERSON_SIGNINS`: `mailbox.signin`, `telegram.signin`; ADR-4749 section 4), root or follow-up, is stored only for
the person's own sign-in or the person's agent that is active and has full access inside the transaction
(`agents.fullaccess.require_active_full`, ADR-4880): `403 forbidden` for an agent of a session and every other caller,
`401 key_revoked` for a revoked agent. The person is told at once, as of every device request of an agent.

`GET /v1/me/devices` lists one item per device and org with the workgroups that make the device eligible, its
presence, the features it announced on its last live-channel connection (`agent_hub.device.features`) and the
purposes it can serve (`can`); with the query `purpose` (and `org`, `wg`, `task`) the hub orders the rows for that
purpose and names the `preferred` device (`agent_hub.requests.purposes`, E-58: no client chooses a device itself); for
a subscription purpose (`purposes.ORG_KEY_PURPOSES`, `program_login` of the second program's login included) with
`org` of an active admin of it the rows of that organization are the devices that hold its credential key
(`eligibility.HOLDERS`, ADR-1892; for `program_login` the same devices, ADR-1882 amendment of 2026-12-23),
the devices `POST /v1/device-requests` admits there.
With `before` or `limit` one page of the rows in the same order with `next_before` and `total` (exact, all rows of the
list), and `preferred` whatever the page holds. A
malformed query is `400 request_invalid`, `org`, `wg` or `task` without `purpose` too (and the purpose
`pull_status`, which no device serves any more: the hub keeps the state of pull requests itself, ADR-1137, ADR-1316); a
task the caller cannot read is `404 not_found`. The rules of requests live in `agent_hub.requests.store`.
After the commit a new request sends the hint `request {request_id}` to its device (after `reconcile {}` when it
replaced an active request, so the runner drops the replaced flow), a new response the browser frame
`device_response {request_id, seq}` to the user's browsers. Reads are read-logged by the pipeline. The picture of a
check for humans never goes into a stored response: the device posts it to `.../picture`, the unlogged relay of
`agent_hub.requests.store` (ADR-100 amendment of 2026-12-12), and `GET /v1/device-requests/{id}` names it as `picture`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.agents.fullaccess import require_active_full
from agent_hub.agents.identity import actor
from agent_hub.agents.notify import account_change
from agent_hub.central import store as central
from agent_hub.db import snapshot
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.features import ORG_PROGRAM_SUBSCRIPTIONS, ORG_SUBSCRIPTIONS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications.rules import Notification, publish_rows_async
from agent_hub.orgs import rights
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.personacts import store as personacts
from agent_hub.personacts.outcomes import OUTCOMES as ACT_OUTCOMES
from agent_hub.pulls import told
from agent_hub.release import review
from agent_hub.requests import device_list, places, purposes, store
from agent_hub.stream.publish import Audience, hint, publish
from agent_hub.vnc.routes import require_computer

router = HubRouter()
UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"


class EnvelopeBody(BaseModel):
    """A body with one envelope (form checked by the store)."""

    model_config = ConfigDict(extra="forbid")
    envelope: dict[str, Any]


class ResponseBody(EnvelopeBody):
    """Body of `POST /v1/device/requests/{id}/responses`: with the final answer to a `github.release_review` or a
    `github.person_act` its outcome as a plain code (ADR-1821 section 7, ADR-3726), since the hub cannot open the
    answer; refused for every other kind."""

    outcome: (
        Literal[
            "given",
            "review_not_connected",
            "review_no_access",
            "review_refused",
            "review_stale",
            "review_invalid",
            "review_unreachable",
            "review_facts_missing",
            "done",
            "act_not_connected",
            "act_no_access",
            "act_refused",
            "act_stale",
            "act_invalid",
            "act_unclear",
        ]
        | None
    ) = None


class EmptyBody(BaseModel):
    """A body without fields."""

    model_config = ConfigDict(extra="forbid")


class SignInBody(BaseModel):
    """One automatic sign-in the device holds: a login a person asked for, or a renewal of its own."""

    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=UUID_PATTERN)]
    kind: Literal["request", "renewal"]
    running: Annotated[bool, Field(strict=True)]


class AfterBody(BaseModel):
    """The last sign-in of the part before."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["request", "renewal"]
    id: Annotated[str, Field(pattern=UUID_PATTERN)]


class PlacesBody(BaseModel):
    """Body of `POST /v1/device/sign-in-places`: every sign-in the device holds, and its free memory, null where it
    cannot measure it; `after` and `more` only for a list that takes several reports (`places.Part`)."""

    model_config = ConfigDict(extra="forbid")
    memory_available_mib: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)] | None
    sign_ins: Annotated[list[SignInBody], Field(max_length=places.MOST)]
    after: AfterBody | None = None
    more: Annotated[bool, Field(strict=True)] = False


class RequestBody(EnvelopeBody):
    """Body of `POST /v1/device-requests`: the envelope, for a company identity the organization, and the slot of a
    root (KOR-73: the subscription a `claude.login` or a `program.login` fills; roots of different slots run side by
    side)."""

    org_id: Annotated[str, Field(pattern=UUID_PATTERN)] | None = None
    slot: Annotated[str, Field(pattern=UUID_PATTERN)] | None = None


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


def _path_id(text: str) -> UUID:
    found = parse_id(text)
    if found is None:
        raise HubError("not_found")
    return found


def _query_id(value: str | None, name: str) -> str | None:
    """An optional UUID of the query (`request_invalid` naming it when malformed)."""
    if value is None:
        return None
    found = parse_id(value)
    if found is None:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return str(found)


@router.get("/v1/me/devices", auth="browser", right="user", read_resource="me.devices")
async def get_my_devices(
    context: Context,
    principal: CurrentPrincipal,
    *,
    purpose: str | None = None,
    org: str | None = None,
    wg: str | None = None,
    task: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    user, now, window = user_id(principal), context.clock(), context.config.device_online_seconds
    if purpose is not None and purpose not in purposes.PURPOSES:
        raise HubError("request_invalid", detail={"pointers": ["/purpose"]})
    org_id, wg_id, task_id = _query_id(org, "org"), _query_id(wg, "wg"), _query_id(task, "task")
    if purpose is None and (org_id, wg_id, task_id) != (None, None, None):
        raise HubError("request_invalid", detail={"pointers": ["/purpose"]})
    wanted = None
    if before is not None or limit is not None:
        wanted = ordered.Wanted(None, ordered.size(limit), before)

    def chosen(connection: Any) -> tuple[device_list.Scope, device_list.Choice | None]:
        if purpose is None:
            return device_list.Scope(user), None
        org_purpose = purpose in purposes.ORG_KEY_PURPOSES and context.config.features.enabled(ORG_SUBSCRIPTIONS)
        # ADR-1892: an active admin's login of the organization's subscription goes to a device of its key; the login of
        # the organization's subscription of the second program goes to the devices of its key, as that of its
        # first-program subscriptions (ADR-1882 amendment of 2026-12-23)
        holders = org_purpose and org_id is not None and rights.can(connection, user, rights.ORG_ADMIN, org_id=org_id)
        first = None if task_id is None else purposes.task_device(connection, user, UUID(task_id))
        root = context.config.platform_root_key
        central_ids = frozenset(str(found) for found in central.serving(connection, root, central.REQUESTS))
        scope = device_list.Scope(user, None if org_id is None else UUID(org_id), holders=holders)
        return scope, device_list.Choice(purpose, wg_id, first, central_ids)

    def work() -> dict[str, Any]:
        # the check of a right may write (a support person's first access), so it is no part of the rows' snapshot
        with context.pool.connection() as connection, connection.transaction():
            scope, choice = chosen(connection)
        return snapshot.read(
            context.pool, lambda connection: device_list.answer(connection, scope, now, window, wanted, choice=choice)
        )

    return await asyncio.to_thread(work)


@router.post("/v1/device-requests", auth="browser", right="user")
async def post_request(context: Context, principal: CurrentPrincipal, body: RequestBody) -> dict[str, Any]:
    user, now = user_id(principal), context.clock()
    org = None if body.org_id is None else UUID(body.org_id)
    slot = None if body.slot is None else UUID(body.slot)

    def admit(connection: Any) -> None:
        # a sign-in of the person's own account (`store.PERSON_SIGNINS`, ADR-4749 section 4): the person's own sign-in,
        # or the person's agent that is active and has full access now, held until this transaction ends (ADR-4880)
        if principal.kind == "agent":
            require_active_full(connection, principal)
        elif principal.kind != "session":
            raise HubError("forbidden")

    def work(connection: Any) -> tuple[store.Created, list[Notification]]:
        sender = actor(principal)  # the user's own-identity agent signs as itself (ADR-082)
        created = store.create_request(
            connection,
            user,
            body.envelope,
            now,
            org_id=org,
            sender=UUID(sender.id),
            slot=slot,
            root_key=context.config.platform_root_key,
            kinds=store.request_kinds(context.config.features),
            org_subscriptions=context.config.features.enabled(ORG_SUBSCRIPTIONS),
            org_program_subscriptions=context.config.features.enabled(ORG_PROGRAM_SUBSCRIPTIONS),
            admit=admit,
        )
        require_computer(principal, created.row)
        if created.replayed:
            return created, []
        # an agent sent a device request (e.g. connect GitHub): the user is told (KOR-24)
        target = created.row.device_id
        return created, account_change(connection, user, "device_request", now, target=target)

    created, notices = await _in_transaction(context, work)
    await publish_rows_async(context, notices)
    if created.replaced:
        hint(created.row.device_id, "reconcile", {})
    if not created.replayed:
        hint(created.row.device_id, "request", {"request_id": str(created.row.id)})
    answer: dict[str, Any] = {"request_id": str(created.row.id), "state": created.row.effective_state(now)}
    if created.replayed:
        answer["replayed"] = True
    return answer


@router.get("/v1/device-requests/{id}", auth="browser", right="owner", read_resource="device_request")
async def get_request(context: Context, principal: CurrentPrincipal, id: str) -> dict[str, Any]:
    user, request_id, now = user_id(principal), _path_id(id), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        view = store.user_view(connection, user, request_id, now)
        found = store.load(connection, request_id)
        return {**view, "waits": None if found is None else places.waits(connection, found, now)}

    return await _in_transaction(context, work)


@router.post("/v1/device/sign-in-places", auth="device", right="device_eligible")
async def post_sign_in_places(context: Context, principal: ActiveDevice, body: PlacesBody) -> dict[str, Any]:
    """The automatic sign-ins the device holds and its free memory; the answer says which of them may run
    (`agent_hub.requests.places`). After the commit the browsers of a person whose login moved in the queue hear it."""
    device, now = device_id(principal), context.clock()
    listed = {item.id: places.SignIn(UUID(item.id), item.kind, item.running) for item in body.sign_ins}
    part = places.Part(None if body.after is None else (body.after.kind, UUID(body.after.id)), body.more)
    answers, told_people = await _in_transaction(
        context, lambda c: places.report(c, device, list(listed.values()), body.memory_available_mib, now, part=part)
    )
    for told_person in told_people:
        data = {"request_id": str(told_person.request), "seq": told_person.seq, "place": told_person.place}
        publish(Audience("user", told_person.user), "device_response", data)
    return {"places": answers}


@router.get("/v1/device/requests/{id}", auth="device", right="device_addressed", read_resource="device.request")
async def get_device_request(context: Context, principal: ActiveDevice, id: str) -> dict[str, Any]:
    device, request_id, now = device_id(principal), _path_id(id), context.clock()
    root = context.config.platform_root_key
    return await _in_transaction(context, lambda c: store.device_fetch(c, device, request_id, now, root_key=root))


@router.post("/v1/device/requests/{id}/responses", auth="device", right="device_addressed")
async def post_response(context: Context, principal: ActiveDevice, id: str, body: ResponseBody) -> dict[str, Any]:
    device, request_id, now = device_id(principal), _path_id(id), context.clock()
    root = context.config.platform_root_key

    def work(connection: Any) -> store.Responded:
        def settle(row: store.RequestRow, final: bool) -> None:
            if body.outcome is None:
                return
            taken = {review.KIND: review.OUTCOMES, personacts.KIND: ACT_OUTCOMES}.get(row.kind, frozenset())
            if body.outcome not in taken or not final:
                raise HubError("request_invalid", detail={"pointers": ["/outcome"]})
            keep = review.record if row.kind == review.KIND else personacts.record
            keep(connection, row.id, body.outcome, now)

        return store.add_response(connection, device, request_id, body.envelope, now, root_key=root, settle=settle)

    responded = await _in_transaction(context, work)
    if body.outcome is not None:
        told.outdated()  # after the commit: the act or the review made the facts of its pull request old
    if responded.stored:
        data = {"request_id": str(request_id), "seq": responded.seq}
        publish(Audience("user", responded.user_id), "device_response", data)
    return {}


@router.post("/v1/device/requests/{id}/picture", auth="device", right="device_addressed")
async def post_picture(context: Context, principal: ActiveDevice, id: str, body: EnvelopeBody) -> dict[str, Any]:
    """The picture of a check for humans into the unlogged relay (`agent_hub.requests.store.post_picture`); the
    `verify` response the device sends next tells the requester's browsers (`device_response`)."""
    device, request_id, now = device_id(principal), _path_id(id), context.clock()
    root = context.config.platform_root_key
    await _in_transaction(
        context, lambda c: store.post_picture(c, device, request_id, body.envelope, now, root_key=root)
    )
    return {}


@router.post("/v1/device/requests/{id}/release-review", auth="device", right="device_addressed")
async def ask_release_review(context: Context, principal: ActiveDevice, id: str, body: EmptyBody) -> dict[str, Any]:
    """Whether the central executor may write the GitHub approval of a `github.release_review` now, judged from the
    hub's database alone (`agent_hub.release.review.ask`, ADR-1821 section 7)."""
    device, request_id, now = device_id(principal), _path_id(id), context.clock()
    root = context.config.platform_root_key

    def work(connection: Any) -> dict[str, Any]:
        row = store.asked_write(connection, device, request_id, now, kinds=(review.KIND,), root_key=root)
        return review.ask(connection, row.id, now)

    return await _in_transaction(context, work)
