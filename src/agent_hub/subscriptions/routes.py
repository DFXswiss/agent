"""Routes of the subscriptions area (03-api.md sections 4.8 and 6.1; ADR-090).

| Route | Right |
|---|---|
| `GET /v1/me/subscriptions` | `user`: own subscriptions with reading and state (`store.rows_for`), `shared` (ADR-703) |
| `GET /v1/me/subscriptions?list=one` | `user`: those of both providers in one shape (`onelist`, PR-3381) |
| `GET /v1/me/subscriptions/usage` | `user`: who used how much (`usage.answer`, ADR-103), a span ordered |
| `GET /v1/me/subscriptions/summary` | `user`: the figures of "My subscriptions" (`summary`, ADR-091 §3e) |
| `GET /v1/me/subscriptions/usage/hours` | `user`: the tokens per hour (`hours.answer`, SUB-HOURS) |
| `GET /v1/orgs/{org}/usage/hours` | `org:member`: a workspace's tokens per hour (`tokens.answer`, ADR-896 §8) |
| `GET /v1/orgs/{org}/usage/cache` | `org:member`: a workspace's prompt cache measurement (`cache.of_org`) |
| `GET /v1/sessions/{session}/cache` | `task:read`: a session's prompt cache measurement (`cache.of_session`) |
| `GET /v1/subscriptions/{id}` | `user`: an own subscription record |
| `GET /v1/subscriptions/{id}/limits` | `user`: the history of an own record's limits (`refusals.answer`, SUB-LIMITS) |
| `PUT /v1/subscriptions/{id}` | `user`: an own subscription (the primary record only with its `use`) |
| `DELETE /v1/subscriptions/{id}` | `user`: an own subscription record (also the primary one) |
| `PUT /v1/subscriptions/{id}/addresses` | `user`: the record's addresses for members (`addresses`, ADR-1892 §6c) |
| `GET /v1/device/subscriptions?owner_id=&kind=` | `device_eligible`: the metadata of the owner's subscriptions |
| `GET /v1/device/subscriptions/{id}` | `device_eligible`: the device holds the owner's `CK` |
| `GET /v1/device/subscription-addresses?owner_id=` | `device_eligible`: the addresses the measuring device writes |
| `PUT /v1/device/subscriptions/{id}/addresses` | `device_eligible`: the same, written by the measuring device |
| `PUT /v1/device/subscriptions/{id}` | `device_eligible`: a `claude.login` of the owner, a re-seal or a renewal |
| `POST /v1/device/renewal-claims` | `device_eligible`: the elected device claims a renewal |

While the switch `urgency_quota_pause` is on, the summary also names `urgency_holds` (ADR-1148 section 7 point 3,
`agent_hub.urgency.store.summary_holds`), read in the transaction of the answer; switched off the field is absent and
the rule is not asked. Its field `overview` is the row the job `subscriptions.overview` keeps for the caller
(`agent_hub.subscriptions.overview`, ADR-4570), absent without a fresh one. The request itself reads and computes no
figure: it leaves an order or fetches the answer of one (`agent_hub.subscriptions.orders`). So do the two reads of the
token use per hour (`_hours`), of which the workspace's checks the membership in every request, and the caller's own,
before it hands out an answer, that the caller may still see all it shows. A page of the hours from before
SUB-HOURS-ORDER, which names no order but `partial`, is told to repeat its request (`429 rate_limited`) and gets the
figures with its repetition (`_unnamed`, PR-3672). None of these three
reads waits for the disk: an answer holds no figure whose read is not on the disk yet, so its audit row commits without
waiting (`ANSWERED`, ADR-063 section 3 as amended on 2026-12-28), and whether an order's reads are on the disk is known
from memory (`orders.durable`).
While the switch `multi_agent` is on, the summary also has a row of the caller's own subscription login of the second
agent program (`summary.program_rows`); switched off it is not read.

A browser write is signed by the caller's identity or the caller's own-identity agent (ADR-082 section 9.5) and sealed
under the caller's current `CK` epoch (`agent_hub.credentials.records.put_identity` with the kind of its header): a
new record is never primary. `use` (optional) replaces the plaintext mirror of the record's sealed use
(`store.set_use`; ADR-090 section 3); without it the mirror stays. A write of a person's primary record names `use`:
its owner chooses whom it serves, as for every other subscription, and the record loses its mark in the same
transaction (`_released`, ADR-1882 as amended on 2026-12-28). Without `use` it stays `403 forbidden` (its other content
is written through `PUT /v1/me/credentials/{kind}`, whose body form the deployed clients know). Reads and
deletes of a record that is not the caller's are `404 not_found`.

The routes by ID and the lists serve the subscriptions of both providers with the same rights and forms (ADR-1882,
amendments of 2026-12-24 and 2026-12-27): every active admin of an organization reads, renames, logs out and removes
each of its subscriptions, its primary one of the second provider included, and a person reads and removes the own ones
by their ID, whatever the provider (`orgowned.manageable`). A person may hold up to `records.MAX_SUBSCRIPTIONS` of
each, a new one never primary, with `use`. The switch
`org_program_subscriptions` guards one act alone, the creation of a further one of an organization, on the browser's and
the device's `PUT`, at a `program.login`
(`agent_hub.requests.store.create_request`) and at the move of a person's own login to an organization that holds a
primary one (`orgowned.start_transfer`, `orgowned.put_item`); while `multi_agent` is off these records are
unknown here, except to the deletion, which stays possible at any time. A device writes a further one while answering an
active `program.login` whose `slot` names it - the primary one through `PUT /v1/device/credentials/{owner}/{kind}` - or
without a request by the rules below.

A device writes a user's further subscription while answering an active `claude.login` of that user
(`request_id`, `agent_hub.requests.store.authorizes_write`), or - without `request_id` - **re-seals** or **renews**
one (ADR-090 section 1, ADR-092 section 2): the stored record is a non-primary subscription of the owner and either
lies under an older epoch than the owner's current `CK` epoch, or the device is the one that measures the owner now
(`agent_hub.usage.polling.polls_for`, the rule of the `quota` items), or the device wrote the stored version itself
(it finishes a renewal it started before the measuring duty moved) - the last one only while the measurement of the
owner is not central: once a central executor that takes the measurement is eligible for the owner
(`polling.central_for`, ADR-538 section 6, step P2), a renewal is written by the measuring device or by another central
executor that takes the measurement (it writes a renewal handed to it, or finishes its own renewal after the duty moved
to another executor; `expected_version` keeps a stale write out), and a platform device that is no such executor hands
it to the central executor instead (`agent_hub.central.renewals`); a device of an
organization keeps this way (the recorded exception of ADR-538 section 6 until D-538-1); the new version is under the
current epoch (checked by `put_identity`). Anything else is `403 forbidden`, as is a write of a device that is not
eligible for the owner's `CK` and, for both programs, a login that would create a removed record again
(`records.removed`). A device read needs the same eligibility (`404 not_found` otherwise, also for a
malformed or missing `owner_id`); only the list clears the device's change notice of the owner and the `kind` it asked
for (`claude_subscription` without one) up to the time it read (it shows every record of the owner of that kind).

After a committed change the noticed devices get `credentials {owner_id}`; a write or delete by the caller's agent
writes the account notification `credential_changed` (target: the kind of the record). A stored or removed further
subscription keeps, in its transaction, the open decision of the sessions it concerns, which the hub makes right after
the answer (`_decide_again`, `agent_hub.models.pending`, ADR-1191 section 4). A login - by a browser or the agent tool
every new version that says neither that the login stayed (`same_login`) nor that it ended (`logout`), by a device one
that answers a request or, made by the platform itself, names the account's `address` - continues the tasks it serves
that wait for an access (`_continue_tasks`, `agent_hub.sessions.model_retry`, ADR-079): of an organization's
subscription the hosted orchestrators of its members, of a person's the owner's tasks. So does a write whose `use`
releases the record to the pool, an organization or its person for the first time (`store.releases_further`), also when
the login stayed, and a transfer after which the record serves someone it did not serve before (`store.serves`). A new
name, note or mailbox, a use that releases it no further, a logout, a device's renewal, a re-seal and the repeat of a
stored item continue none. The version a logout stored is kept (`records.LOGGED_IN`): until a login is stored the record
counts for no task that waits for an access, also not for one that reports its failure after the logout.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from agent_hub.agents.notify import account_change
from agent_hub.agents.scope import session_paired
from agent_hub.analysis.reads import period
from agent_hub.central.renewals import may_hand_over
from agent_hub.central.store import measuring
from agent_hub.credentials import claims, notices, orgkas, records, renewal
from agent_hub.credentials.eligibility import holds, is_org, writes_for
from agent_hub.credentials.given import Addresses, OwnerAddressBody, given
from agent_hub.credentials.routes import Signature, bind_scheduler, sig_bytes, user_author
from agent_hub.crypto.encoding import b64u_decode, format_time
from agent_hub.db import snapshot
from agent_hub.db.pool import single
from agent_hub.device.features import PROGRAM_PERSONAL, outdated_devices
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import ordered, views
from agent_hub.features import (
    MULTI_AGENT,
    ORG_PROGRAM_SUBSCRIPTIONS,
    ORG_SUBSCRIPTIONS,
    URGENCY_QUOTA_PAUSE,
    WORKSPACE_USAGE,
)
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.readlog import DEFERRED_KEY, Deferred
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.models import candidate_rows, listnames, pending
from agent_hub.notifications.rules import Notification, publish_rows_async
from agent_hub.orgs import rights
from agent_hub.orgs.logs import platform_state
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.requests.store import SUBSCRIPTION_LOGINS, authorizes_write, bind_record, bound_record, login_record
from agent_hub.sessions import model_retry
from agent_hub.sessions.effects import Effects
from agent_hub.subscriptions import (
    accounts,
    addresses,
    cache,
    checks,
    choice,
    hours,
    onelist,
    orders,
    orgowned,
    overview,
    refusals,
    store,
    summary,
    tokens,
    usage,
    usagedays,
)
from agent_hub.urgency import store as urgency
from agent_hub.usage import polling
from agent_hub.workgroups.routes import path_id

router = HubRouter()
MAX_SAFE_INTEGER = 2**53 - 1
UUID7 = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
Uuid = Annotated[str, Field(pattern=UUID7)]
Version = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_INTEGER)]
KIND = records.SUBSCRIPTION
PROGRAM_KINDS = records.ORG_PRIMARY_KINDS
"""The kinds of the second program's subscriptions an organization holds, served here beside `KIND`."""
ORDER_NEW = "new"
"""`order` of the first request of who used how much (SUB-USAGE-ORDER): the client fetches the figures later."""
REPEAT_AFTER_S = 1
"""How soon a client that names no order repeats its request for a chosen span."""
ANSWERED = frozenset({200})
"""The statuses of an ordered read whose row commits without waiting for the disk: its answer names an order and no
figure, or hands out an answer whose order's reads are on the disk (`agent_hub.http.readlog.Deferred`). A refusal
(`403`, `404`, `400`) commits as before."""
TOLD_TO_REPEAT = frozenset({200, 429})
"""The same for a page of the hours and an agent tool of `GET /v1/me/subscriptions/usage` that name no order: their
`429 rate_limited` holds no figure either. It answers a read the hub accepted and ordered figures for, so its audit row
records the result `ok` (`orders.recording`, `orders.unordered`, `readlog.Deferred.accepted`): an order is durable only
through such rows, and the figures never leave on the strength of a row that says `rejected` (PR-3797 finding A). The
hub's own request limit and every refusal keep their result."""


def _defer(request: Request, deferred: Deferred) -> None:
    """The request's read holds no figure that is not on the disk yet (`ANSWERED`): the pipeline records it so."""
    request.scope[DEFERRED_KEY] = deferred


class UseBody(BaseModel):
    """`use` of `PUT /v1/subscriptions/{id}`: the mirror of the sealed use (ADR-090 section 3)."""

    model_config = ConfigDict(extra="forbid")
    pool: Annotated[bool, Field(strict=True)]
    orgs: list[Uuid] = Field(max_length=50)


class ComparedBody(BaseModel):
    """Another record of the same owner in the state the caller compared this one with (`records.Compared`)."""

    model_config = ConfigDict(extra="forbid")
    id: Uuid
    version: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
    sig: Signature


class OwnUseBody(UseBody):
    """`use` of `PUT /v1/subscriptions/{id}`: the mirror, and the mark of a write that gives the own sessions."""

    own: Annotated[bool, Field(strict=True)] = False
    """This write makes the record one of the owner's own sessions: `orgs` names the owner itself
    (`shared.own_used`). A hub from before that use refuses the field, so it stores no use it could not serve."""


class PutBody(BaseModel):
    """Body of `PUT /v1/subscriptions/{id}` (the record form is checked by `records`)."""

    model_config = ConfigDict(extra="forbid")
    record: dict[str, Any]
    expected_version: Version
    expected_sig: Signature | None = None
    compared: ComparedBody | None = None
    """The record this one was compared with (one account, one record): a conflict when it changed since."""
    use: OwnUseBody | None = None
    org_id: Uuid | None = None
    """A new record of the organization (ADR-1892): the caller is an active admin of it; the switch
    `org_subscriptions` on."""
    address: OwnerAddressBody | None = None
    """The account's address (ADR-1892 section 6e): always with a new record; with a stored one it names the account
    anew, so it ends the addresses of every organization `addresses` leaves out."""
    addresses: Addresses | None = None
    """The same address for organizations: the owning one of a new record and every one `use` newly names."""
    same_login: Literal[True] | None = None
    """The login is the one of the stored version, only the owner's words or the use changed: the claims of a renewal go
    along (`agent_hub.credentials.claims`). Refused with a new record and with `address`, which names an account."""
    logout: Literal[True] | None = None
    """The new version holds no login any more (ADR-1882 as amended on 2026-12-29): no task continues. Refused with a
    new record and with `same_login`; an `address` with it does what it does without."""


def _compared(record_id: str, version: int, sig: str) -> records.Compared:
    return records.Compared(UUID(record_id), version, b64u_decode(sig))


class DevicePutBody(BaseModel):
    """Body of `PUT /v1/device/subscriptions/{id}`."""

    model_config = ConfigDict(extra="forbid")
    owner_id: Uuid
    record: dict[str, Any]
    expected_version: Version
    expected_sig: Signature | None = None
    request_id: Uuid | None = None
    address: OwnerAddressBody | None = None
    """The account's address, always with a login (ADR-1892 section 6e)."""
    addresses: Addresses | None = None
    renewed: Literal[True] | None = None
    """The provider gave the device this login for the refresh token of the stored one (`claims.carry`)."""


class ClaimBody(BaseModel):
    """Body of `POST /v1/device/renewal-claims`."""

    model_config = ConfigDict(extra="forbid")
    owner_id: Uuid
    subscription_id: Uuid
    version: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
    returned: Literal[True] | None = None
    claim_id: Uuid | None = None
    """The claim a return ends; without `returned` it says nothing."""


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T], *, once_more: bool = False) -> T:
    """`work` in one transaction in a worker thread; with `once_more` a transaction PostgreSQL aborts as a deadlock
    victim is run once more, as `agent_hub.credentials.routes` does: a write that keeps a login takes the row of its
    account's naming (`accounts.login_renewed`, `accounts.logins_kept`) beside the lock of the audit chain, and an
    outbox push takes both as well. `work` then makes its effects itself, so an aborted attempt sends none."""

    def attempt() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    def run() -> T:
        if not once_more:
            return attempt()
        try:
            return attempt()
        except psycopg.errors.DeadlockDetected:
            return attempt()

    return await asyncio.to_thread(run)


async def _checked[T](context: HubContext, work: Callable[[Any], T]) -> T:
    """`work`, a check that only reads and whose statements need no common snapshot, without a transaction around it
    (`db.pool.single`): no `BEGIN`, no `COMMIT` and no reset of the connection, each of which is a round trip the
    requests beside it wait for (ADR-2880 point 9)."""

    def run() -> T:
        with single(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _json(body: dict[str, Any]) -> bytes:
    """`body` (plain JSON values only) as FastAPI would encode it."""
    return json.dumps(body, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")).encode()


async def _encoded(body: dict[str, Any]) -> Response:
    """`body` (plain JSON values only) as the JSON response FastAPI would write for it, encoded off the event loop: the
    list and the figures of a user with hundreds of subscriptions are answers of hundreds of KB, and their encoding on
    the loop held every other request of the page (rule E-87: the page loads within its maximum)."""
    return Response(await asyncio.to_thread(_json, body), media_type="application/json")


def _path(text: str, *, write: bool = False) -> UUID:
    found = parse_id(text)
    if found is None:
        raise HubError("forbidden" if write else "not_found")
    return found


async def _after(context: HubContext, change: records.Change, owner: UUID, account: list[Notification]) -> None:
    notices.hint_devices(change.devices, owner)
    await publish_rows_async(context, account)


def _decide_again(
    connection: Any, effects: Effects, owner: UUID, record_id: UUID, now: datetime, *, kind: str = KIND
) -> None:
    """A subscription of `kind` was stored or removed: the hub decides the model access again for the sessions on it,
    of its owner and those that wait where it is released (ADR-818 section 6;
    `agent_hub.models.occasions.credential_sessions`). The record carries the sealed use, so this is also the occasion
    of a release that changed (ADR-788 section 4). The record's transaction keeps the open decision, which the hub
    makes right after the answer (`agent_hub.models.pending`): the write holds the lock of the audit chain, and a
    decision locks task rows first."""
    pending.credential(connection, effects, owner, kind, now, record=record_id)


def _programs_on(context: HubContext) -> bool:
    """The feature `multi_agent`: off, the second program's records are answered like unknown ones."""
    return context.config.features.enabled(MULTI_AGENT)


def _moved_use(connection: Any, moved: records.Identity, use: UseBody | None, now: datetime) -> None:
    """The mirror of the sealed use of a record a transfer stored under its new owner: what the client names. A client
    from before names none: the mirror moved with the record (`orgowned.MIRRORS`), and one of the second program that
    moved to an organization without any serves that organization (the trigger `credential_org_use_move`). The mirror
    of a record of either program that came back to a person from such a client ends: the hub cannot tell whether the
    body still holds the use it stands for, and a mirror without one releases what every runner refuses. The person
    names whom it serves again."""
    if use is not None:
        store.set_use(connection, moved.id, moved.owner.id, pool=use.pool, orgs=list(use.orgs), now=now)
    elif moved.owner.kind == records.USER:
        store.set_use(connection, moved.id, moved.owner.id, pool=False, orgs=[], now=now)


def _created_use(connection: Any, device: UUID, org: UUID, record_id: UUID, now: datetime) -> None:
    """The mirror of an organization's new subscription of the first program a device's login just created: a runner
    that announced `model.program_personal` sealed the use that names the organization alone
    (`agent_runner.credentials.subscriptions.store_login`). An older runner sealed none, and every older runner would
    refuse a session on such a record, so it stays without a mirror: measured only, as before."""
    if not outdated_devices(connection, [str(device)], PROGRAM_PERSONAL):
        store.set_use(connection, record_id, org, pool=False, orgs=[str(org)], now=now)


def _creates_program(context: HubContext) -> bool:
    """The switch `org_program_subscriptions`: an organization's further subscription of the second program is
    created."""
    return context.config.features.enabled(ORG_PROGRAM_SUBSCRIPTIONS)


def _written_kind(context: HubContext, record: dict[str, Any]) -> str:
    """The kind of subscription a write names in its record's header: one of `PROGRAM_KINDS` (`403 forbidden` while
    `multi_agent` is off), else `KIND`, whose checks refuse any other header (`records.verify_record`)."""
    header = record.get("header")
    kind = header.get("kind") if isinstance(header, dict) else None
    if not isinstance(kind, str) or kind not in PROGRAM_KINDS:
        return KIND
    if not _programs_on(context):
        raise HubError("forbidden")
    return kind


def _choice(
    wanted: ordered.Wanted | None, sorts: Sequence[str], *, need: str | None, state: str | None, sort: str | None
) -> choice.Choice:
    """`need`, `state` and `sort` of a list (`choice.checked`); without `limit` or `part` the answer is the whole one,
    which they never change: `400 request_invalid`."""
    asked = choice.checked(sorts, need=need, state=state, sort=sort)
    if wanted is None and asked.judges:
        named = [name for name, value in (("need", need), ("state", state), ("sort", sort)) if value is not None]
        raise HubError("request_invalid", detail={"pointers": [f"/{named[0]}"]})
    return asked


def _sealed(
    connection: Any,
    org: UUID,
    held: Sequence[records.Identity],
    *,
    every: bool,
    of: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """`records` and `addresses` of `records=sealed`: of every held record, or with `of` of those among these rows;
    without `every` the records of the first program alone."""
    ids = None if of is None else {str(row["id"]) for row in of if "id" in row}
    kept = [item for item in held if (every or item.kind == KIND) and (ids is None or str(item.id) in ids)]
    found = addresses.org_addresses(connection, org, None if ids is None else sorted(ids))
    return {"records": onelist.sealed(kept), "addresses": found}


LISTS = ("subscriptions", "shared")
"""The lists of `GET /v1/me/subscriptions` a request with `part` reads page by page."""


def _usable(wanted: ordered.Wanted | None, provider: str | None, via: str | None) -> usage.Usable:
    """`provider` and `via` (`usage.Usable`); `400 request_invalid` for another value, without `limit` or `part`, and
    for `via` beside the other list."""
    if provider is not None and (wanted is None or provider not in summary.FAMILIES):
        raise HubError("request_invalid", detail={"pointers": ["/provider"]})
    known = via is None or via == usage.POOL or parse_id(via) is not None
    if not known or (via is not None and (wanted is None or wanted.part == "subscriptions")):
        raise HubError("request_invalid", detail={"pointers": ["/via"]})
    return usage.Usable(provider, via)


@router.get("/v1/me/subscriptions", auth="browser", right="user", read_resource="me.subscriptions")
async def get_subscriptions(
    context: Context,
    principal: CurrentPrincipal,
    *,
    shared: str | None = None,
    list: str | None = None,
    part: str | None = None,
    provider: str | None = None,
    need: str | None = None,
    state: str | None = None,
    sort: str | None = None,
    via: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> Response:
    """The caller's subscriptions with the ones of other owners the caller's sessions may use. With `list=one` those of
    both providers in one shape (`onelist`, PR-3381; of the first one alone while `multi_agent` is off); without it the
    first provider's in the form of before.

    The lists whole; with `limit` at most that many rows of `subscriptions` and `shared` with
    `subscriptions_total` and `shared_total`; with `part` one page of that list with `next_before` and `total`. A page
    reads only its own rows. `own_addresses` stays whole beside `limit` - it is the work the caller's client has to
    do, no list - and names the rows of the page with `part=subscriptions`. With `list=one` the same holds for the
    one list of both providers (`onelist.paged`), and `sort` also names `waiting_total` and `unlisted`.

    With `limit` or `part`: `need=1`, `state` and `sort` (`attention`, `created`; `choice`) choose and order the rows of
    `subscriptions`, `via` (an organization's ID or `pool`) those of `shared`, `provider` both; `groups` counts the
    rows of `shared` per `via`."""
    user, one = user_id(principal), onelist.asked(list)
    now, programs = context.clock(), _programs_on(context)
    # SUB-SHARED-BRIEF: the page reads no use and no tasks of the subscriptions of other owners
    if shared not in (None, "brief"):
        raise HubError("request_invalid", detail={"pointers": ["/shared"]})
    wanted, brief = ordered.asked(LISTS, part=part, before=before, limit=limit), shared == "brief"
    asked = _choice(wanted, (choice.ATTENTION, choice.CREATED), need=need, state=state, sort=sort)
    which = _usable(wanted, provider, via)
    if asked.judges and wanted is not None and wanted.part == "shared":
        raise HubError("request_invalid", detail={"pointers": ["/part"]})

    def own(connection: Any, page_of: ordered.Wanted) -> dict[str, Any]:
        if one:
            every = onelist.records_of(connection, user, programs=programs)
            mine = [item for item in every if which.provider in (None, store.provider_of(item.kind))]
            shown_records = store.listed(connection, mine)
            answer = onelist.paged(mine, shown_records, onelist.reader(connection, user, now), page_of, asked)
            if page_of.part is None:
                return answer
            shown = [str(row["id"]) for row in answer["subscriptions"]]
            return answer | {"own_addresses": addresses.own_addresses(connection, user, shown)}
        # every record of this list is one of the first program
        stored = store.owner_records(connection, user) if which.provider in (None, store.PROVIDER) else []
        held = store.listed(connection, stored)
        rows: Sequence[Mapping[str, Any]]
        if asked.judges:
            judged = asked.chosen(held, lambda records: store.rows_for(connection, user, now, records))
            found = ordered.page(
                judged,
                lambda item: store.placed(item[0]) if asked.sort is None else asked.place(*item),
                choice.PLACE,
                before=page_of.before,
                limit=page_of.limit,
            )
            rows, page = [row for _record, row in found.rows], (found.total, found.extra())
        else:
            plain = ordered.page(held, store.place, store.PLACE, before=page_of.before, limit=page_of.limit)
            rows, page = store.rows_for(connection, user, now, plain.rows), (plain.total, plain.extra())
        answer = {"subscriptions": rows}
        if page_of.part is None:
            return answer | {"subscriptions_total": page[0]}
        ids = [str(row["id"]) for row in rows]
        return answer | page[1] | {"own_addresses": addresses.own_addresses(connection, user, ids)}

    def limited(connection: Any, page_of: ordered.Wanted) -> dict[str, Any]:
        answer: dict[str, Any] = {} if page_of.part is None else {"part": page_of.part}
        if page_of.part in (None, "subscriptions"):
            answer |= own(connection, page_of)
        if page_of.part in (None, "shared"):
            platform = platform_state(connection, context.config.platform_root_key)
            others, groups = usage.shared_page(connection, user, now, platform, page_of, brief=brief, which=which)
            answer |= {"shared": others.rows, "groups": groups}
            answer |= {"shared_total": others.total} if page_of.part is None else others.extra()
        if page_of.part is None:
            answer["own_addresses"] = addresses.own_addresses(connection, user)
        return answer

    def work(connection: Any) -> dict[str, Any]:
        if wanted is not None:
            return limited(connection, wanted)
        platform = platform_state(connection, context.config.platform_root_key)
        if one:
            held = onelist.records_of(connection, user, programs=programs)
            rows = onelist.rows(connection, user, onelist.read(connection, user, now, held))
        else:
            rows = store.rows_for(connection, user, now)
        return {
            "subscriptions": rows,
            **usage.shared_rows(connection, user, now, platform, brief=brief),
            # the caller's records with their sealed addresses and where one is due (ADR-1892 section 6c)
            "own_addresses": addresses.own_addresses(connection, user),
        }

    return await _encoded(await _in_transaction(context, work))


@router.get("/v1/me/subscriptions/usage", auth="browser", right="user", read_resource="me.subscriptions.usage")
async def get_subscriptions_usage(
    context: Context,
    principal: CurrentPrincipal,
    request: Request,
    *,
    period: str | None = None,
    since: str | None = None,
    until: str | None = None,
    session: str | None = None,
    task: str | None = None,
    subscription: str | None = None,
    by_session: str | None = None,
    people: str | None = None,
    order: str | None = None,
) -> Response:
    """The running windows without `order` are answered with the figures. A chosen span and every request with `order` -
    `new` or the ID of the answer before - read no figure: the request leaves an order or fetches the answer of one
    (`agent_hub.subscriptions.orders`). A client from before SUB-USAGE-ORDER names no order for its span: it gets
    `429 rate_limited` with `Retry-After` until the figures are made, and its unchanged repetition fetches them. The
    agent tool repeats such a request by itself. As for the summary (`get_subscriptions_summary`), the figures of an
    order leave only once the reads that ordered it are on the disk (`orders.durable`), and no answer of an order holds
    a figure whose read is not, so its read commits without waiting for the disk (`ANSWERED`, `TOLD_TO_REPEAT`, and
    the status of a failure of the work, `orders.failed`); the running windows answered at once commit as before."""
    user, narrow = user_id(principal), usage.narrowed(session, task, subscription, by_session, people)
    asked = (period, since, until, session, task, subscription, by_session, people)

    def leave() -> Callable[[], bytes]:
        """The period checked against the clock, and the work that makes its figures. A request for an order that is
        kept is not checked again: the same one was when it left the order, and a span without an end grows since."""
        name, fixed = usage.checked(period, since, until, context.clock())

        def work() -> bytes:
            at = context.clock()
            span = usage.open_span(fixed, at) if fixed is not None and until is None else fixed
            with context.pool.connection() as connection, connection.transaction():
                connection.execute(usagedays.SNAPSHOT)  # rights and use of the same moment (`usage.answer`)
                platform = platform_state(connection, context.config.platform_root_key)
                body = usage.answer(connection, user, name, span, at, narrow=narrow, platform=platform)
            return _json(body)

        return work

    if order is None and period != "range":
        return Response(await asyncio.to_thread(leave()), media_type="application/json")
    if order is None:
        repetition = orders.repeated(context, user, asked, leave, scope=orders.USAGE)
        if repetition.taken is None:
            if repetition.left is not None:
                _defer(request, orders.recording(repetition.left, TOLD_TO_REPEAT))
            else:
                _defer(request, orders.unordered(context, TOLD_TO_REPEAT))
            raise HubError("rate_limited", headers={"Retry-After": str(REPEAT_AFTER_S)})
        _defer(request, orders.unordered(context, ANSWERED, orders.failed(repetition.taken)))
        return Response(orders.handed(repetition.taken), media_type="application/json")
    found = orders.find(context, user, None if order == ORDER_NEW else order, scope=orders.USAGE)
    if found is not None and found.asked == asked and found.answer.done() and orders.durable(found):
        if orders.taking(found):
            _defer(request, orders.unordered(context, ANSWERED, orders.failed(found)))
            return Response(orders.handed(found), media_type="application/json")
        found = None  # another request took its failure: as for an order no longer kept
    if found is None or found.asked != asked:  # an order answers the parameters it was left for, and no others
        found = orders.place(context, user, asked, leave(), scope=orders.USAGE, leaving=True)
        _defer(request, orders.recording(found, ANSWERED))
    else:
        _defer(request, orders.unordered(context, ANSWERED))
    placed = {"id": found.id, "state": found.state}
    return Response(
        _json({"period": period, "subscriptions": None, "people": None, "people_total": None, "order": placed}),
        media_type="application/json",
    )


@router.get(
    "/v1/me/subscriptions/usage/hours",
    auth="browser",
    right="user",
    read_resource="me.subscriptions.usage.hours",
    read_cursor=orders.FETCH,
)
async def get_subscriptions_usage_hours(
    context: Context,
    principal: CurrentPrincipal,
    request: Request,
    *,
    since: str | None = None,
    until: str | None = None,
    minute: str | None = None,
    partial: str | None = None,
    order: str | None = None,
) -> Response:
    """The token use per hour of the subscriptions the caller's page lists (`hours.answer`, SUB-HOURS). Which of them
    the caller may see can change between the order and its fetch, so every request that hands out figures checks it
    (`hours.still_shown`)."""
    user, root = user_id(principal), context.config.platform_root_key
    scope, figures = orders.Scope("me.subscriptions.usage.hours"), ("hours", "lines")
    asked = _asked(context, user, order, partial, scope=scope, named=(since, until, minute), figures=figures)

    def read(connection: Any, begun: hours.Query, kept: Kept) -> bytes:
        platform = platform_state(connection, root)
        listed = hours.listed(connection, user, platform)
        kept.shown = listed.shown()
        return _json(hours.answer(connection, user, begun, platform, listed))

    def still(connection: Any, taking: Asked) -> Asked:
        if not taking.made:
            return taking
        shown = taking.kept.shown
        # only the pool's use of a shared subscription depends on the platform log
        platform = platform_state(connection, root) if shown.shared else None
        return taking if hours.still_shown(connection, user, shown, platform) else taking.anew()

    asked = await _settled(context, asked, still)
    return await _hours(context, request, user, asked, read)


@dataclass(eq=False)
class Kept:
    """What an order of the token use per hour keeps for the requests that fetch its answer: the span as it was checked
    when the order was left, and what its answer shows of other people's use, once it is made."""

    query: hours.Query
    shown: hours.Shown = field(default_factory=hours.Shown)


@dataclass(frozen=True)
class Asked:
    """A read of the token use per hour: what its order is for (`orders.Scope`), the span as the request named it
    (requests that name the same one share an order), the fields of its figures, which are null until the order's answer
    is made, the kept order it names (None: it leaves a new one), that order's `Kept`, and whether its answer was there
    when the request came (`made`): read once, so an answer made while the request is worked on is never handed out
    without the check of its route."""

    scope: orders.Scope
    named: tuple[str | None, ...]
    figures: tuple[str, ...]
    order: orders.Order | None
    kept: Kept
    made: bool = False
    unnamed: Kept | None = None
    """A request of a page from before SUB-HOURS-ORDER (`partial` without `order`, `_unnamed`): its own span as checked
    now. It is told to repeat its request (`429`) until an answer is made, and then gets that one."""
    others: tuple[orders.Order, ...] = ()
    """For such a page: the older made answers it could take as well, the newest first, for when `order` still waits
    for the disk (`_settled`)."""

    def anew(self) -> Asked:
        """The same read with an order of its own instead of the kept one. It keeps the span as it was checked for that
        one: the longest span would be too long now, and the client asked for no other. A request of a page that names
        no order takes its own span, and the answer it may not take is no longer kept for its next repetition."""
        if self.unnamed is not None:
            if self.order is not None:
                orders.forget(self.order)
            return replace(self, order=None, kept=Kept(self.unnamed.query), made=False)
        return replace(self, order=None, kept=Kept(self.kept.query), made=False)

    @property
    def statuses(self) -> frozenset[int]:
        """The statuses whose read holds no figure that is not on the disk yet (`ANSWERED`)."""
        return ANSWERED if self.unnamed is None else TOLD_TO_REPEAT

    def key(self) -> tuple[str | None, ...]:
        """What its order is left for (`orders.place`): the span as named, by a page that names no order behind
        `orders.PAGE` (`_unnamed`)."""
        return self.named if self.unnamed is None else (orders.PAGE, *_start(self.named), self.named[1])


def _start(named: tuple[str | None, ...]) -> tuple[str | None, str | None]:
    """The start and the minute of a named span (`since`, `until`, `minute`), by which a page that names no order finds
    the order of its request before."""
    return named[0], named[2]


def _near(kept: Kept, query: hours.Query) -> bool:
    """Whether an order of a page that names no order answers a request of the span `query` (`_unnamed`): both end now,
    or both name an end and these lie at most `orders.PAGE_KEPT_SECONDS` apart. The start and the minute are the same
    (`orders.unnamed`); a span that differs more is another read."""
    before = kept.query
    if before.opened or query.opened:
        return before.opened == query.opened
    return abs((query.until - before.until).total_seconds()) <= orders.PAGE_KEPT_SECONDS


def _unnamed(
    context: HubContext,
    user: UUID,
    *,
    scope: orders.Scope,
    named: tuple[str | None, str | None, str | None],
    figures: tuple[str, ...],
) -> Asked:
    """A request with `partial` and without `order`: a page from before SUB-HOURS-ORDER, which reads `hours: null` as a
    malformed answer and shows `unavailable` (PR-3672: the likeliest cause, inferred and not proven, of the error the
    owner saw on 2026-12-28). Its span is checked now. It takes the newest made answer of
    such an order of the same start and minute whose end is near its own (`_near`), else it is told to repeat its
    request; it repeats it with a new end, at the latest with its next read a minute later."""
    query = hours.checked(*named, context.clock())

    def fits(order: orders.Order) -> bool:
        return isinstance(order.about, Kept) and _near(order.about, query)

    found = orders.unnamed(context, user, _start(named), scope=scope, fits=fits)
    if not found:
        return Asked(scope, named, figures, None, Kept(query), unnamed=Kept(query))
    newest = found[0]
    return Asked(scope, named, figures, newest, newest.about, True, unnamed=Kept(query), others=tuple(found[1:]))


def _took(asked: Asked, taken: orders.Order | None) -> Asked:
    """The read with the made answer `taken`, or with none: then it is the read of an answer not made yet."""
    if taken is None:
        return replace(asked, made=False, others=())
    return replace(asked, order=taken, kept=taken.about, others=())


async def _settled(
    context: HubContext, asked: Asked, check: Callable[[Any, Asked], Asked], *, always: bool = False
) -> Asked:
    """The read with the made answer it may take now: the one it names, or for a page that names no order the newest of
    its answers, once the reads of that order are on the disk (`orders.first_durable`, from memory alone); while none
    is, the read of an answer not made yet. Then the route's `check` that the caller may see that answer, on every
    request with `always`, else only when it takes one; it may give the read with an order of its own (`Asked.anew`).
    The check runs in one hand-over to a worker thread, none when there is nothing to check: under load each hand-over
    waits for a thread and for the interpreter (PR-3672)."""
    if asked.order is not None and asked.made:
        asked = _took(asked, orders.first_durable((asked.order, *asked.others)))
    if not (always or asked.made):
        return asked
    return await _checked(context, lambda connection: check(connection, asked))


def _asked(
    context: HubContext,
    user: UUID,
    order: str | None,
    partial: str | None,
    *,
    scope: orders.Scope,
    named: tuple[str | None, str | None, str | None],
    figures: tuple[str, ...],
) -> Asked:
    """The checked request. One that names a kept order with the span the order was left for goes by that span as it was
    checked then, also for the order that replaces it (`Asked.anew`): the clock moved since, so the longest span would
    be too long now. Every other request leaves a new order, and its span is checked. `partial` of older clients is
    refused but for its one value and changes nothing else: every answer names `prepared` (ADR-2880). Without `order`
    it is the request of a page that knows no orders of the hours (`_unnamed`); the current clients never send it."""
    if partial not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/partial"]})
    if partial is not None and order is None:
        return _unnamed(context, user, scope=scope, named=named, figures=figures)
    found = orders.find(context, user, order, scope=scope)
    if found is not None and found.asked == named:
        return Asked(scope, named, figures, found, found.about, found.answer.done())
    return Asked(scope, named, figures, None, Kept(hours.checked(*named, context.clock())))


def _leave(
    context: HubContext, user: UUID, asked: Asked, kept: Kept, read: Callable[[Any, hours.Query, Kept], bytes]
) -> orders.Order:
    """The order of `asked` for the span `kept`, left or shared by this request, whose read the pipeline records for it
    (`orders.recording`)."""

    def work() -> bytes:
        begun = kept.query.begun(context.clock())
        with context.pool.connection() as connection, connection.transaction():
            connection.execute(usagedays.SNAPSHOT)
            return read(connection, begun, kept)

    return orders.place(context, user, asked.key(), work, scope=asked.scope, about=kept, leaving=True)


async def _hours(
    context: HubContext,
    request: Request,
    user: UUID,
    asked: Asked,
    read: Callable[[Any, hours.Query, Kept], bytes],
) -> Response:
    """The answer of the order the request names, once it is made and its reads are on the disk (`_settled`), else the
    state of that order or of the new one the request leaves (`agent_hub.subscriptions.orders`, SUB-HOURS-ORDER). Its
    route has checked in this request that the caller may see the answer. The figures are those of the time the work
    begins, so also a request that shares a waiting order gets none older than itself. A page that names no order
    (`Asked.unnamed`) gets `429 rate_limited` instead of the state, and with an answer it takes, the order of its own
    span is left for its next read. A failed answer is handed out to one request (`orders.taking`) and leaves no order:
    the next read, also one at the same time, leaves one. No answer of these holds a figure whose read is not on the
    disk, so none waits for the disk (`ANSWERED`, and the status of a failure of the work, `orders.failed`)."""
    if asked.order is not None and asked.made and not orders.taking(asked.order):
        asked = asked.anew()  # another request took its failure: as for an order no longer kept
    found, kept = asked.order, asked.kept
    if found is not None and asked.made:
        if asked.unnamed is not None and found.answer.exception() is None:
            # the next read of the page takes the answer of this one's span
            _defer(request, orders.recording(_leave(context, user, asked, asked.unnamed, read), asked.statuses))
        else:
            _defer(request, orders.unordered(context, asked.statuses, orders.failed(found)))
        return Response(orders.handed(found), media_type="application/json")
    if found is None:
        found = _leave(context, user, asked, kept, read)
        _defer(request, orders.recording(found, asked.statuses))
    else:
        _defer(request, orders.unordered(context, asked.statuses))
    if asked.unnamed is not None:
        raise HubError("rate_limited", headers={"Retry-After": str(REPEAT_AFTER_S)})
    query = kept.query
    body = {
        "since": format_time(query.since),
        "until": format_time(query.until),
        "minute": query.minute,
        **dict.fromkeys(asked.figures),
        "order": {"id": found.id, "state": found.state},
    }
    return Response(_json(body), media_type="application/json")


@router.get(
    "/v1/orgs/{org}/usage/hours",
    auth="browser",
    right="org:member",
    read_resource="org.usage.hours",
    read_cursor=orders.FETCH,
    feature=WORKSPACE_USAGE,
)
async def get_workspace_usage_hours(
    context: Context,
    principal: CurrentPrincipal,
    request: Request,
    org: str,
    *,
    since: str | None = None,
    until: str | None = None,
    minute: str | None = None,
    partial: str | None = None,
    order: str | None = None,
) -> Response:
    """The token use per hour of the workspace `org` (`tokens.answer`, ADR-896 section 8): every active member reads
    it; anybody else gets `404 not_found`, as for an unknown organization. The right is checked in every request, the
    one that leaves an order and each one that fetches its answer, and the answer depends on nothing else: it counts
    every session of the organization, whoever's subscription it ran on."""
    user, found = user_id(principal), path_id(org)
    scope = orders.Scope("org.usage.hours", found)
    asked = _asked(context, user, order, partial, scope=scope, named=(since, until, minute), figures=tokens.FIGURES)

    def member(connection: Any, taking: Asked) -> Asked:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=found)
        return taking

    asked = await _settled(context, asked, member, always=True)
    return await _hours(
        context, request, user, asked, lambda connection, begun, _kept: tokens.answer(connection, found, begun)
    )


@router.get(
    "/v1/me/subscriptions/summary",
    auth="browser",
    right="user",
    read_resource="me.subscriptions.summary",
    read_cursor=orders.FETCH,
)
async def get_subscriptions_summary(
    context: Context,
    principal: CurrentPrincipal,
    request: Request,
    *,
    skip: str | None = None,
    unloaded: str | None = None,
    names: str | None = None,
    since: str | None = None,
    until: str | None = None,
    step: str | None = None,
    ahead: str | None = None,
    variant: str | None = None,
    cursor: str | None = None,
    order: str | None = None,
    list: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
    before: str | None = None,
    part: str | None = None,
    section: str | None = None,
    provider: str | None = None,
    holds: str | None = None,
) -> Response:
    # `list=one`: the caller's subscriptions of both providers as rows of one source (`onelist`, PR-3381)
    # `skip`, `unloaded` and `cursor` of older clients stay declared - the pipeline refuses an undeclared parameter -
    # but are never read (owner rule 2026-12-10: no client verdict changes a figure; an answer holds the whole course)
    del skip, unloaded, cursor
    user, now, one = user_id(principal), context.clock(), onelist.asked(list)
    found = orders.find(context, user, order)
    if found is not None and found.answer.done() and orders.durable(found):
        # the answer is handed out once the reads of its order are on the disk, as this process knows from memory;
        # until then it is one being made; a failure to one request alone, the next one leaves a new order
        if orders.taking(found):
            _defer(request, orders.unordered(context, ANSWERED, orders.failed(found)))
            return Response(orders.handed(found), media_type="application/json")
        found = None
    if found is None:
        params = {"names": names, "since": since, "until": until, "step": step, "ahead": ahead, "variant": variant}
        params |= {"limit": limit, "sort": sort, "before": before}
        params |= {"part": part, "section": section, "provider": provider, "holds": holds}
        found = _ordered(context, user, summary.checked(params, now), (*params.values(), list), one=one)
        _defer(request, orders.recording(found, ANSWERED))
    else:
        _defer(request, orders.unordered(context, ANSWERED))
    placed = {"id": found.id, "state": found.state}
    return Response(
        _json({"at": format_time(now), "general": None, "fable": None, "order": placed}), media_type="application/json"
    )


def _ordered(
    context: HubContext, user: UUID, query: summary.Query, asked: tuple[str | None, ...], *, one: bool
) -> orders.Order:
    """The order of the summary for `query` (`orders.place`); `one`: with the one list of both providers. Its
    figures are those of the time its work begins, so also a request that shares a waiting order gets none older than
    itself."""
    held = context.config.features.enabled(URGENCY_QUOTA_PAUSE)
    programs = context.config.features.enabled(MULTI_AGENT)

    def work(connection: Any, begun: summary.Query, now: datetime) -> tuple[summary.Inputs, dict[str, Any] | None]:
        listed = None if begun.part is None else begun.part.name
        holds = urgency.summary_holds(connection, user, now) if held and listed in (None, "urgency_holds") else None
        if listed == "urgency_holds":
            return summary.Inputs([]), holds
        platform = platform_state(connection, context.config.platform_root_key)
        return summary.read(connection, user, begun, platform, now, programs=programs, one=one), holds

    def answer() -> bytes:
        now = context.clock()
        begun = query.begun(now)
        # the reads in the transaction; the computation (the course of up to 400 steps) and its encoding after it, once
        # the connection is given back
        with context.pool.connection() as connection, connection.transaction():
            inputs, holds = work(connection, begun, now)
            kept = None if begun.part is not None else overview.served(connection, user, now)
        if begun.part is not None:
            return _json(summary.part_page(begun.part, inputs.rows, holds, now))
        body = summary.compute(inputs, begun, now)
        if kept is not None:
            body["overview"] = kept
        if holds is not None:
            body["urgency_holds"] = holds if query.holds is None else summary.first_holds(holds, query.holds)
        return _json(body)

    return orders.place(context, user, asked, answer, leaving=True)


def _org_on(context: HubContext) -> bool:
    """The switch `org_subscriptions` (ADR-1892) in this hub's environment."""
    return context.config.features.enabled(ORG_SUBSCRIPTIONS)


@router.get("/v1/subscriptions/{id}", auth="browser", right="user", read_resource="subscription")
async def get_subscription(context: Context, principal: CurrentPrincipal, id: str) -> dict[str, Any]:
    user, record_id, enabled, programs = user_id(principal), _path(id), _org_on(context), _programs_on(context)
    return await _in_transaction(
        context, lambda c: store.answer(orgowned.manageable(c, record_id, user, enabled=enabled, programs=programs))
    )


@router.get("/v1/subscriptions/{id}/limits", auth="browser", right="user", read_resource="subscription.limits")
async def get_subscription_limits(
    context: Context,
    principal: CurrentPrincipal,
    id: str,
    *,
    cursor: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """The history of the limits of an own subscription record, or of one of an organization the caller is an active
    admin of (`refusals.answer`, ADR-1892); another caller's record and an unknown one are `404 not_found`. With `limit`
    a page of that size and `total`, both from one snapshot; `sort=oldest` turns the order round."""
    user, record_id, now, enabled = user_id(principal), _path(id), context.clock(), _org_on(context)
    asked = views.view(sort)
    after, programs = refusals.checked(cursor, asked), _programs_on(context)
    size = None if limit is None else ordered.size(limit)

    def work(connection: Any) -> dict[str, Any]:
        identity = orgowned.manageable(connection, record_id, user, enabled=enabled, programs=programs)
        return refusals.answer(connection, identity, identity.owner.id, after, now, size=size, asked=asked)

    if size is not None:
        return await asyncio.to_thread(snapshot.read, context.pool, work)
    return await _in_transaction(context, work)


def _write_owner(
    connection: Any, record_id: UUID, user: UUID, body: PutBody, *, enabled: bool, kind: str, create: bool
) -> records.Owner:
    """The owner of a browser write of a record of `kind` (module docstring): the stored record's owner when the caller
    manages it, else
    - a new record - the caller, or the organization `body.org_id` names while the caller is an active admin of it and
    the switch `org_subscriptions` is on (ADR-1892). A stored record of somebody else is written as the caller's, which
    `records.put_identity` refuses (`409 id_conflict`, as before ADR-1892), as it does a stored record of another kind;
    a person's primary record is `403 forbidden` unless the write names its `use` (`_released`), an organization's
    primary subscription of the second program is written here like its further ones. A new record of the second program
    is the caller's own like one of the first; an organization's is created only with `create`, the switch
    `org_program_subscriptions` (`request_invalid`, pointer `/record/header/kind`)."""
    stored = records.load_subscription(connection, record_id)
    if stored is not None:
        if stored.primary and stored.owner.kind == records.USER and body.use is None:
            raise HubError("forbidden")
        try:
            return orgowned.manageable(connection, record_id, user, enabled=enabled, programs=True).owner
        except HubError:
            return records.Owner(user, records.USER)
    if body.org_id is None:
        return records.Owner(user, records.USER)
    org = UUID(body.org_id)
    if not enabled or not rights.can(connection, user, rights.ORG_ADMIN, org_id=org):
        raise HubError("forbidden")
    if kind in PROGRAM_KINDS and not create:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/kind"]})
    return records.Owner(org, records.ORG)


def _released(
    connection: Any, found: records.Identity, change: records.Change, now: datetime, root_key: bytes
) -> records.Change:
    """The owner chose the use of the record (`use`), so it is no primary one any more: it serves whom its use names -
    the owner's own sessions there among them - and is measured, limited and renewed under its ID like
    every other subscription. Its reading and the marks of a used-up quota that hold go with it (`store.carry`). Called
    under the owner's lock (`records.put_identity`) with the record `found` as stored now. A record without the mark
    stays as it is, so the repeat of a write that ended the mark is answered like any repeat. A renewal of the login
    never holds this write back: the device that made it finds no primary record any more and writes it to this one by
    its ID (`agent_runner.quota.renewal`, step 8).

    `409 version_conflict` for a repeat of the stored bytes while the record has the mark: `put_identity` answers it
    before it compares what the client expects, and it stores no version that seals the use."""
    if not found.primary or found.owner.kind != records.USER:
        return change
    if not change.stored:
        raise HubError("version_conflict", detail={"expected": change.version})
    devices = records.unmark(connection, found, now=now, root_key=root_key)
    store.carry(connection, found.id, found.owner.id, found.kind, now)
    return replace(change, devices=tuple(sorted({*change.devices, *devices})))


def _continue_tasks(connection: Any, effects: Effects, owner: records.Owner, kind: str, now: datetime) -> None:
    """A login of the owner's subscription was stored by its ID, or its use releases it further: the tasks it serves
    that wait for an access continue right after the answer (`agent_hub.sessions.model_retry`), a person's own ones or
    the hosted orchestrators of the organization's members."""
    if owner.kind == records.ORG:
        model_retry.after_org_credential(connection, owner.id, kind, now, effects)
    else:
        model_retry.after_own_record(connection, owner.id, kind, now, effects)


@router.put("/v1/subscriptions/{id}", auth="browser", right="user", max_body=EVENT_BATCH_BYTES)
async def put_subscription(context: Context, principal: CurrentPrincipal, id: str, body: PutBody) -> dict[str, Any]:
    user, record_id, now, enabled = user_id(principal), _path(id, write=True), context.clock(), _org_on(context)
    if body.org_id is not None and not enabled:
        raise HubError("request_invalid", detail={"pointers": ["/org_id"]})
    if body.same_login is not None and (body.expected_version == 0 or body.address is not None):
        raise HubError("params_invalid")
    if body.logout is not None and (body.expected_version == 0 or body.same_login is not None):
        raise HubError("params_invalid")
    kind = _written_kind(context, body.record)
    create = kind == KIND or _creates_program(context)
    bind_scheduler(context)
    other = body.compared

    def work(connection: Any) -> tuple[records.Change, list[Notification], UUID, Effects]:
        effects = Effects()  # of this attempt only: an attempt aborted as a deadlock victim sends none
        owner = _write_owner(connection, record_id, user, body, enabled=enabled, kind=kind, create=create)
        if body.use is not None and body.use.own and (owner.kind == records.ORG or str(user) not in body.use.orgs):
            raise HubError("request_invalid", detail={"pointers": ["/use/own"]})
        change = records.put_identity(
            connection,
            owner=owner,
            record_id=record_id,
            record=body.record,
            expected_version=body.expected_version,
            author=user_author(connection, principal),
            now=now,
            root_key=context.config.platform_root_key,
            kind=kind,
            org_subscriptions=enabled,
            create=create or owner.kind == records.USER,
            given=given(body.address, body.addresses),
            expected_sig=sig_bytes(body.expected_sig),
            compared=None if other is None else _compared(other.id, other.version, other.sig),
            said="ended" if body.logout is not None else "kept" if body.same_login is not None else "login",
        )
        if body.same_login is not None and change.stored:
            claims.carry(connection, [record_id])
        used = addresses.newly_used(connection, record_id, user, body.use.orgs) if body.use is not None else []
        # a repeat of the stored bytes changes no address, but it may release the record to further organizations
        if change.stored or used:
            named = change.stored and body.address is not None  # a new record always names it
            org = owner.kind == records.ORG
            addresses.with_record(
                connection,
                addresses.Record(record_id, change.version, user, now),
                given(None, body.addresses).addresses,
                allowed=lambda: addresses.targets(connection, record_id, user),
                replace=named,
                required=(owner.id,) if org and named else used,
            )
        further = False
        if body.use is not None:
            found = records.load_subscription(connection, record_id)
            assert found is not None  # stored above, under the owner's lock
            further = store.releases_further(connection, found, pool=body.use.pool, orgs=body.use.orgs)
            change = _released(connection, found, change, now, context.config.platform_root_key)
            store.set_use(connection, record_id, owner.id, pool=body.use.pool, orgs=list(body.use.orgs), now=now)
        account = account_change(connection, user, "credential_changed", now, target=kind)
        _decide_again(connection, effects, owner.id, record_id, now, kind=kind)
        # a version that says neither `same_login` nor `logout` is a login: the agent tool names no address for the
        # login of the computer it writes into a record (#4201). A record whose login ended serves nobody, whoever its
        # use names
        if body.logout is None and (further or (change.stored and body.same_login is None)):
            _continue_tasks(connection, effects, owner, kind, now)
        return change, account, owner.id, effects

    # a push may hold the audit lock and wait for the record this write holds (`accounts.NAME`)
    change, account, owner_id, effects = await _in_transaction(context, work, once_more=True)
    # committed: the prepared candidate lists that hold the record are built right after the answer, and a new epoch of
    # an organization's key moves the lists with its other records as well (ADR-1963 section 2, option (b))
    candidate_rows.moved(record=record_id)
    if owner_id != user:
        candidate_rows.moved(owner=owner_id)
    await _after(context, change, owner_id, account)
    effects.flush()
    return {"version": change.version}


@router.delete("/v1/subscriptions/{id}", auth="browser", right="user")
async def delete_subscription(
    context: Context,
    principal: CurrentPrincipal,
    id: str,
    *,
    version: Annotated[str | None, Query(pattern="^[1-9][0-9]{0,8}$")] = None,
    sig: Annotated[str | None, Query(pattern="^[A-Za-z0-9_-]{85}[AQgw]$")] = None,
    compared_id: Annotated[Uuid | None, Query()] = None,
    compared_version: Annotated[str | None, Query(pattern="^[1-9][0-9]{0,8}$")] = None,
    compared_sig: Annotated[str | None, Query(pattern="^[A-Za-z0-9_-]{85}[AQgw]$")] = None,
) -> dict[str, Any]:
    """Remove a record; the answer names its `kind`, so the client says at which provider the login ends also while the
    record itself is not readable (`multi_agent` off). With `version` and `sig` only the record the caller opened, with
    the three `compared_…` beside them only while the record it was compared with is in that state."""
    user, record_id, now, enabled = user_id(principal), _path(id), context.clock(), _org_on(context)
    if (version is None) is not (sig is None):
        raise HubError("request_invalid", detail={"pointers": ["/version" if version is None else "/sig"]})
    opened = None if version is None or sig is None else (int(version), b64u_decode(sig))
    compared = None
    if compared_id is not None and compared_version is not None and compared_sig is not None and opened is not None:
        compared = _compared(compared_id, int(compared_version), compared_sig)
    elif (compared_id, compared_version, compared_sig) != (None, None, None):
        raise HubError("request_invalid", detail={"pointers": ["/compared_id"]})

    def work(connection: Any) -> tuple[records.Change, list[Notification], records.Identity, Effects]:
        effects = Effects()  # of this attempt only: an attempt aborted as a deadlock victim sends none
        # a record is removed whatever the switches of the second program: nothing of it stays behind them
        identity = orgowned.manageable(connection, record_id, user, enabled=enabled, programs=True)
        actor = records.Author(id=user, kind="user", sig_public=b"")
        change = records.delete_identity(
            connection,
            identity,
            actor=actor,
            now=now,
            root_key=context.config.platform_root_key,
            opened=opened,
            compared=compared,
        )
        # ADR-1892 section 6c: the addresses end with the record, so one created again under its ID shows none of them
        addresses.clear(connection, record_id, now)
        account = account_change(connection, user, "credential_changed", now, target=identity.kind)
        _decide_again(connection, effects, identity.owner.id, record_id, now, kind=identity.kind)
        return change, account, identity, effects

    # a push may hold the audit lock and wait for the record this deletion holds (`accounts.NAME`)
    change, account, identity, effects = await _in_transaction(context, work, once_more=True)
    # committed: the record's rows go with the release that ended, right after the answer (ADR-1963 sections 2 and 6)
    candidate_rows.moved(record=record_id)
    await _after(context, change, identity.owner.id, account)
    effects.flush()
    return {"kind": identity.kind}


class AddressesBody(BaseModel):
    """Body of `PUT /v1/subscriptions/{id}/addresses` (ADR-1892 sections 6c and 6e): the version of the signed header
    and the signature (`sig`) of the record the writer opened, its addresses sealed for organizations and, for a record
    whose own one is due, `address`; at least one of the two."""

    model_config = ConfigDict(extra="forbid")
    version: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
    sig: Annotated[str, Field(pattern="^[A-Za-z0-9_-]{85}[AQgw]$")]
    address: OwnerAddressBody | None = None
    addresses: Addresses

    def own(self) -> tuple[int, str] | None:
        """The owner's own address, None without one."""
        return None if self.address is None else (self.address.epoch, self.address.sealed)


@router.put("/v1/subscriptions/{id}/addresses", auth="browser", right="user")
async def put_subscription_addresses(
    context: Context, principal: CurrentPrincipal, id: str, body: AddressesBody
) -> dict[str, Any]:
    """The addresses of a subscription record sealed for the members of its organizations (`addresses.write`, ADR-1892
    section 6c): the owner's client for a person's own record, an active admin's client for a record of the
    organization; every other caller `404 not_found`; a stored record other than the opened one (another version, or
    the same version of a record created again) `409 version_conflict`. Appends one row per changed address in one
    statement."""
    user, record_id, now = user_id(principal), _path(id), context.clock()
    items = [(item.org_id, item.epoch, item.sealed) for item in body.addresses]
    opened = addresses.Opened(body.version, b64u_decode(body.sig))
    written = await _in_transaction(
        context, lambda c: addresses.write(c, record_id, user, opened, items, now=now, own=body.own())
    )
    return written.body()


@router.get("/v1/device/subscriptions", auth="device", right="device_eligible", read_resource="device.subscriptions")
async def list_device_subscriptions(
    context: Context,
    principal: ActiveDevice,
    *,
    owner_id: str | None = None,
    kind: Literal["claude_subscription", "openai_subscription"] = "claude_subscription",
) -> dict[str, Any]:
    """The metadata of every subscription of the owner of `kind`. The second program's while `multi_agent` is off: an
    empty list whose notice is cleared all the same, as `GET /v1/device/credentials/{owner}/{kind}` does."""
    device, owner, now = device_id(principal), _path(owner_id or ""), context.clock()
    served = kind == KIND or _programs_on(context)

    def work(connection: Any) -> dict[str, Any]:
        if not holds(connection, device, owner, context.config.platform_root_key):
            raise HubError("not_found")
        notices.clear(connection, device, owner, kind, now)
        found = store.owner_records(connection, owner, kind) if served else []
        return {"subscriptions": [store.device_row(item) for item in found]}

    return await _in_transaction(context, work)


@router.get(
    "/v1/device/subscriptions/{id}", auth="device", right="device_eligible", read_resource="device.subscription"
)
async def get_device_subscription(context: Context, principal: ActiveDevice, id: str) -> dict[str, Any]:
    device, record_id, programs = device_id(principal), _path(id), _programs_on(context)

    def work(connection: Any) -> dict[str, Any]:
        identity = records.load_subscription(connection, record_id)
        if identity is None or (identity.kind != KIND and not programs):
            raise HubError("not_found")
        if not holds(connection, device, identity.owner.id, context.config.platform_root_key):
            raise HubError("not_found")
        return store.answer(identity)

    return await _in_transaction(context, work)


@router.get(
    "/v1/device/subscription-addresses",
    auth="device",
    right="device_eligible",
    read_resource="device.subscription_addresses",
)
async def list_device_addresses(
    context: Context, principal: ActiveDevice, *, owner_id: str | None = None
) -> dict[str, Any]:
    """Per subscription record of the owner the sealed addresses the hub holds and the organizations one is due in
    (`addresses.measured_addresses`, ADR-1892 section 6c), for the device that measures the owner; any other device
    `404 not_found`."""
    device, owner, now = device_id(principal), _path(owner_id or ""), context.clock()
    root = context.config.platform_root_key

    def work(connection: Any) -> dict[str, Any]:
        if not holds(connection, device, owner, root) or not renewal.measures_owner(
            connection, owner=owner, device=device, now=now, root_key=root
        ):
            raise HubError("not_found")
        platform = platform_state(connection, root)
        return {"addresses": addresses.measured_addresses(connection, owner, device, platform)}

    return await _in_transaction(context, work)


@router.put("/v1/device/subscriptions/{id}/addresses", auth="device", right="device_eligible")
async def put_device_subscription_addresses(
    context: Context, principal: ActiveDevice, id: str, body: AddressesBody
) -> dict[str, Any]:
    """The addresses of a record sealed by the device that measures its owner (`addresses.write_measured`)."""
    device, record_id, now, root = (
        device_id(principal),
        _path(id, write=True),
        context.clock(),
        context.config.platform_root_key,
    )
    items = [(item.org_id, item.epoch, item.sealed) for item in body.addresses]
    opened = addresses.Opened(body.version, b64u_decode(body.sig))

    def work(connection: Any) -> addresses.Written:
        return addresses.write_measured(
            connection,
            record_id,
            device,
            opened,
            items,
            now=now,
            own=body.own(),
            platform=platform_state(connection, root),
            measures=lambda owner: (
                holds(connection, device, owner, root)
                and renewal.measures_owner(connection, owner=owner, device=device, now=now, root_key=root)
            ),
        )

    return (await _in_transaction(context, work)).body()


def _device_write_allowed(
    connection: Any, found: records.Identity | None, device: UUID, now: datetime, *, root_key: bytes
) -> bool:
    """A write without a request (module docstring): a stored further subscription (`found`) that is re-sealed, renewed
    by the measuring device or by another central executor that takes the measurement of an owner measured centrally, or
    - while the owner is not measured centrally, or by a device of an organization - renewed by the device that wrote
    the stored version."""
    if found is None:
        return False
    # rules 1 to 5 of a write without a request (`renewal.may_renew`), the one rule of every subscription
    # login of either program
    return renewal.may_renew(
        connection,
        owner=found.owner.id,
        device=device,
        epoch=found.epoch,
        header_text=found.header_text,
        now=now,
        root_key=root_key,
    )


@router.put("/v1/device/subscriptions/{id}", auth="device", right="device_eligible")
async def put_device_subscription(
    context: Context, principal: ActiveDevice, id: str, body: DevicePutBody
) -> dict[str, Any]:
    device, record_id, now = device_id(principal), _path(id, write=True), context.clock()
    owner_id, enabled, root = UUID(body.owner_id), _org_on(context), context.config.platform_root_key
    if body.renewed is not None and (body.request_id is not None or body.address is not None):
        raise HubError("request_invalid", detail={"pointers": ["/renewed"]})
    kind = _written_kind(context, body.record)
    program = kind in PROGRAM_KINDS
    bind_scheduler(context)

    def admitted(connection: Any, found: records.Identity | None) -> bool:
        """The write is one of the module docstring: without a request a re-seal or a renewal, else the login the
        request asks for - for the second program of exactly the record its `slot` names."""
        if body.request_id is None:
            return _device_write_allowed(connection, found, device, now, root_key=root)
        request = UUID(body.request_id)
        return authorizes_write(connection, device, owner_id, request_id=request, kind=kind, now=now) and (
            not program or login_record(connection, request) == record_id
        )

    def work(connection: Any) -> tuple[records.Change, Effects]:
        effects = Effects()  # of this attempt only: an attempt aborted as a deadlock victim sends none
        # an organization's subscription (ADR-1892): a new one only while the switch is on; a stored one is renewed
        # whatever the switch, because the elected device renews it at the provider, which rotates the refresh token,
        # and a refused write would leave the hub with a dead login; the device holds its key
        org = is_org(connection, owner_id)
        # the writer first without a lock, then the owner's lock, which the write takes next anyway, and the writer
        # again under it: two writers of one organization never both hold its row shared and then both ask for it
        # exclusively (`PUT /v1/device/credentials/{owner}/{kind}`)
        if not writes_for(connection, device, owner_id, root, share=False):
            raise HubError("forbidden")
        owner = records.Owner(owner_id, records.ORG if org else records.USER)
        records.lock_owner(connection, owner_id, owner.kind)
        found = records.load_subscription(connection, record_id)
        if found is not None and found.primary:
            raise HubError("forbidden")
        if found is not None and (found.owner.id != owner_id or found.kind != kind):
            found = None  # no record of this write; `put_identity` refuses the used ID
        stored = org and found is not None
        if org and not (enabled or stored):
            raise HubError("forbidden")
        if not writes_for(connection, device, owner_id, root) or not admitted(connection, found):
            raise HubError("forbidden")
        # a login never brings a removed record of either program back, also one that was open at the removal: judged
        # under the owner's lock, which the removal holds as well; a further subscription of the second program is
        # created once per login, an organization's only while its switch is on
        brought_back = found is None and records.removed(connection, owner, record_id)
        create = not brought_back and (
            not program
            or (
                (not org or _creates_program(context))
                and body.request_id is not None
                and bound_record(connection, UUID(body.request_id)) is None
            )
        )
        author = records.Author(id=device, kind="device", sig_public=records.device_key(connection, device))
        # a login the owner asked for, or one the platform made itself, which names the account's address without a
        # request; renewals and re-seals name none
        account = body.request_id is not None or body.address is not None
        change = records.put_identity(
            connection,
            owner=owner,
            org_subscriptions=enabled or stored,
            record_id=record_id,
            record=body.record,
            expected_version=body.expected_version,
            author=author,
            now=now,
            root_key=context.config.platform_root_key,
            kind=kind,
            create=create,
            given=given(body.address, body.addresses, needed=body.request_id is not None),
            expected_sig=sig_bytes(body.expected_sig),
            said="login" if account or body.renewed is True else "kept",
        )
        if body.request_id is not None and not bind_record(
            connection, UUID(body.request_id), str(record_id), SUBSCRIPTION_LOGINS
        ):
            raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
        if change.stored:
            # ADR-1892 section 6e: a login, and a write that names an address (a new version of a pool secret), may name
            # a new account, so it ends the stored addresses and brings its own; renewals and re-seals keep them, and an
            # idempotent repeat stores no version
            addresses.with_record(
                connection,
                addresses.Record(record_id, change.version, device, now),
                given(None, body.addresses).addresses,
                allowed=lambda: addresses.reached(
                    connection,
                    owner_id,
                    device,
                    org=org,
                    platform=platform_state(connection, root),
                    pooled=addresses.pooled(connection, record_id),
                ),
                replace=account,
                required=(owner_id,) if account and org else (),
            )
            if found is not None:
                claims.written(
                    connection,
                    record_id,
                    device,
                    login=change.version if account else None,
                    renewed=body.renewed is True,
                    now=now,
                )
            if found is not None and not account:
                accounts.login_renewed(
                    connection, record_id, version=found.version, stored_at=found.updated_at, now=now
                )
        if org and not program and found is None and change.stored:
            _created_use(connection, device, owner_id, record_id, now)
        _decide_again(connection, effects, owner_id, record_id, now, kind=kind)
        if account and change.stored:
            _continue_tasks(connection, effects, owner, kind, now)
        return change, effects

    change, effects = await _in_transaction(context, work, once_more=True)
    # committed: the prepared candidate lists that hold the record are built right after the answer (ADR-1963)
    candidate_rows.moved(record=record_id)
    await _after(context, change, owner_id, [])
    effects.flush()
    return {"version": change.version}


@router.post("/v1/device/renewal-claims", auth="device", right="device_eligible")
async def post_renewal_claim(context: Context, principal: ActiveDevice, body: ClaimBody) -> dict[str, Any]:
    """The device claims the renewal of a stored subscription login, primary or further, of either program, before it
    asks the provider (`agent_hub.credentials.claims`). `claimed` false: it is not the elected device, the record is
    gone or has another version, or another device holds the claim; the device then asks the provider for nothing. A
    granted claim has a `claim_id`. With `returned` the device gives the claim of that ID back instead: its request
    ended without a new login."""
    device, owner, now = device_id(principal), UUID(body.owner_id), context.clock()
    record, root = UUID(body.subscription_id), context.config.platform_root_key
    window, kinds = context.config.device_online_seconds, polling.subscription_kinds(context.config.features)

    def work(connection: Any) -> dict[str, Any]:
        # the writer first without a lock, then the owner's lock, as `put_device_subscription`: the claim and every
        # write of the record are decided one after the other, on the record and the election of that moment
        if not writes_for(connection, device, owner, root, share=False):
            raise HubError("forbidden")
        records.lock_owner(connection, owner, records.ORG if is_org(connection, owner) else records.USER)
        if body.returned:
            claim = None if body.claim_id is None else UUID(body.claim_id)
            claims.give_back(connection, owner=owner, record=record, device=device, claim=claim)
            return {"claimed": False}
        found = records.load_subscription(connection, record)
        elected = polling.polls_for(
            connection, device, owner, now, window, central=measuring(connection, root), kinds=kinds
        )
        if not elected or found is None or found.owner.id != owner or found.kind not in kinds:
            return {"claimed": False}
        if found.version != body.version:
            return {"claimed": False}
        taken = claims.take(
            connection,
            record=record,
            device=device,
            version=body.version,
            now=now,
            may_hand_over=lambda sender: may_hand_over(connection, sender, owner, root),
        )
        return {"claimed": False} if taken is None else {"claimed": True, "claim_id": str(taken)}

    return await _in_transaction(context, work)


# --- an organization's subscriptions (ADR-1892), behind the switch `org_subscriptions` -----------------------------


@router.get(
    "/v1/orgs/{org}/subscriptions",
    auth="browser",
    right="org:admin",
    read_resource="org.subscriptions",
    feature=ORG_SUBSCRIPTIONS,
)
async def get_org_subscriptions(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    records: str | None = None,
    list: str | None = None,
    part: str | None = None,
    need: str | None = None,
    state: str | None = None,
    sort: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> Response:
    """With `list=one` (PR-3381) every subscription of the organization, of both providers, in one list and one shape
    (`onelist.rows`, newest change first), its KAS login, which is no subscription, in the field `kas` (null without
    one and for a session, below), and with `records=sealed` every sealed record in the one array `records`; the other
    fields are the same. Both forms are made of the same reads. Without it the form an older client knows:

    The organization's subscriptions with reading, state and need, as the owner's list shows its own
    (`store.rows_for`), its subscriptions of the second agent program (`program_records`, ADR-1882 as amended on
    2026-12-21 and 2026-12-24: the primary one first, then the further ones, each with the same row and the sealed
    record itself, which an admin's client opens with the organization's key and seals again with every rotation of it;
    after them its KAS login, ADR-418 as amended on 2026-12-23, `orgkas.listed`), whether its credential key waits for a
    rotation (`rotation_due`) and which of them wait for an admin's login or check (`owner_requests`, the rule of the
    tile "Needs a decision", `summary.org_asking`, so the page lists exactly the cases the tile counts): every
    active admin reads the same; anybody else `404 not_found`. The request checks no signature: a record whose check is
    not made yet is named in `unchecked` instead, never in `owner_requests`, and the hub makes the check right after the
    answer (`agent_hub.subscriptions.checks`, ADR-1882 "Built: a limit per program" point 7). With `records=sealed` also
    every subscription record sealed as stored (`records`, `onelist.sealed`, ADR-1892 amendment of 2026-12-23), so
    an admin's client opens them in one request, and their addresses sealed for the members with the ones that are due
    (`addresses`, `addresses.org_addresses`, ADR-1892 section 6c), which that client then writes. An admin's agent
    paired to a platform session never gets the KAS login (`agent_hub.credentials.orgkas`, "Never to a session"): its
    `kas` item is left out.

    With `limit` at most that many rows of `subscriptions` and of `program_records` with `subscriptions_total` and
    `program_records_total`, and at most as many keys of `owner_requests` and `unchecked`, whose `count` stays the whole
    number; with `part` (`subscriptions`, `program_records`) one page of that list alone with `next_before` and
    `total`. A page reads only its own rows. With `part` `records=sealed` adds `records` and `addresses` of the
    page's rows alone. `need=1`, `state` and `sort` (`attention`, `waiting`; `choice`) go with `limit` or `part`: they
    choose and order the rows of the lists, never the figures and requests beside them.

    With `list=one` they all hold for the one list (`onelist.paged`), which has the one part `subscriptions`: `limit`
    also names `primary_held` (whether the organization holds its primary subscription of the second program, listed or
    not) and with `sort` `waiting_total` and `unlisted`, and `records` and `addresses` are those of the listed rows."""
    user, found, now = user_id(principal), path_id(org), context.clock()
    root, session = context.config.platform_root_key, session_paired(principal)
    if records not in (None, "sealed"):
        raise HubError("request_invalid", detail={"pointers": ["/records"]})
    sealed, one = records == "sealed", onelist.asked(list)
    parts = orgowned.PARTS[:1] if one else orgowned.PARTS
    wanted = ordered.asked(parts, part=part, before=before, limit=limit)
    asked = _choice(wanted, (choice.ATTENTION, choice.WAITING), need=need, state=state, sort=sort)
    # a login of the second program can only be started with `multi_agent` on, so only then one of its records asks
    programs = context.config.features.enabled(MULTI_AGENT)

    def work(connection: Any) -> tuple[dict[str, Any], Sequence[str]]:
        # the answer and every record without a check, also those a `limit` leaves out of it
        # one snapshot for the admin right and every record, the KAS login included: a record
        # stored after the caller's demotion committed is never served on a right read before it (ADR-418 as amended);
        # no statement of it takes a row lock (`rotation_due` reads its readers with `share=False`), so an append to
        # the organization's log after the snapshot began never fails it with a serialization error
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        rights.require(connection, user, rights.ORG_ADMIN, org_id=found)
        held = orgowned.org_records(connection, found)
        kas = [] if session else orgkas.listed(connection, found)
        lists: dict[str, Any]
        read: onelist.Read | None = None
        if wanted is not None:
            shown_records = store.listed(connection, held)
            if one:
                lists = onelist.paged(held, shown_records, onelist.reader(connection, found, now), wanted, asked)
                if wanted.part is None:
                    second = any(item.primary and item.kind != KIND for item in held)
                    lists |= {"kas": kas[0] if kas else None, "primary_held": second}
                else:
                    lists["part"] = wanted.part
            else:
                lists = orgowned.limited(
                    shown_records, kas, wanted, lambda kept: store.rows_for(connection, found, now, kept), asked
                )
            if wanted.part is not None:
                if sealed:
                    lists |= _sealed(connection, found, held, every=one, of=lists[wanted.part])
                return lists, []
        else:
            read = onelist.read(connection, found, now, held)  # every row once, for the list and for what asks
            if one:
                lists = {"subscriptions": onelist.rows(connection, found, read), "kas": kas[0] if kas else None}
            else:
                rows, program = orgowned.program_rows(read.identities, read.rows)
                lists = {"subscriptions": rows, "program_records": [*program, *kas]}
        due = orgowned.rotation_due(connection, found, root)
        platform = platform_state(connection, root)
        asking, unchecked = summary.org_asking(connection, found, platform, now, programs=programs, found=read)
        if sealed:
            listed = lists["subscriptions"] if one and wanted is not None else None
            lists |= _sealed(connection, found, held, every=one, of=listed)
        shown = None if wanted is None else wanted.limit
        answer = {
            **lists,
            "rotation_due": due,
            "owner_requests": {"count": len(asking), "subscriptions": asking[:shown]},
            "unchecked": {"count": len(unchecked), "subscriptions": unchecked[:shown]},
        }
        return answer, unchecked

    body, waiting = await _in_transaction(context, work)
    answer = await _encoded(body)
    missing = [UUID(record) for record in waiting]
    answer.background = BackgroundTask(checks.answered, context, found, missing)  # runs after the answer's last byte
    return answer


class TransferBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/subscription-transfers` (ADR-1892 section 4)."""

    model_config = ConfigDict(extra="forbid")
    id: Uuid
    direction: Annotated[str, Field(pattern="^(to_org|to_user)$")]
    filter: Annotated[str, Field(max_length=200, pattern="^[ -~]*$")]
    subscriptions: list[Uuid] = Field(min_length=1, max_length=orgowned.MAX_ITEMS)


class TransferItemBody(BaseModel):
    """Body of `PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}`: the record sealed for the new
    owner, or the client's reason why it could not move it (`failed`)."""

    model_config = ConfigDict(extra="forbid")
    record: dict[str, Any] | None = None
    expected_version: Version | None = None
    expected_sig: Signature | None = None
    failed: Annotated[str, Field(pattern="^[a-z0-9_]{1,64}$")] | None = None
    address: OwnerAddressBody | None = None
    """The account's address sealed for the new owner, always with a record (ADR-1892 section 6e)."""
    addresses: Addresses | None = None
    use: UseBody | None = None
    """The mirror of the moved record's sealed use, only with `record` (`_moved_use`); None from an older client."""
    own_words: Annotated[bool, Field(strict=True)] | None = None
    """Whether the sealed body holds a name, a note or a use, only with `record`; None from an older client."""


Epoch = Annotated[int, Field(strict=True, ge=1, le=2147483647)]


class RotateBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/credentials/rotate` (ADR-1892 section 2): `records` holds every record of an
    organization with at most `orgowned.MAX_ROTATED` of them; more, up to every record an organization can hold
    (`orgowned.MAX_FULL`), are refused there with the reason `rotation_in_parts` (`orgowned.rotate_org`), which says
    what to do; so is more ciphertext than `orgowned.MAX_ROTATED_CHARS`, and the route takes a body of 4 MiB so that
    such a request gets that answer. A longer list is no rotation: the model refuses it at its first item too many and
    reads no further, so a body of 4 MiB full of empty items costs no validation of each (ADR-1191)."""

    model_config = ConfigDict(extra="forbid")
    epoch: Epoch
    wraps: list[dict[str, Any]] = Field(min_length=1, max_length=1000)
    records: list[dict[str, Any]] = Field(max_length=orgowned.MAX_FULL)


class RotationRecordsBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/credentials/rotations/{id}/records` (ADR-1882): one part of the records."""

    model_config = ConfigDict(extra="forbid")
    epoch: Epoch
    records: list[dict[str, Any]] = Field(min_length=1, max_length=orgowned.MAX_PART)


class RotationFinishBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/credentials/rotations/{id}/finish` (ADR-1882)."""

    model_config = ConfigDict(extra="forbid")
    epoch: Epoch
    wraps: list[dict[str, Any]] = Field(min_length=1, max_length=1000)


@router.post(
    "/v1/orgs/{org}/subscription-transfers",
    auth="browser",
    right="org:admin",
    feature=ORG_SUBSCRIPTIONS,
)
async def post_subscription_transfer(
    context: Context, principal: CurrentPrincipal, org: str, body: TransferBody
) -> dict[str, Any]:
    """Record a transfer job (`orgowned.start_transfer`); it moves nothing itself."""
    user, found, now = user_id(principal), path_id(org), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        return orgowned.start_transfer(
            connection,
            org=found,
            user=user,
            transfer_id=UUID(body.id),
            direction=body.direction,
            filter_text=body.filter,
            subscriptions=[UUID(item) for item in body.subscriptions],
            now=now,
            create_further=_creates_program(context),
        )

    return await _in_transaction(context, work)


@router.get(
    "/v1/orgs/{org}/subscription-transfers",
    auth="browser",
    right="org:admin",
    read_resource="org.subscription_transfers",
    feature=ORG_SUBSCRIPTIONS,
)
async def get_subscription_transfers(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    """The organization's newest transfer jobs, for every active admin."""
    user, found = user_id(principal), path_id(org)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=found)
        return {"transfers": orgowned.transfers_of(connection, found)}

    return await _in_transaction(context, work)


@router.get(
    "/v1/orgs/{org}/subscription-transfers/{id}",
    auth="browser",
    right="org:admin",
    read_resource="org.subscription_transfer",
    feature=ORG_SUBSCRIPTIONS,
)
async def get_subscription_transfer(context: Context, principal: CurrentPrincipal, org: str, id: str) -> dict[str, Any]:
    """One transfer job with every item, for every active admin."""
    user, found, transfer = user_id(principal), path_id(org), _path(id)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=found)
        return orgowned.transfer_view(connection, found, transfer)

    return await _in_transaction(context, work)


@router.put(
    "/v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}",
    auth="browser",
    right="org:admin",
    max_body=EVENT_BATCH_BYTES,
    feature=ORG_SUBSCRIPTIONS,
)
async def put_subscription_transfer_item(
    context: Context, principal: CurrentPrincipal, *, org: str, id: str, subscription: str, body: TransferItemBody
) -> dict[str, Any]:
    """Store one record of a job under its new owner (`orgowned.put_item`), or end it `failed`."""
    user, found, now = user_id(principal), path_id(org), context.clock()
    transfer, record_id = _path(id, write=True), _path(subscription, write=True)
    if (body.failed is None) == (body.record is None) or (body.record is None) != (body.expected_version is None):
        raise HubError("request_invalid", detail={"pointers": ["/record"]})
    if body.use is not None and body.record is None:
        raise HubError("request_invalid", detail={"pointers": ["/use"]})
    if body.own_words is not None and body.record is None:
        raise HubError("request_invalid", detail={"pointers": ["/own_words"]})
    bind_scheduler(context)
    ended: list[str] = []
    left: list[bool] = []

    def work(connection: Any) -> tuple[records.Change | None, UUID | None, Effects]:
        effects = Effects()  # of this attempt only: an attempt aborted as a deadlock victim sends none
        if body.failed is not None:
            # the item's state: `failed`, or that of an item that was no longer pending (`orgowned.fail_item`)
            ended.append(
                orgowned.fail_item(
                    connection,
                    org=found,
                    user=user,
                    transfer_id=transfer,
                    record_id=record_id,
                    reason=body.failed,
                    now=now,
                )
            )
            return None, None, effects
        # whom the record serves before the move: a trigger may write its use with the move itself
        served = store.serves(connection, record_id)
        change = orgowned.put_item(
            connection,
            org=found,
            user=user,
            transfer_id=transfer,
            record_id=record_id,
            record=dict(body.record or {}),
            expected_version=int(body.expected_version or 0),
            expected_sig=sig_bytes(body.expected_sig),
            author=user_author(connection, principal),
            now=now,
            root_key=context.config.platform_root_key,
            create_further=_creates_program(context),
            given=given(body.address, body.addresses, needed=True),
            use=None if body.use is None else (body.use.pool, body.use.orgs),
            own_words=body.own_words,
        )
        owner = orgowned.moved_record(connection, record_id)
        left.append(orgowned.without_login(connection, owner))
        if change.stored:
            _moved_use(connection, owner, body.use, now)
        if change.stored:
            _decide_again(connection, effects, owner.owner.id, record_id, now, kind=owner.kind)
            # a login of either program may be or become the person's primary record, which serves the person's own
            # sessions: they are decided again as after any change of an own record (the job's starter is that person,
            # `orgowned.put_item`)
            pending.credential(connection, effects, user, owner.kind, now)
            if not served.issuperset(store.serves(connection, record_id)):
                _continue_tasks(connection, effects, owner.owner, owner.kind, now)
        return change, owner.owner.id, effects

    change, owner_id, effects = await _in_transaction(context, work, once_more=True)
    if change is None:
        return {"state": ended[-1]}
    assert owner_id is not None  # a stored or repeated item names its record's owner
    await _after(context, change, owner_id, [])
    effects.flush()
    # a record that came back and serves no own session, while no other login does: the person is told
    outcome = {"own_sessions": False} if left[-1] else {}
    return {"state": "done", "version": change.version, **outcome}


@router.post(
    "/v1/orgs/{org}/credentials/rotate",
    auth="browser",
    right="org:admin",
    max_body=EVENT_BATCH_BYTES,
    feature=ORG_SUBSCRIPTIONS,
)
async def post_org_rotate(context: Context, principal: CurrentPrincipal, org: str, body: RotateBody) -> dict[str, Any]:
    """Rotate the organization's credential key (`orgowned.rotate_org`): an active admin's client after an admin
    left; an admin's agent paired to a platform session not while the organization holds its KAS login (`session`)."""
    user, found, now = user_id(principal), path_id(org), context.clock()
    session = session_paired(principal)

    def work(connection: Any) -> records.Rotation:
        return orgowned.rotate_org(
            connection,
            org=found,
            user=user,
            author=user_author(connection, principal),
            epoch=body.epoch,
            wraps=body.wraps,
            record_list=body.records,
            now=now,
            root_key=context.config.platform_root_key,
            session=session,
        )

    rotation = await _in_transaction(context, work, once_more=True)
    # committed: the prepared candidate lists with a record of the organization are built right after the answer
    candidate_rows.moved(owner=found)
    notices.hint_devices(rotation.devices, found)
    return {"epoch": body.epoch, "records": len(body.records)}


@router.post(
    "/v1/orgs/{org}/credentials/rotations/{id}/records",
    auth="browser",
    right="org:admin",
    feature=ORG_SUBSCRIPTIONS,
)
async def post_org_rotation_records(
    context: Context, principal: CurrentPrincipal, org: str, id: str, body: RotationRecordsBody
) -> dict[str, Any]:
    """Upload one part of the records of a rotation of the organization's credential key
    (`orgowned.put_rotation_records`); the organization's key and records stay as they are."""
    user, found, rotation, now = user_id(principal), path_id(org), path_id(id), context.clock()
    session = session_paired(principal)

    def work(connection: Any) -> int:
        return orgowned.put_rotation_records(
            connection,
            org=found,
            user=user,
            author=user_author(connection, principal),
            rotation=rotation,
            epoch=body.epoch,
            record_list=body.records,
            now=now,
            session=session,
        )

    return {"records": await _in_transaction(context, work)}


@router.post(
    "/v1/orgs/{org}/credentials/rotations/{id}/finish",
    auth="browser",
    right="org:admin",
    feature=ORG_SUBSCRIPTIONS,
)
async def post_org_rotation_finish(
    context: Context, principal: CurrentPrincipal, org: str, id: str, body: RotationFinishBody
) -> dict[str, Any]:
    """Rotate the organization's credential key with the records uploaded for the rotation
    (`orgowned.finish_rotation`)."""
    user, found, rotation, now = user_id(principal), path_id(org), path_id(id), context.clock()
    session = session_paired(principal)

    def work(connection: Any) -> tuple[records.Rotation, int]:
        return orgowned.finish_rotation(
            connection,
            org=found,
            user=user,
            author=user_author(connection, principal),
            rotation=rotation,
            epoch=body.epoch,
            wraps=body.wraps,
            now=now,
            root_key=context.config.platform_root_key,
            session=session,
        )

    rotated, count = await _in_transaction(context, work, once_more=True)
    # committed: the organization's key has a new epoch and its records are sealed anew, so the stored model lists that
    # show them are computed again, as after a rotation in one request (ADR-5092; memory only, no statement)
    listnames.named(orgs=(found,), everyone=True)
    notices.hint_devices(rotated.devices, found)
    return {"epoch": body.epoch, "records": count}


def _session_cache(context: HubContext, user: UUID, session: UUID) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        found = connection.execute("SELECT wg_id FROM hub.session WHERE id = %s", (session,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return cache.of_session(connection, session)

    return snapshot.read(context.pool, work)


@router.get("/v1/sessions/{session}/cache", auth="browser", right="task:read", read_resource="session.cache")
async def get_session_cache(context: Context, principal: CurrentPrincipal, session: str) -> dict[str, Any]:
    """The prompt cache measurement of one session (`cache.of_session`, contract change CACHE-LIFETIME): per gap,
    change of the subscription and cache lifetime the requests and their cache tokens. Whoever may read the session's
    task reads it; anybody else gets `404 not_found`, as for an unknown session."""
    return await asyncio.to_thread(_session_cache, context, user_id(principal), path_id(session))


def _org_cache(context: HubContext, user: UUID, org: UUID, since: datetime, until: datetime) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return cache.of_org(connection, org, since, until)

    return snapshot.read(context.pool, work)


@router.get("/v1/orgs/{org}/usage/cache", auth="browser", right="org:member", read_resource="org.usage.cache")
async def get_org_usage_cache(
    context: Context, principal: CurrentPrincipal, org: str, *, since: str | None = None, until: str | None = None
) -> dict[str, Any]:
    """The prompt cache measurement of the sessions of the workspace `org` over a span (`cache.of_org`, contract change
    CACHE-LIFETIME): per model, gap, change of the subscription and cache lifetime the requests and their cache tokens.
    `since` is required, `until` is now without one, and the span is at most `cache.SPAN` long
    (`agent_hub.analysis.reads.period`: `400 request_invalid` with the pointer otherwise). Every active member reads
    it; anybody else gets `404 not_found`, as for an unknown organization."""
    user, found = user_id(principal), path_id(org)
    query = {"since": since, "until": until}
    span = period(query, context.clock(), since_required=True, max_span=cache.SPAN)
    return await asyncio.to_thread(_org_cache, context, user, found, span.since, span.until)
