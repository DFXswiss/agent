"""Routes of the platform area (03-api.md sections 4.1 to 4.3).

- `POST /v1/platform/log` (root): append root-signed entries (`agent_hub.platform.log`); after commit the hint
  `decertified` to every newly decertified device and the signal `device.decertified`, for a certified one the signal
  `device.certified`, and a certification or decertification of a device is laid over the stored answer of the platform
  overview (`_lay_over_fleet`); a change of the support roster wakes the job that tells the organizations with a
  release (`agent_hub.support.people`);
- `GET /v1/platform/log` (browser, `user`): `?after=&limit=` gives entries ascending, `head` and `next_after`;
- `GET /v1/platform/enrollments` (root): verified pending enrollments and the platform log (at most
  `paging.CAP_LARGE` entries with `truncated: true` when cut, or one page `?after=&limit=` with `next_after`,
  ADR-086 section 2);
- `GET /v1/platform/waiting` (root): workgroups whose tasks wait for a device the operator must provide
  (`agent_hub.scheduler.waiting`, ADR-075 section 7; at most `WAITING_MAX` workgroups, `truncated: true` when cut);
- `POST /v1/platform/invites`, `GET /v1/platform/invites` (optional `before`/`limit`), `POST
  /v1/platform/invites/{id}/revoke` (browser, `platform:inviter`): platform invitations (`agent_hub.platform.invites`);
- `POST /v1/platform/invites/search` (browser, `platform:inviter`): one page of those whose ID holds a text; it reads
  only, and the text goes in the body so that no log holds it (`agent_hub.events.views`);
- `GET /v1/platform/fleet` (browser, `platform:admin`): every device and VM of the platform with operational data
  only (`agent_hub.platform.fleet`), and the hub's own starts (`hub_starts`, `agent_hub.health.restarts`): the answer
  the hub built outside the request and stored - once at its start and, while platform admins read, kept current -,
  read with the right in one statement (`agent_hub.platform.fleet_store`, `get_fleet`);
- `PUT /v1/platform/devices/{device}/pause` (browser, `platform:operator`): close a device for new sessions or open it
  again (`agent_hub.platform.pause`); after an opening that changed the device the signal `device.pause`, which
  re-runs the scheduler for its workgroups' waiting sessions (`agent_hub.scheduler.signals`);
- `PUT /v1/platform/devices/{device}/vm-class` (browser, `platform:operator`): the class of a device, M6 or M5
  (`agent_hub.platform.vm_class`); after a change the same signal `device.pause`, so waiting sessions follow the class;
- `POST /v1/platform/devices/{device}/retire` (browser, `platform:operator` or, for a device of the organization,
  `org:admin`, feature `device_retirement`): retire a device for good, online or offline (`agent_hub.platform.retire`,
  ADR-1006, ADR-5845); after a retirement that changed the device the hint `decertified` to it, which closes its socket,
  the signal `device.presence` when it ended a connection, and the signal `device.retired` (the
  device-failure sweep at once, then the scheduler);
- `POST /v1/invites/lookup` (anon): lookup of platform and org invitations (`agent_hub.invites.lookup`).

The request bodies are closed (`extra="forbid"`, strict types): an unknown field or a wrong type is
`400 request_invalid` with the pointers of the fields. Database work runs in a worker thread inside one transaction.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from agent_hub import signals, vm_size
from agent_hub.agents import orchestrator
from agent_hub.agents.keys import key_id_of as agent_key_id
from agent_hub.agents.notify import account_change
from agent_hub.auth.fields import B64u64, Uuid7
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device import decisions
from agent_hub.errors import HubError
from agent_hub.events import paging, tally, views
from agent_hub.features import DEVICE_RETIREMENT
from agent_hub.health import restarts
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.invites import lookup as invite_lookup
from agent_hub.jobs import wake
from agent_hub.models import candidate_rows
from agent_hub.monitoring import capacity
from agent_hub.notifications.rules import Notification, publish_rows_async
from agent_hub.ops import COLLECT_JOB
from agent_hub.orgs import logs as org_logs
from agent_hub.platform import (
    enrollments,
    fleet,
    fleet_pages,
    fleet_series,
    fleet_store,
    invites,
    pause,
    retire,
    vm_class,
)
from agent_hub.platform import log as platform_log
from agent_hub.scheduler import waiting as scheduler_waiting
from agent_hub.sessions import work_cap
from agent_hub.stream import presence
from agent_hub.stream.publish import Audience, close_keys, publish
from agent_hub.support import people as support_people
from agent_hub.workgroups.routes import path_id

router = HubRouter()
LOG = logging.getLogger("agent_hub.platform")

INVITE_ID_PATTERN = r"^[A-Za-z0-9_-]{21}[AQgw]$"
KEY_PATTERN = r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$"
TIME_PATTERN = (
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
)
REASON_PATTERN = r"^[^\x00-\x1f\x7f]*[^\x00-\x20\x7f][^\x00-\x1f\x7f]*$"
"""One line with at least one character that is not a space (`common.json#/$defs/placement_pause_reason`)."""
Q_SEQ_PATTERN = r"^(0|[1-9][0-9]{0,15})$"
Q_LIMIT_LOG_PATTERN = r"^([1-9][0-9]{0,2}|1000)$"
DEFAULT_LOG_LIMIT = 200
MAX_LOG_ENTRIES = 1000


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AppendRequest(Closed):
    expected_seq: StrictInt = Field(ge=0, le=2**53 - 1)
    entries: list[Any] = Field(max_length=MAX_LOG_ENTRIES)


class CreateInviteRequest(Closed):
    """`hours` (the hub sets the expiry from its own clock) or, from clients before that, `expires_at`: exactly one."""

    invite_id: StrictStr = Field(pattern=INVITE_ID_PATTERN)
    pk_inv: StrictStr = Field(pattern=KEY_PATTERN)
    kind: Literal["user"]
    hours: StrictInt | None = Field(default=None, ge=1, le=invites.MAX_HOURS)
    expires_at: StrictStr | None = Field(default=None, pattern=TIME_PATTERN)


class EmptyRequest(Closed):
    pass


class PauseRequest(Closed):
    """`paused` true with the operator's `reason` (one line, 1 to `pause.REASON_MAX` characters, not only spaces),
    false without one (`agent_hub.platform.pause`)."""

    paused: bool
    reason: StrictStr | None = Field(default=None, min_length=1, max_length=pause.REASON_MAX, pattern=REASON_PATTERN)


class VmClassRequest(Closed):
    """The class of a device (`agent_hub.platform.vm_class`): a name of the form `agent_hub.vm_size.CLASS_FORMAT` that
    the catalogue holds (`agent_hub.vm_size.CLASSES`, ADR-1085 D16: a new class needs no code change)."""

    vm_class: StrictStr = Field(pattern=vm_size.CLASS_FORMAT.pattern)

    @field_validator("vm_class")
    @classmethod
    def _of_the_catalogue(cls, value: str) -> str:
        if not vm_size.is_class(value):
            raise ValueError("vm_class is no class of the catalogue")
        return value


class DecisionValueRequest(Closed):
    """A value of a decision of the devices (`agent_hub.device.decisions.set_value`, ADR-820): the field (a leaf of
    `decisions.LEAVES`), its value (null withdraws a kind default or a device override) and the scope - the platform,
    one device kind or one device."""

    field: StrictStr = Field(pattern=r"^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31})?$")
    value: StrictBool | StrictInt | StrictStr | None
    scope: Literal["platform", "kind", "device"]
    kind: Literal["platform", "org"] | None = None
    device_id: Uuid7 | None = None


class OperatorRootRequest(Closed):
    """Whether the runner account gets root in the guest VMs of the device; null: the kind default (off) applies."""

    guest_operator_root: StrictBool | None


class RetireRequest(Closed):
    """The `reason` of who retires it (the rule of the pause reason) and `confirm`, the path's device ID again
    (`agent_hub.platform.retire`)."""

    reason: StrictStr = Field(min_length=1, max_length=pause.REASON_MAX, pattern=REASON_PATTERN)
    confirm: Uuid7


class LookupRequest(Closed):
    invite_id: StrictStr = Field(pattern=INVITE_ID_PATTERN)
    lookup_sig: B64u64 | None = None


async def in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    """Run `work(connection)` in a worker thread inside one transaction."""

    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def user_of(principal: Any) -> UUID:
    """The user ID of a browser session (the pipeline guarantees the kind)."""
    user: UUID = principal.principal_id
    return user


@router.post("/v1/platform/log", auth="root", right="root")
async def append_log(body: AppendRequest, context: Context, request: Request) -> dict[str, Any]:
    now = context.clock()
    root = context.config.platform_root_key
    result = await in_transaction(
        context, lambda connection: platform_log.append(connection, root, body.expected_seq, body.entries, now)
    )
    # committed: the next reader of this process finds the state at the new head and verifies nothing (ADR-1300)
    org_logs.PLATFORM_LOGS.put(result.state)
    # committed: the prepared candidate lists of the platform mode are built right after the answer (ADR-1963)
    candidate_rows.moved(platform=1)
    if result.support_due is not None:  # the job tells the organizations with a release at once, one by one (ADR-096)
        support_people.wake_for(result.support_due)
    for device in result.decertified:
        try:  # after commit: a failing fan-out must not turn a stored append into an error (the CLI would retry)
            publish(Audience(kind="device", id=UUID(device)), "decertified", {})
        except Exception:
            LOG.error("platform log: the decertified hint could not be published", exc_info=True)
        signals.emit("device.decertified", device=UUID(device))
    for _seq, entry in result.appended:
        if entry["type"] == "device_certify":
            signals.emit("device.certified", device=UUID(cast(str, entry["device"])))
    for user, agent in result.revoked:
        close_keys(user, [agent_key_id(agent)])
    orchestrator.publish_hints(list(result.hints))
    # last: a slow, failing or cancelled overlay delays and skips nothing above, first of all no end of a revoked key
    if any(entry["type"] in ("device_certify", "device_decertify") for _seq, entry in result.appended):
        await _lay_over_fleet(request, context)
    return {"head": result.head.to_json()}


@router.get("/v1/platform/log", auth="browser", right="user", read_resource="platform.log")
async def get_log(
    context: Context,
    after: Annotated[str | None, Query(pattern=Q_SEQ_PATTERN)] = None,
    limit: Annotated[str | None, Query(pattern=Q_LIMIT_LOG_PATTERN)] = None,
) -> dict[str, Any]:
    start = -1 if after is None else int(after)
    count = DEFAULT_LOG_LIMIT if limit is None else int(limit)

    def read(connection: Any) -> dict[str, Any]:
        # head and entries from one snapshot: an append committed between the two reads must not show up beyond the
        # served head (the browser would refuse the page as a broken chain)
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        head = platform_log.stored_head(connection)
        if head is None:
            raise HubError("not_found")
        rows = platform_log.stored_entries(connection, start, count)
        last = rows[-1][0] if rows else None
        more = last is not None and last < head.seq
        return {
            "entries": [{"seq": seq, "entry": entry} for seq, entry in rows],
            "head": head.to_json(),
            "next_after": last if more else None,
        }

    return await in_transaction(context, read)


@router.get("/v1/platform/enrollments", auth="root", right="root", read_resource="platform.enrollments")
async def get_enrollments(
    context: Context,
    after: Annotated[str | None, Query(pattern=Q_SEQ_PATTERN)] = None,
    limit: Annotated[str | None, Query(pattern=Q_LIMIT_LOG_PATTERN)] = None,
) -> dict[str, Any]:
    root = context.config.platform_root_key
    paged = after is not None or limit is not None
    start = -1 if after is None else int(after)
    count = (DEFAULT_LOG_LIMIT if limit is None else int(limit)) if paged else paging.CAP_LARGE

    def read(connection: Any) -> dict[str, Any]:
        state = org_logs.platform_state(connection, root)
        rows, more = paging.cut(platform_log.stored_entries(connection, start, count + 1), count)
        if more and not paged:
            # an operator CLI older than the paging verifies and extends the whole log: a cut log would give it a wrong
            # head, so it gets a clear refusal instead (ADR-086 section 2, KOR-35)
            raise HubError("request_invalid", detail={"paging_required": True})
        answer: dict[str, Any] = {"enrollments": enrollments.pending(connection, state)}
        answer["log"] = [entry for _seq, entry in rows]
        if paged:
            answer["next_after"] = rows[-1][0] if more else None
        return answer

    return await in_transaction(context, read)


@router.get("/v1/platform/waiting", auth="root", right="root", read_resource="platform.waiting")
async def get_waiting(context: Context) -> dict[str, Any]:
    return await in_transaction(context, scheduler_waiting.waiting)


@router.post("/v1/platform/invites", auth="browser", right="platform:inviter")
async def create_invite(body: CreateInviteRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)

    def work(connection: Any) -> tuple[list[Notification], str]:
        created = invites.create(
            connection,
            user,
            body.invite_id,
            pk_inv=body.pk_inv,
            expires_text=body.expires_at,
            hours=body.hours,
            now=now,
        )
        if not created.new:
            return [], created.expires_at
        # an agent created a platform invitation: the user is told (KOR-24)
        return account_change(connection, user, "invite_created", now, target="platform"), created.expires_at

    rows, expires_at = await in_transaction(context, work)
    await publish_rows_async(context, rows)
    return {"expires_at": expires_at}


@router.get("/v1/platform/invites", auth="browser", right="platform:inviter", read_resource="platform.invites")
async def list_invites(
    context: Context,
    principal: CurrentPrincipal,
    *,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    asked = views.view(sort)
    window = views.window(asked, before, tally.bounded_limit(limit), invites.MAX_LISTED)
    now = context.clock()
    user = user_of(principal)
    return await in_transaction(context, lambda c: invites.listing(c, user, now, window, asked))


@router.post("/v1/platform/invites/search", auth="browser", right="platform:inviter")
async def search_invites(context: Context, principal: CurrentPrincipal, body: views.Search) -> dict[str, Any]:
    asked = views.view(body.sort, body.q)
    window = views.window(asked, body.before, str(body.limit), invites.MAX_LISTED)
    now = context.clock()
    user = user_of(principal)
    return await in_transaction(context, lambda c: invites.listing(c, user, now, window, asked))


@router.post("/v1/platform/invites/{id}/revoke", auth="browser", right="platform:inviter")
async def revoke_invite(id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)
    await in_transaction(context, lambda c: invites.revoke(c, user, id, now))
    return {}


def _fleet_build(context: HubContext, connection: Any, now: datetime) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """One build of the fleet's answer (`agent_hub.platform.fleet_store`) on the builder's connection, inside its
    snapshot: `fleet.overview` with the hub's cap of the ordinary work VMs now (null while `work_vm_one_core` is off,
    the restriction a VM shows), and apart the orgs' own parts of the CI checks (`fleet.CI_PULLS`), which each reader
    gets for its own orgs only (`get_fleet`)."""
    cap = work_cap.work_max_cpus(context.config.features)
    body = fleet.overview(connection, now, context.config.device_online_seconds, cap)
    return body, body.pop(fleet.CI_PULLS)


def fleet_builds(state: Any, context: HubContext) -> fleet_store.Builds:
    """The fleet's builder of the app whose `state` this is (`fleet_store.builds_of`), building with `_fleet_build`."""
    return fleet_store.builds_of(
        state, context.pool, context.clock, lambda connection, now: _fleet_build(context, connection, now)
    )


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _finished(shared: bytes, pulls: bytes, now: datetime, built_at: datetime, outdated: bool) -> bytes:
    """The stored answer (a JSON object) with the hub's own starts (`hub_starts`, counted from the memory of the process
    that serves, `agent_hub.health.restarts`, no statement), the reader's own `ci_pulls` (JSON), the time it was built
    for (`built_at`) and whether it is `outdated` as its last members, written into its last brace: the large shared
    part is never encoded again per reader."""
    stand = f',"built_at":"{format_time(built_at)}","outdated":{"true" if outdated else "false"}}}'.encode()
    own = (b',"hub_starts":', _json(restarts.STATE.served(now)), b',"', fleet.CI_PULLS.encode(), b'":', pulls)
    # one copy of the shared part (a view of it, not a slice)
    return b"".join((memoryview(shared)[:-1], *own, stand))


def _fleet_body(stored: fleet_store.Stored, asked: fleet_pages.Asked | None, now: datetime, outdated: bool) -> bytes:
    """The stored answer for its reader (`_finished`), or the part of it a request asks for (`fleet_pages.cut`) with the
    same last members; a page of `part` names no `hub_starts` (the figures of `part=summary` do)."""
    if asked is None:
        return _finished(stored.answer, stored.pulls, now, stored.built_at, outdated)
    own: dict[str, Any] = {"built_at": format_time(stored.built_at), "outdated": outdated}
    if asked.page.part in (None, fleet_pages.SUMMARY, fleet_pages.OVERVIEW):
        own["hub_starts"] = restarts.STATE.served(now)
    return fleet_pages.cut(stored.view, asked, stored.orgs, own)


@router.get("/v1/platform/fleet", auth="browser", right="platform:admin", read_resource="platform.fleet")
async def get_fleet(
    context: Context,
    principal: CurrentPrincipal,
    request: Request,
    *,
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    device: str | None = None,
    presence: str | None = None,
    kind: str | None = None,
    attention: str | None = None,
    sort: str | None = None,
    direction: Annotated[str | None, Query(alias="dir")] = None,
    q: str | None = None,
    group: str | None = None,
    state: str | None = None,
) -> Response:
    """Every caller's right is checked on its own, in the statement that reads the stored answer
    (`fleet_store.read`): the hub builds the answer outside the request and stores it with the time it was built for
    (ADR-1191 sections 4 and 7), and every reader gets what the database holds at once, never waiting for a build. The
    hub builds once when it starts serving, and a platform admin's read asks the app's builder for the next build and
    keeps the answer current for `fleet_store.KEEP_SECONDS` (`fleet_store.Builds.ask`): a reader who polls every 15 s
    gets an answer at most `fleet_store.REFRESH_SECONDS` and one build old; without a reader nothing is built. While no
    answer of this release's form is stored (`fleet_store.FORM`), and while the part asked for shows a listed device, or
    a number it moves, that changed since the build without the change laid over the answer (`fleet_pages.misses`), the
    reader gets `503 unavailable` with `Retry-After: 1` and its read has asked for the next build. The answer names the
    time it was built for (`built_at`) and is `outdated` - logged once per stored answer - when that is more than
    `fleet_store.OUTDATED_SECONDS` before the request: the first read after a pause in reading gets the answer stored
    last so, and asks for a build at once. What a platform operator changes through the hub - the pause, the class and
    the retirement of a device - the hub stores beside the answer before it answers the change (`_lay_over_fleet`), and
    it is laid over the answer here (`fleet_pages.View`): whoever changed it never sees the value from before. The head,
    repository
    and pull request of a CI check go only to a reader who is an active member of the check's org
    (`fleet_pages.Index.pulls`, the reader's orgs read in the same statement): never to another platform admin. The
    process keeps the bytes of the answer it read last, and the statement sends them again only for a newer answer
    (`fleet_store.Copies`).

    With `limit` or `part` a part of the same stored answer (`fleet_pages`); `part=queue` reads the device's own report
    instead, with the same right, and `part=orgs` the memberships of a device the stored answer lists."""
    user = user_of(principal)
    asked = fleet_pages.asked(
        part=part,
        before=before,
        limit=limit,
        device=device,
        presence=presence,
        kind=kind,
        attention=attention,
        sort=sort,
        dir=direction,
        q=q,
        group=group,
        state=state,
    )
    if asked is not None and asked.page.part == fleet_pages.QUEUE:
        queue = await asyncio.to_thread(fleet_pages.queue, context.pool, user, asked, context.clock())
        return Response(_json(queue), media_type="application/json")
    copies = fleet_store.copies_of(request.app.state)
    stored = await asyncio.to_thread(fleet_store.read, context.pool, user, copies, asked)
    builds = fleet_builds(request.app.state, context)
    builds.ask()
    if stored is None:
        raise HubError("unavailable", headers={"Retry-After": "1"})
    now = context.clock()
    outdated = now - stored.built_at > timedelta(seconds=fleet_store.OUTDATED_SECONDS)
    if outdated and builds.logged != stored.built_at:
        builds.logged = stored.built_at
        LOG.warning("fleet: the stored answer is outdated, it was built for %s", format_time(stored.built_at))
    if asked is not None and asked.page.part == fleet_pages.ORGS:
        own = {"built_at": format_time(stored.built_at), "outdated": outdated}
        orgs = await asyncio.to_thread(fleet_pages.orgs_page, context.pool, stored.view, asked, own)
        return Response(_json(orgs), media_type="application/json")
    body = await asyncio.to_thread(_fleet_body, stored, asked, now, outdated)
    return Response(body, media_type="application/json")


async def _lay_over_fleet(request: Request, context: HubContext) -> None:
    """After the commit of a change of a device (an operator's, or a certification in the platform log): the stored
    answer of `GET /v1/platform/fleet` shows it at once (`fleet_store.lay`). A failure is logged and never turns the
    stored change into an error; the reads then find that the answer misses the change and serve nothing that shows the
    device until the next build has it (`fleet_store.read`). A route calls it last, after everything else that follows
    its commit: the end of revoked keys, hints, signals and notifications never wait for it. The items of the
    operations page follow in their job, woken here (ADR-4753)."""
    wake(COLLECT_JOB)
    try:
        await asyncio.to_thread(fleet_store.lay, context.pool, fleet_store.copies_of(request.app.state))
    except Exception:
        LOG.error("fleet: a device's change could not be laid over the stored answer", exc_info=True)


@router.put("/v1/platform/devices/{device}/pause", auth="browser", right="platform:operator")
async def put_device_pause(
    device: str, body: PauseRequest, context: Context, principal: CurrentPrincipal, request: Request
) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)
    device_id = path_id(device)
    answer = await in_transaction(
        context, lambda c: pause.set_pause(c, user, device_id, paused=body.paused, reason=body.reason, now=now)
    )
    if answer["changed"] and not body.paused:
        # after commit: the waiting sessions of the device's workgroups may go there now
        signals.emit("device.pause", device_id=device_id)
    if answer["changed"]:
        await _lay_over_fleet(request, context)
    return answer


@router.put("/v1/platform/devices/{device}/vm-class", auth="browser", right="platform:operator")
async def put_device_vm_class(
    device: str, body: VmClassRequest, context: Context, principal: CurrentPrincipal, request: Request
) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)
    device_id = path_id(device)
    answer = await in_transaction(
        context, lambda c: vm_class.set_class(c, user, device_id, vm_class=body.vm_class, now=now)
    )
    if answer["changed"]:
        # after commit: the waiting sessions of the device's workgroups are placed by the new class
        signals.emit("device.pause", device_id=device_id)
        await _lay_over_fleet(request, context)
    return answer


@router.put("/v1/platform/decisions", auth="browser", right="platform:operator")
async def put_platform_decision(
    body: DecisionValueRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    """A platform operator sets a decision of the devices for the platform, a kind or a device (ADR-820)."""
    now = context.clock()
    user = user_of(principal)
    device_id = None if body.device_id is None else UUID(body.device_id)
    answer = await in_transaction(
        context,
        lambda c: decisions.set_value(
            c,
            user,
            field=body.field,
            value=body.value,
            scope=body.scope,
            kind=body.kind,
            device_id=device_id,
            now=now,
        ),
    )
    if answer["changed"] and device_id is not None:
        publish(Audience(kind="device", id=device_id), "reconcile", {})  # the device takes it at once
    return answer


@router.get("/v1/platform/fleet/series", auth="browser", right="platform:admin", read_resource="platform.fleet_series")
async def get_fleet_series(
    context: Context, principal: CurrentPrincipal, range_id: str | None = Query(default=None, alias="range")
) -> Response:
    """The load and the work of the whole platform per step of the range, from the stored steps (ADR-3035,
    `fleet_series` module docstring)."""
    user, window = user_of(principal), capacity.parse_window(range_id, context.clock())

    def work(connection: Any) -> dict[str, Any]:
        fleet.require_admin(connection, user)
        return fleet_series.platform_series(connection, cast(str, range_id), window)

    return JSONResponse(await in_transaction(context, work))


@router.get(
    "/v1/platform/fleet/{device}/series",
    auth="browser",
    right="platform:admin",
    read_resource="platform.fleet_device_series",
)
async def get_fleet_device_series(
    device: str,
    context: Context,
    principal: CurrentPrincipal,
    range_id: str | None = Query(default=None, alias="range"),
) -> Response:
    """The CPU, memory and disk use and the load figure of one runner device per step of the range, from the stored
    steps (ADR-3035, `fleet_series` module docstring)."""
    user, device_id = user_of(principal), path_id(device)
    window = capacity.parse_window(range_id, context.clock())

    def work(connection: Any) -> dict[str, Any]:
        fleet.require_admin(connection, user)
        return fleet_series.device_series(connection, device_id, cast(str, range_id), window)

    return JSONResponse(await in_transaction(context, work))


@router.put("/v1/orgs/{org}/devices/{device}/operator-root", auth="browser", right="org:admin")
async def put_device_operator_root(
    org: str, device: str, body: OperatorRootRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    """An organisation's admin sets operator root in the guest VMs of one device of the organisation (ADR-820)."""
    now = context.clock()
    user = user_of(principal)
    org_id, device_id = path_id(org), path_id(device)
    answer = await in_transaction(
        context,
        lambda c: decisions.set_operator_root(c, user, org_id, device_id, body.guest_operator_root, now=now),
    )
    if answer["changed"]:
        publish(Audience(kind="device", id=device_id), "reconcile", {})
    return answer


@router.post(
    "/v1/platform/devices/{device}/retire",
    auth="browser",
    right=("platform:operator", "org:admin"),
    feature=DEVICE_RETIREMENT,
)
async def post_device_retire(
    device: str, body: RetireRequest, context: Context, principal: CurrentPrincipal, request: Request
) -> dict[str, Any]:
    """Retire the device in one transaction, then the hints and the signal (`agent_hub.platform.retire`). The work on
    the device ends outside the request, by the signal."""
    now = context.clock()
    user = user_of(principal)
    device_id = path_id(device)
    root = context.config.platform_root_key
    online = context.config.device_online_seconds
    done = await in_transaction(
        context,
        lambda c: retire.retire(
            c, user, device_id, reason=body.reason, confirm=body.confirm, root=root, now=now, online_seconds=online
        ),
    )
    if done.answer["changed"]:
        try:  # after commit: a failing fan-out must not turn a stored retirement into an error
            publish(Audience(kind="device", id=device_id), "decertified", {})
            for key_device in done.key_hints:  # the revoked DFX keys and their issuer, as `models.jobs.keys_pass`
                publish(Audience(kind="device", id=key_device), "reconcile", {})
        except Exception:
            LOG.error("device retire: the hints could not be published", exc_info=True)
        if done.disconnected:  # as the end of a socket (`stream.service`): in a thread, before the sweep's signal
            await asyncio.to_thread(presence.announce_presence, device_id, False)
        signals.emit("device.retired", device_id=device_id)
        await _lay_over_fleet(request, context)
        try:  # last: a page that reads its list again by this frame finds the change in the stored fleet answer
            retire.announce(device_id, done.viewers)
        except Exception:
            LOG.error("device retire: the open pages could not be told", exc_info=True)
    return done.answer


@router.post("/v1/invites/lookup", auth="anon", right="anon")
async def lookup_invite(body: LookupRequest, context: Context) -> dict[str, Any]:
    now = context.clock()
    return await in_transaction(context, lambda c: invite_lookup.lookup(c, body.invite_id, now, body.lookup_sig))
