"""Routes of the credentials area (03-api.md sections 4.8 and 6.1).

| Route | Right |
|---|---|
| `GET /v1/me/credentials` | `user`: metadata of the caller's records, newest change first |
| `GET/PUT/DELETE /v1/me/credentials/{kind}` | `user`: the caller's record of `kind` (author = the caller) |
| `POST /v1/me/credentials/rotate` | `user`: `CK` rotation with every record re-encrypted, atomically |
| `GET /v1/device/credentials/{owner}/{kind}` | `device_eligible`: the device is eligible for the owner's `CK` |
| `PUT /v1/device/credentials/{owner}/{kind}` | `device_eligible`: answering a request (`request_id`) or a renewal |
| `GET /v1/me/personal-rules` | `user`: every own `personal_rules` record with its workgroup mirror, no text |
| `GET/PUT/DELETE /v1/personal-rules/{id}` | `user`: an own `personal_rules` record of one workgroup (ADR-478) |
| `GET /v1/device/personal-rules/{owner}?wg_id=` | `device_eligible`: the owner's record of the workgroup |
| `GET/PUT/DELETE /v1/orgs/{org}/kas` | `org:admin`: the organization's KAS login (`orgkas`, switch `org_kas`) |
| `POST /v1/orgs/{org}/kas/reveal` | `org:admin`, the person's own identity: the audit of a shown password |
| `POST /v1/orgs/{org}/kas/move` | `org:admin`: the caller's own `kas` record moves to the organization |

Of kind `github` these endpoints address the user's primary record only, and only user-owned records at all
(`agent_hub.credentials.records`, ADR-078 section 1); further and company records live behind the routes of
`agent_hub.github`. A device write needs an active device request of the owner addressed to the device whose kind
produces the credential kind (`agent_hub.requests.store.CREDENTIAL_KINDS`), except the renewal below.

The rules live in `agent_hub.credentials.records`. A device read clears the device's change notice of the owner and
kind, also when the answer is `404` (the record was deleted; a kind of the second program while the switch
`multi_agent` is off, below; also for an organization whose credential key the device holds: of an organization these
endpoints address only its primary record of the second program's subscription kind (`records.ORG_PRIMARY_KINDS`,
ADR-1882 as amended on 2026-12-21 and 2026-12-23), read and written by every device that holds the organization's
credential key, as its first-program subscriptions, and never a company record, ADR-078, so an older runner that
follows the notice of a company record gets `404` and the notice is cleared). After a committed change the eligible
devices get the hint `credentials {owner_id}` and, after a rotation, the recipients of the new wraps the `wraps`
frame/hint. Unknown kinds and foreign owners are `404 not_found` for reads and `403 forbidden` for device writes.

**Renewal without a request** (the owner decision of 2026-12-14: the second agent program's credentials are handled
exactly like the first program's; since 2026-12-27 a person's own first-program login, which may be a full login with
a refresh token, is renewed the same way). A device writes the owner's stored record of a kind of `RENEWABLE` with
`renewal: true` instead of a `request_id` - exactly one of the two, else `400 request_invalid` with the pointer
`/renewal` - by the rule of the further subscriptions (`PUT /v1/device/subscriptions/{id}`,
`agent_hub.credentials.renewal.may_renew`): the device the hub names for the owner in `quota_poll_owners`, or the one
that wrote the stored version and finishes a renewal after the election moved; announced with `subscriptions.api` 7
for the second program's kind and with `subscriptions.primary_renewal` for the first program's. The record is
checked as every device write (`records.put_record`: form, author = the device, header owner and kind, the current
epoch, `409 version_conflict` against `expected_version`). Any other kind or device `403 forbidden`; without a stored
record `404 not_found`.

**The switch `multi_agent`** (condition 3 of the owner decision of 2026-12-14). The second program's kinds
(`records.PROGRAM_KINDS`) belong to the feature: while it is off in the hub's environment every route here answers them
like an unknown kind (`records.kinds_on`: reads and the owner's writes `404 not_found`, the device's write and its
renewal `403 forbidden`). A record of them stored while the switch was on is still rotated with the owner's `CK`
(`records.rotate`), which notes the change for the eligible devices; the device's read of such a kind answers `404`
and clears that notice, so the owner leaves `credentials_changed` like after any read.

A stored model credential of either agent program (`agent_hub.sessions.model_kinds.MODEL_KINDS`), by the owner or by a
device answering the owner's request, lets the owner's tasks that failed because they had no access of that kind
continue (`agent_hub.sessions.model_retry`, ADR-079; the attempts are created waiting in the same transaction, and the
scheduler's worker places them right after the answer, ADR-2431). A login the platform made itself - a device's write
without a request that names the account's `address` - does the same; a renewal continues no task that already waits,
and counts, like every newer record, for a start it landed in (`model_retry.planned`). A stored or removed record
of a model access keeps, in its transaction, the open decision of the owner's live sessions, which the hub makes right
after the answer (`agent_hub.models.pending`, ADR-818 section 6, ADR-1191 section 4). A login of an organization's own
subscription continues the hosted orchestrators of its members that wait for an access
(`model_retry.after_org_credential`).

The owner's write of a subscription of either program (`records.SUBSCRIPTION_KINDS`) may name the account behind the
sealed token (`account_ref`, HOT-39, ADR-081 section 8; any other kind with it is `400 params_invalid`): when that
account is already a subscription of the same program of one of the owner's organizations nothing is stored (`409
subscription_duplicate_account`, `agent_hub.subscriptions.accounts.refuse_duplicate`); otherwise the naming is kept with
the record, and a write without it forgets the previous naming until the next measurement names the account again. A
write that names the account the upload of the current version named, a naming no measurement of another account
replaced since, is a login of the same account (`accounts.same`, read before the write; a measured naming alone never
is): it keeps the used-up marks of the own subscription, as a device's renewal of a stored login does; every other new
version of an own subscription ends them in the transaction of its write (`agent_hub.models.occasions.new_version`,
ADR-818 section 6 amendment 2026-12-17).
**The account's address (ADR-1892 section 6e, `agent_hub.credentials.given`).** A subscription is stored only with the
e-mail address of its account: an upload of the user's own record and a login on a device bring `address`, sealed under
the owner's credential key, and `addresses`, sealed for the members of organizations; without `address` (and, for an
organization's record, its own entry of `addresses`) the write is `400 request_invalid` with the reason
`address_required`. They are stored in the transaction of the record (`agent_hub.subscriptions.addresses.with_record`);
an upload of another account - or of one it does not name - and every login end the former ones first. A renewal keeps
them, and so does a write that says that the login is the stored one, which needs no `address` (below).

**A write that leaves the login alone** (`same_login: true`, PR-3381, ADR-1882 as amended on 2026-12-27). The owner's
primary subscription is renamed and annotated through this route, and the hub cannot open the record to see that only
the owner's words changed. So the owner's client says so, as it states the mirror of a sealed use: such a write ends no
used-up mark, no block and no stored address, keeps the naming of the account it does not name, and is no occasion to
decide the access of sessions again. `PUT /v1/subscriptions/{id}` does decide again after every write, because the
record's sealed use may have changed; a primary login lends nobody anything. A false statement keeps only limits and
the account's naming of the writer's own subscription. A kind that is no subscription with it, and a write without a
stored version to keep (`expected_version` 0), is `400 params_invalid`.

**A write that ends the login** (`logout: true`, ADR-1882 as amended on 2026-12-29). A logout seals the record without a
token, which the hub cannot see either, and it brings the `address` of its account, because a hub from before takes it
for a login. With the word no task continues, no used-up mark, block or stored address ends, a renewal the device still
makes for the former login ends, and the access of the owner's live sessions is decided again. The hub keeps the version
that ended the login (`records.LOGGED_IN`), also over a new name, note or key, until a login is stored, so a session
that reports its missing access after the logout does not take it for a login either. It is refused where
`same_login` is, with it, and with an `account_ref`, which names the account of a login (`400 params_invalid`). A logout
by ID, `PUT /v1/subscriptions/{id}`, says the same word (`agent_hub.subscriptions.routes`).

A `telegram_bot` write names the bot's plaintext ID (`bot_id`; required for this kind, `400 request_invalid` with
pointer `/bot_id` for every other kind or when missing), mirrored in `hub.telegram_bot_use` in the record's
transaction (`agent_hub.telegram.store`): another user's bot is `409 id_conflict` with reason `bot_in_use`. A device
writes it only while answering the owner's `telegram.link` and names the stored `bot_id` unchanged (`400
request_invalid`, pointer `/bot_id`, otherwise).

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.

**Personal rules per workgroup (ADR-478 section 3).** The general `personal_rules` record stays behind
`/v1/me/credentials/personal_rules`; the routes `/v1/personal-rules/{id}` address the user's records of one workgroup
(`agent_hub.credentials.personal_rules`): a browser write is signed by the caller or the caller's own-identity agent,
sealed under the caller's current `CK` and names the workgroup (`wg`, the plaintext mirror of the sealed one). A device
reads the owner's record of a workgroup when it holds the owner's `CK` (`404 not_found` otherwise, and when the owner
has no record of that workgroup). After a committed change the noticed devices get `credentials {owner_id}`; a write or
delete writes the account notification `credential_changed` (target `personal_rules`).

**The mission of a user's orchestrators.** The four kinds of `records.ORCHESTRATOR_KINDS` are one mission every
orchestrator of the user shares, the local ones and the hosted one: `GET/PUT/DELETE /v1/me/credentials/{kind}` serve
them to the user, to the user's own agents and to the user's hosted orchestrator. An agent that acts as a session of a
task (`agent_hub.modes.choice.session_agent`) gets `403 forbidden` with reason `orchestrator_only`, and the list
`GET /v1/me/credentials` leaves them out for it. A device reads and writes them never: its routes answer them like an
unknown kind (`404 not_found`, `403 forbidden`), and no device is noticed of a change (`notices.note_change`). A new
version of the state, which an orchestrator writes on every pass, makes no account notification; the other three make
`credential_changed` like every record.

**The organization's KAS login (the owner decision of 2026-12-23, ADR-418 and ADR-1892 as amended).** The
organization's KAS login is on exactly while both switches `org_kas` and `org_subscriptions` (whose wraps give the
admins the organization's key) are on (`org_kas_on`); with either off everything is as with `org_kas` off. While it is
on, the KAS login is the organization's (`agent_hub.credentials.orgkas`): the routes `/v1/orgs/{org}/kas` serve every
active admin of the organization (`404 not_found` for anybody else, an unknown or malformed organization, and while it
is off), and a user's `PUT /v1/me/credentials/kas` is `403 forbidden` with reason `org_owned` - a user's record from
before stays readable, deletable and rotated with the user's `CK` until its owner moves it (`POST
/v1/orgs/{org}/kas/move`). The reveal route takes the person's own identity with its request alone and the person's
agent with full access with the proof of its own key (ADR-4749 D5, ADR-4880; `orgkas.reveal`); the agent of an
ordinary session and every agent without full access is `403 forbidden` with reason `human_only`. The person's hosted
orchestrator uses the login like the agent the person connected (ADR-4749 D6, `orgkas.allow`); the agent of an
ordinary session uses none of these routes. A write, delete or move by the caller's agent writes the account
notification `credential_changed` (target `kas`); the
organization's record notes no change for any device, since no device reads it (the device routes serve an
organization only its records of `records.ORG_PRIMARY_KINDS`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field

from agent_hub.agents.identity import actor, audience_of
from agent_hub.agents.notify import account_change
from agent_hub.agents.scope import session_paired
from agent_hub.agents.store import agent_author_key
from agent_hub.credentials import claims, notices, orgkas, personal_rules, records, renewal
from agent_hub.credentials.eligibility import holds, is_eligible, is_org, writes_for
from agent_hub.credentials.given import KINDS as ADDRESSED
from agent_hub.credentials.given import Addresses, OwnerAddressBody, given
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import ORG_KAS, ORG_SUBSCRIPTIONS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.models import candidate_rows, listnames, occasions, pending
from agent_hub.modes.choice import session_agent
from agent_hub.notifications.rules import Notification, publish_rows_async
from agent_hub.orgs import rights
from agent_hub.orgs.append import AGENT_APPENDER
from agent_hub.orgs.logs import member_orgs, platform_state
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.requests.store import SUBSCRIPTION_LOGINS, authorizes_write, bind_record, login_record
from agent_hub.scheduler import settings as scheduler_settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import Audience, publish
from agent_hub.subscriptions import accounts, addresses
from agent_hub.telegram import store as telegram
from agent_hub.workgroups.routes import path_id

router = HubRouter()
MAX_SAFE_INTEGER = 2**53 - 1
Version = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_INTEGER)]
UUID7 = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
ROTATION_RECORDS = len(records.KINDS)
"""The records of one rotation: a rotation holds every primary record of the user, at most one of each kind
(`records.rotate`; `maxItems` of `contracts/api/me-credentials-rotate.request.json` is the same number)."""


Signature = Annotated[str, Field(pattern="^[A-Za-z0-9_-]{85}[AQgw]$")]
"""The signature of the stored record the caller opened (`expected_sig`): another one of the same version is a conflict
too, so a record deleted and created again under its ID is never overwritten."""


def sig_bytes(value: str | None) -> bytes | None:
    """`expected_sig` as `records` compares it."""
    return None if value is None else b64u_decode(value)


class RecordBody(BaseModel):
    """A record and the version it replaces (the record form is checked by `records`)."""

    model_config = ConfigDict(extra="forbid")
    record: dict[str, Any]
    expected_version: Version


BotId = Annotated[int, Field(strict=True, ge=1, le=MAX_SAFE_INTEGER)]
"""The plaintext bot ID of a `telegram_bot` record (the numeric prefix of its sealed token)."""


class PutBody(RecordBody):
    """Body of `PUT /v1/me/credentials/{kind}`; `account_ref` only for a subscription of either program
    (`records.SUBSCRIPTION_KINDS`, HOT-39), `bot_id` only and always for `telegram_bot` (`records.put_record`),
    `same_login` only for a new version of a subscription whose login is the stored one (module docstring)."""

    account_ref: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    bot_id: BotId | None = None
    address: OwnerAddressBody | None = None
    """The account's address of a subscription, always but with `same_login` (ADR-1892 section 6e); refused for every
    other kind."""
    addresses: Addresses | None = None
    same_login: Literal[True] | None = None
    logout: Literal[True] | None = None
    """The new version of a subscription holds no login any more (module docstring)."""
    expected_sig: Signature | None = None


class DevicePutBody(RecordBody):
    """Body of `PUT /v1/device/credentials/{owner}/{kind}`; `bot_id` the stored one for `telegram_bot`; exactly one of
    `request_id` (answering a device request) and `renewal` (the renewal of a kind of `RENEWABLE` by the elected
    measuring device; no re-seal - the owner's rotation of `CK` re-seals the record)."""

    request_id: Annotated[str, Field(pattern=UUID7)] | None = None
    renewal: Literal[True] | None = None
    bot_id: BotId | None = None
    address: OwnerAddressBody | None = None
    """The account's address of a subscription, always with a login (ADR-1892 section 6e)."""
    addresses: Addresses | None = None
    expected_sig: Signature | None = None
    renewed: Literal[True] | None = None
    """Only with `renewal`: the provider gave the device this login for the refresh token of the stored one, so it is no
    mark of a refused renewal (`agent_hub.credentials.claims.carry`)."""


RENEWABLE = frozenset({"claude_subscription", "openai_subscription"})
"""The kinds a device renews without a request (`renewal: true`): the primary subscription login of both programs, by
the rule of their further subscriptions (`agent_hub.credentials.renewal.may_renew`)."""


class RulesPutBody(RecordBody):
    """Body of `PUT /v1/personal-rules/{id}`: `wg` the workgroup of the record (ADR-478 section 3)."""

    wg: Annotated[str, Field(pattern=UUID7)]


class ReplacedRecord(BaseModel):
    """One stored record a rotation replaces, as the caller opened it (`records.rotate`)."""

    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=UUID7)]
    sig: Signature


class RotateBody(BaseModel):
    """Body of `POST /v1/me/credentials/rotate`."""

    model_config = ConfigDict(extra="forbid")
    epoch: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
    wraps: list[dict[str, Any]] = Field(min_length=1, max_length=1000)
    records: list[dict[str, Any]] = Field(max_length=ROTATION_RECORDS)
    replaced: list[ReplacedRecord] | None = Field(default=None, max_length=ROTATION_RECORDS)


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T], *, once_more: bool = False) -> T:
    """`work` in one transaction in a worker thread; with `once_more` a transaction PostgreSQL aborts as a deadlock
    victim is run once more, as the device outbox does (`agent_hub.outbox.routes`): the write of an own subscription
    ends its used-up marks (`occasions.new_version`) and appends audit rows, and an outbox push takes the lock of the
    audit chain and the same rows of `hub.access_limit` in either order (`agent_hub.outbox.process`, rule 2)."""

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


def _kind(context: HubContext, kind: str) -> str:
    """A kind these routes take in this hub (`records.kinds_on`: the second program's kinds only while the feature
    `multi_agent` is on), else `404 not_found` like an unknown kind."""
    if kind not in records.kinds_on(context.config.features):
        raise HubError("not_found")
    return kind


def _require_orchestrator(connection: Any, principal: CurrentPrincipal, kind: str) -> None:
    """The mission of a user's orchestrators is refused to an agent that acts as a session of a task (module
    docstring)."""
    if kind in records.ORCHESTRATOR_KINDS and session_agent(connection, principal):
        raise HubError("forbidden", detail={"reason": "orchestrator_only"})


def _account_change(connection: Any, user: UUID, kind: str, now: datetime) -> list[Notification]:
    """The account notification of a changed record, none for the state of the user's orchestrators (module
    docstring)."""
    if kind == records.ORCHESTRATOR_STATE:
        return []
    return account_change(connection, user, "credential_changed", now, target=kind)


def user_author(connection: Any, principal: CurrentPrincipal) -> records.Author:
    """The author of a user's write: the user (registered identity), or the user's own-identity agent whose
    certificate verifies under it (ADR-082 section 9.5)."""
    user, writer = user_id(principal), actor(principal)
    if writer.kind == AGENT_APPENDER:
        agent = UUID(writer.id)
        key = agent_author_key(connection, user, agent)
        return records.Author(id=agent, kind="agent", sig_public=key, user=user)
    found = records.identity_key(connection, user)
    if found is None:
        raise HubError("forbidden")
    return records.Author(id=user, kind="user", sig_public=found)


@router.get("/v1/me/credentials", auth="browser", right="user", read_resource="me.credentials")
async def get_credentials(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user = user_id(principal)

    def work(connection: Any) -> list[dict[str, Any]]:
        return records.list_records(connection, user, mission=not session_agent(connection, principal))

    return {"credentials": await _in_transaction(context, work)}


@router.get("/v1/me/credentials/{kind}", auth="browser", right="user", read_resource="me.credential")
async def get_credential(context: Context, principal: CurrentPrincipal, kind: str) -> dict[str, Any]:
    user, found_kind = user_id(principal), _kind(context, kind)

    def work(connection: Any) -> dict[str, Any] | None:
        _require_orchestrator(connection, principal, found_kind)
        return records.get_record(connection, user, found_kind)

    record = await _in_transaction(context, work)
    if record is None:
        raise HubError("not_found")
    return {"record": record}


def bind_scheduler(context: HubContext) -> None:
    """Bind the hub context of the scheduler's worker, which places the attempts of a stored model credential right
    after the answer (`model_retry.after_credential`, ADR-2431), as `PUT /v1/tasks/{task}/placement` binds it."""
    scheduler_signals.bind(context)
    scheduler_settings.bind(context.config)


def _said(body: PutBody, subscription: bool) -> tuple[bool, bool]:
    """What the write says of its login: it is the stored one, it ended (module docstring); at most one of the two."""
    words_only, logout = body.same_login is True, body.logout is True
    if (words_only or logout) and (not subscription or body.expected_version == 0):
        raise HubError("params_invalid")
    if logout and (words_only or body.account_ref is not None):
        raise HubError("params_invalid")
    return words_only, logout


@router.put("/v1/me/credentials/{kind}", auth="browser", right="user")
async def put_credential(context: Context, principal: CurrentPrincipal, kind: str, body: PutBody) -> dict[str, Any]:
    user, found_kind = user_id(principal), _kind(context, kind)
    subscription = found_kind in records.SUBSCRIPTION_KINDS
    if body.account_ref is not None and not subscription:
        raise HubError("params_invalid")
    words_only, logout = _said(body, subscription)
    if found_kind == records.KAS and org_kas_on(context):
        # the KAS login is the organization's (module docstring): no user stores or replaces one any more
        raise HubError("forbidden", detail={"reason": "org_owned"})
    bind_scheduler(context)

    def work(connection: Any) -> tuple[records.Change, list[Notification], Effects]:
        # the effects of this attempt only: an attempt aborted as a deadlock victim sends none (`_in_transaction`)
        effects = Effects()
        _require_orchestrator(connection, principal, found_kind)
        same = False
        if subscription:
            # HOT-39: an account that is an organization's subscription is never stored again as an own one
            accounts.refuse_duplicate(connection, user, body.account_ref, found_kind)
        records.lock_owner(connection, user)  # the write takes it next as well (`records.put_record`)
        if subscription:
            # the owner, the record, then its naming: the order of every write of a record and of a measurement
            accounts.hold(connection, user, found_kind)
            # a login of the account the current version holds (the sync of the owner's tool) keeps the marks of the
            # own subscription (`occasions.new_version`), as a logout does; read before this upload names its account
            same = words_only or logout or accounts.same(connection, user, body.account_ref, found_kind)
        # the time of the write is read once the owner's principal is held: a push that held it meanwhile (a mark, a
        # `429` of the former login) lies before the write, so neither the streak nor the grace counts it as the new
        # login's (`limits._STREAK`, `limits.GRACE`)
        now = context.clock()
        # a new login ends the used-up marks of the own subscription with the write itself (ADR-818 section 6); a
        # refused write rolls it back, and a deadlock with an outbox push runs the write once more (`_in_transaction`)
        occasions.new_version(
            connection, user, found_kind, now, expected_version=body.expected_version, same_account=same
        )
        if words_only and body.account_ref is None:
            accounts.login_kept(connection, user, now, found_kind)  # read against the version the write replaces
        change = records.put_record(
            connection,
            owner=user,
            kind=found_kind,
            record=body.record,
            expected_version=body.expected_version,
            author=user_author(connection, principal),
            now=now,
            root_key=context.config.platform_root_key,
            bot_id=body.bot_id,
            given=given(body.address, body.addresses, needed=not words_only),
            expected_sig=sig_bytes(body.expected_sig),
            said="ended" if logout else "kept" if words_only else "login",
        )
        if subscription and change.stored and not logout and not (words_only and body.account_ref is None):
            # a repeat of the stored bytes writes no version and names no account again: a measurement of another
            # account since the write keeps its naming, and so does a write that leaves the login alone; the naming of a
            # login that ended stays that of the former version, as after a logout by ID
            accounts.uploaded(connection, user, body.account_ref, now, found_kind)
        if change.stored and found_kind in ADDRESSED:
            # ADR-1892 section 6e: the upload brings the account's address for the owner's organizations. One of
            # another account - or of one it does not name (`account_ref`) - ends the stored ones first
            addresses.with_record(
                connection,
                addresses.Record(UUID(str(body.record["header"]["id"])), change.version, user, now),
                given(None, body.addresses).addresses,
                allowed=lambda: [str(org.id) for org in member_orgs(connection, user)],
                replace=not same,
            )
        account = _account_change(connection, user, found_kind, now)
        if words_only:
            if change.stored:
                claims.carry(connection, [UUID(str(body.record["header"]["id"]))])
                # a new version of the record all the same: the owner's stored model lists read its version and the
                # time of its write, so they are computed again after the commit (ADR-5092; no statement)
                effects.signal(listnames.SIGNAL, user=user)
            return change, account, effects  # the login is the one the last decisions were made on
        if change.stored and not logout:
            # E-05 (ADR-079): tasks that failed for want of model access continue by themselves; a repeat of the stored
            # bytes is no new login (each login seals a version of its own), so it starts no further attempt
            model_retry.after_credential(connection, user, found_kind, now, effects)
        # ADR-818 section 6: the hub decides the access of the owner's live sessions again, right after the answer,
        # in transactions that lock the task rows before any audit row (`agent_hub.models.pending`); the open row
        # belongs to this attempt, so an attempt aborted as a deadlock victim leaves none
        # (a logout ends no block, as a removal does not)
        pending.credential(connection, effects, user, found_kind, now, removed=logout)
        return change, account, effects

    change, account, effects = await _in_transaction(context, work, once_more=True)
    notices.hint_devices(change.devices, user)
    await publish_rows_async(context, account)
    effects.flush()
    return {"version": change.version}


@router.delete("/v1/me/credentials/{kind}", auth="browser", right="user")
async def delete_credential(context: Context, principal: CurrentPrincipal, kind: str) -> dict[str, Any]:
    user, found_kind, now = user_id(principal), _kind(context, kind), context.clock()
    owner = records.Author(id=user, kind="user", sig_public=b"")

    def work(connection: Any) -> tuple[records.Change, list[Notification], Effects]:
        effects = Effects()  # of this attempt only, as in `put_credential`
        _require_orchestrator(connection, principal, found_kind)
        change = records.delete_record(
            connection, owner=owner, kind=found_kind, now=now, root_key=context.config.platform_root_key
        )
        if found_kind in ADDRESSED and change.record is not None:
            # ADR-1892 section 6c: the addresses of the record the deletion removed end with it, after the deletion
            # holds its row, so a publication that held the record first is seen and ended
            addresses.clear(connection, change.record, now)
        account = _account_change(connection, user, found_kind, now)
        # ADR-818 section 6: sessions on the removed access get the hub's next order (ADR-081 section 4 point 9),
        # right after the answer (`agent_hub.models.pending`)
        pending.credential(connection, effects, user, found_kind, now, removed=True)
        return change, account, effects

    # a push may hold the audit lock and wait for the record this deletion holds (`accounts.NAME`)
    change, account, effects = await _in_transaction(context, work, once_more=True)
    notices.hint_devices(change.devices, user)
    await publish_rows_async(context, account)
    effects.flush()
    return {}


@router.post("/v1/me/credentials/rotate", auth="browser", right="user", max_body=EVENT_BATCH_BYTES)
async def rotate_credentials(context: Context, principal: CurrentPrincipal, body: RotateBody) -> dict[str, Any]:
    user, now = user_id(principal), context.clock()

    def work(connection: Any) -> tuple[records.Rotation, list[Audience]]:
        author = user_author(connection, principal)
        rotation = records.rotate(
            connection,
            owner=records.Author(id=user, kind="user", sig_public=author.sig_public),
            author=author,
            epoch=body.epoch,
            wraps=body.wraps,
            records=body.records,
            now=now,
            root_key=context.config.platform_root_key,
            replaced={item.id: b64u_decode(item.sig) for item in body.replaced or ()},
        )
        kinds = dict(
            connection.execute(
                "SELECT id::text, kind FROM hub.principal WHERE id = ANY(%s::uuid[])", (sorted(rotation.recipients),)
            ).fetchall()
        )
        return rotation, [audience_of(connection, item, kinds.get(item)) for item in sorted(rotation.recipients)]

    # the rotation keeps the upload naming current (`records._NAMED_SINCE`) before its audit row, the reverse of an
    # outbox push that names the account under the audit lock: a deadlock victim runs once more
    rotation, audiences = await _in_transaction(context, work, once_more=True)
    # committed: the prepared candidate lists with a record of the owner are built right after the answer (ADR-1963)
    candidate_rows.moved(owner=user)
    notices.hint_devices(rotation.devices, user)
    for audience in audiences:
        publish(audience, "wraps", {})
    return {}


def _owner(text: str, *, write: bool) -> UUID:
    found = parse_id(text)
    if found is None:
        raise HubError("forbidden" if write else "not_found")
    return found


@router.get(
    "/v1/device/credentials/{owner}/{kind}", auth="device", right="device_eligible", read_resource="device.credential"
)
async def get_device_credential(context: Context, principal: ActiveDevice, owner: str, kind: str) -> dict[str, Any]:
    device, owner_id, now = device_id(principal), _owner(owner, write=False), context.clock()
    if kind not in records.KINDS - records.ORCHESTRATOR_KINDS:
        raise HubError("not_found")
    # a kind of the second program while `multi_agent` is off is answered like an unknown kind, but its notice is
    # cleared: a rotation notes every rotated kind (`records.rotate`), and the owner would stay listed otherwise
    served = kind in records.kinds_on(context.config.features)

    def work(connection: Any) -> dict[str, Any] | None:
        if not holds(connection, device, owner_id, context.config.platform_root_key):
            raise HubError("not_found")
        notices.clear(connection, device, owner_id, kind, now)
        # an organization's primary record of `records.ORG_PRIMARY_KINDS` (ADR-1882 as amended on 2026-12-23), read by
        # every device that holds the organization's credential key (`holds`), as its first-program subscriptions; a
        # company record of an organization is no primary record, so it stays `404` here as before
        owner_kind = records.ORG if is_org(connection, owner_id) else records.USER
        if owner_kind == records.ORG and not records.primary_kind(owner_kind, kind):
            # the organization's KAS login is no record of a device (`orgkas`)
            return None
        return records.get_record(connection, owner_id, kind, owner_kind) if served else None

    record = await _in_transaction(context, work)
    if record is None:
        raise HubError("not_found")
    return {"record": record}


def _org_login(connection: Any, owner: UUID, kind: str, owner_kind: str) -> records.Identity | None:
    """The stored primary login of the kind of an organization, None without one and for a person."""
    held = records.primary_id(connection, owner, kind, owner_kind) if owner_kind == records.ORG else None
    return None if held is None else records.load_subscription(connection, held)


def _continued(
    connection: Any,
    effects: Effects,
    owner: tuple[UUID, str],
    *,
    record: UUID,
    kind: str,
    written: datetime,
    login: bool,
) -> None:
    """What a device's write of the owner's primary record `record` (the owner with its kind) continues; `login`: a
    subscription login on a device (ADR-011), or one the platform made itself, stored it. It is also the occasion to
    decide the access of live sessions again (ADR-818 section 6), right after the answer (`agent_hub.models.pending`),
    at the time of the write: a person's for the owner's sessions, an organization's for the sessions on it and those
    that wait where it is released, as every other way to store one
    (`agent_hub.subscriptions.routes._decide_again`)."""
    owner_id, owner_kind = owner
    if owner_kind == records.USER:
        # the same continuation as after the owner's own write (ADR-079); the renewal of a stored login is no login and
        # starts nothing, as a rotation, nor does a repeat of the stored bytes
        if login:
            model_retry.after_credential(connection, owner_id, kind, written, effects)
        pending.credential(connection, effects, owner_id, kind, written)
        return
    pending.credential(connection, effects, owner_id, kind, written, record=record)
    if login:
        # the hosted orchestrators of its members run on the organization's subscriptions: the same continuation
        model_retry.after_org_credential(connection, owner_id, kind, written, effects)


@router.put("/v1/device/credentials/{owner}/{kind}", auth="device", right="device_eligible")
async def put_device_credential(
    context: Context, principal: ActiveDevice, owner: str, kind: str, body: DevicePutBody
) -> dict[str, Any]:
    device, owner_id, now = device_id(principal), _owner(owner, write=True), context.clock()
    # an unknown kind - the mission of a user's orchestrators, and the second program's kinds, with their renewal,
    # while `multi_agent` is off - is no write
    if kind not in records.device_kinds_on(context.config.features):
        raise HubError("forbidden")
    if (body.request_id is None) == (body.renewal is None):
        raise HubError("request_invalid", detail={"pointers": ["/renewal"]})
    if body.renewed is not None and (body.renewal is None or body.address is not None):
        raise HubError("request_invalid", detail={"pointers": ["/renewed"]})
    bind_scheduler(context)

    def allowed(connection: Any, owner_kind: str) -> bool:
        if body.request_id is not None:
            return authorizes_write(connection, device, owner_id, request_id=UUID(body.request_id), kind=kind, now=now)
        if kind not in RENEWABLE:
            return False
        stored = records.stored_epoch(connection, owner_id, kind, owner_kind)
        if stored is None:
            raise HubError("not_found")  # nothing to renew: a new login comes with its request
        return renewal.may_renew(
            connection,
            owner=owner_id,
            device=device,
            epoch=stored[0],
            header_text=stored[1],
            now=now,
            root_key=context.config.platform_root_key,
        )

    def writer(connection: Any, owner_kind: str, *, share: bool) -> bool:
        """The device writes the owner's record: eligible for a user's `CK`, or - for an organization's primary record
        of `records.ORG_PRIMARY_KINDS` (ADR-1882 as amended on 2026-12-23) - a device that holds the organization's
        credential key (`writes_for`, ADR-1892), the rule of its first-program subscriptions; with `share` off the
        organization's row is read without a lock."""
        if owner_kind == records.USER:
            return is_eligible(connection, device, owner_id)
        root = context.config.platform_root_key
        return records.primary_kind(owner_kind, kind) and writes_for(connection, device, owner_id, root, share=share)

    def work(connection: Any) -> tuple[records.Change, Effects]:
        # the effects of this attempt only: an attempt aborted as a deadlock victim sends none (`_in_transaction`)
        effects = Effects()
        owner_kind = records.ORG if is_org(connection, owner_id) else records.USER
        # a device that may not write for the owner takes no lock of it: the writer is checked first without any lock
        # (two writers of one organization never both hold its row shared and then both ask for it exclusively), then
        # the owner's lock is taken (the write takes it next as well, `records.put_record`) and the same writer check
        # and the request with its admin right checked under it - a change of the owner's key holders, of a requesting
        # admin's right (the organization's log holds the same row) or of the renewal's election that committed while
        # this write waited is seen by them
        if not writer(connection, owner_kind, share=False):
            raise HubError("forbidden")
        records.lock_owner(connection, owner_id, owner_kind)
        if not writer(connection, owner_kind, share=True) or not allowed(connection, owner_kind):
            raise HubError("forbidden")
        slot = None if body.request_id is None else login_record(connection, UUID(body.request_id))
        if slot is not None and slot != records.primary_id(connection, owner_id, kind, owner_kind):
            # a login that names a subscription (ADR-1882 amendments of 2026-12-24 and 2026-12-27) never writes another:
            # a further one is written by its ID (`PUT /v1/device/subscriptions/{id}`)
            raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
        if kind == records.TELEGRAM_BOT:
            # answering `telegram.link`: the device adds an account, never another bot
            telegram.require_stored(connection, owner_id, body.bot_id)
        # the time of the write is read once the owner's principal is held, as in `put_credential`
        written = context.clock()
        # a renewal of the stored login is the same account and keeps the used-up marks of the own subscription; a
        # login on the device may be another one and ends them with the write (`occasions.new_version`); a deadlock
        # with an outbox push runs the write once more (`_in_transaction`)
        occasions.new_version(
            connection,
            owner_id,
            kind,
            written,
            expected_version=body.expected_version,
            same_account=body.renewal is not None,
        )
        author = records.Author(id=device, kind="device", sig_public=records.device_key(connection, device))
        renewed = None if body.renewal is None else _org_login(connection, owner_id, kind, owner_kind)
        # a write without a request that names an address is a login the platform made itself, as at a further record
        # (`PUT /v1/device/subscriptions/{id}`): the claims on the login before end with it
        login = body.request_id is not None or body.address is not None
        change = records.put_record(
            connection,
            owner=owner_id,
            kind=kind,
            record=body.record,
            expected_version=body.expected_version,
            author=author,
            now=written,
            root_key=context.config.platform_root_key,
            bot_id=body.bot_id,
            owner_kind=owner_kind,
            given=given(body.address, body.addresses, needed=body.request_id is not None),
            expected_sig=sig_bytes(body.expected_sig),
            said="login" if login or body.renewed is True else "kept",
        )
        # a login's request writes one record, the one its first stored write named (`bind_record`): a repeat that
        # names another one - the former owner's slot read empty after the record moved - is refused, and the
        # transaction with its write rolls back; the binding takes no lock of the request's row, so this write waits
        # for nothing a request's transition holds (`hub.request_binding`)
        if body.request_id is not None and not bind_record(
            connection, UUID(body.request_id), str(body.record["header"]["id"]), SUBSCRIPTION_LOGINS
        ):
            raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
        if kind in ADDRESSED and change.stored:
            # ADR-1892 section 6e: a login may name another account, so it ends the stored addresses and brings its
            # own; a renewal is the same account and keeps them, and an idempotent repeat stores no version
            org, item = owner_kind == records.ORG, UUID(body.record["header"]["id"])
            claims.carry(connection, [] if login else [item], writer=device, renewed=body.renewed is True)
            addresses.with_record(
                connection,
                addresses.Record(item, change.version, device, written),
                given(None, body.addresses).addresses,
                allowed=lambda: addresses.reached(
                    connection,
                    owner_id,
                    device,
                    org=org,
                    platform=platform_state(connection, context.config.platform_root_key),
                ),
                replace=login,
                required=(owner_id,) if login and org else (),
            )
        if renewed is not None and change.stored:
            # the same login of the organization: the account named for it stays the one of the new version
            accounts.login_renewed(
                connection, renewed.id, version=renewed.version, stored_at=renewed.updated_at, now=written
            )
        stored, owner_of, new = UUID(str(body.record["header"]["id"])), (owner_id, owner_kind), login and change.stored
        _continued(connection, effects, owner_of, record=stored, kind=kind, written=written, login=new)
        return change, effects

    change, effects = await _in_transaction(context, work, once_more=True)
    notices.hint_devices(change.devices, owner_id)
    effects.flush()
    return {"version": change.version}


# --- the organization's KAS login (module docstring), behind the switch `org_kas` ----------------------------------


class OwnProofBody(BaseModel):
    """The proof of an agent with full access in the place of a step only the person took before (ADR-4880): the ID of
    the statement the hub answered and the agent's signature over it, made with its own key."""

    model_config = ConfigDict(extra="forbid")
    proof_id: Annotated[str, Field(pattern=UUID7)]
    signature: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{86}$")]


class RevealBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/kas/reveal`: the ID and version of the record the client opened to show its
    password (both are checked against the stored record, so the audit row names the record that was shown), and for
    an agent with full access the proof of its own key for exactly them (`proof`; without it the answer is the
    statement to sign)."""

    model_config = ConfigDict(extra="forbid")
    record_id: Annotated[str, Field(pattern=UUID7)]
    version: Annotated[int, Field(strict=True, ge=1, le=MAX_SAFE_INTEGER)]
    proof: OwnProofBody | None = None


def org_kas_on(context: HubContext) -> bool:
    """Whether the organization's KAS login is on: exactly while both switches `org_kas` and `org_subscriptions` are
    on (module docstring; `org_subscriptions` gives the admins the organization's key). With either off the user's own
    `kas` record is stored as before and the routes of the organization's login answer `404`."""
    features = context.config.features
    return features.enabled(ORG_KAS) and features.enabled(ORG_SUBSCRIPTIONS)


def _org_kas(context: HubContext, org: str) -> UUID:
    """The organization of a route of its KAS login: `404 not_found` for a malformed one and while the switch
    `org_subscriptions` is off (no admin holds the organization's key then; the route's `feature` covers `org_kas`)."""
    found = path_id(org)
    if not org_kas_on(context):
        raise HubError("not_found")
    return found


@router.get("/v1/orgs/{org}/kas", auth="browser", right="org:admin", read_resource="org.kas", feature=ORG_KAS)
async def get_org_kas(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    """The organization's sealed KAS login for every active admin; its client opens it with the organization's key."""
    user, found = user_id(principal), _org_kas(context, org)
    return await _in_transaction(
        context, lambda c: orgkas.answer(orgkas.read(c, org=found, user=user, caller=principal))
    )


@router.put("/v1/orgs/{org}/kas", auth="browser", right="org:admin", feature=ORG_KAS)
async def put_org_kas(context: Context, principal: CurrentPrincipal, org: str, body: RecordBody) -> dict[str, Any]:
    """Store or replace the organization's KAS login (`orgkas.put`)."""
    user, found, now = user_id(principal), _org_kas(context, org), context.clock()

    def work(connection: Any) -> tuple[records.Change, list[Notification]]:
        change = orgkas.put(
            connection,
            org=found,
            user=user,
            author=user_author(connection, principal),
            record=body.record,
            expected_version=body.expected_version,
            now=now,
            caller=principal,
        )
        return change, account_change(connection, user, "credential_changed", now, target=orgkas.KIND)

    change, account = await _in_transaction(context, work)
    await publish_rows_async(context, account)
    return {"version": change.version}


_VERSION = re.compile(r"[1-9][0-9]{0,15}")


def _named_record(record_id: str | None, version: str | None) -> tuple[UUID, int]:
    """The query of `DELETE /v1/orgs/{org}/kas`: the ID and version of the record the client showed, both required
    (`400 request_invalid` otherwise, also for a client from before that names none)."""
    if record_id is None or version is None or re.fullmatch(UUID7, record_id) is None:
        raise HubError("request_invalid")
    if _VERSION.fullmatch(version) is None or int(version) > MAX_SAFE_INTEGER:
        raise HubError("request_invalid")
    return UUID(record_id), int(version)


@router.delete("/v1/orgs/{org}/kas", auth="browser", right="org:admin", feature=ORG_KAS)
async def delete_org_kas(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    record_id: str | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Remove the organization's KAS login the client showed, named by its ID and version (`orgkas.delete`)."""
    user, found, now = user_id(principal), _org_kas(context, org), context.clock()
    named, shown = _named_record(record_id, version)
    removed_by = records.Author(id=user, kind="user", sig_public=b"")

    def work(connection: Any) -> list[Notification]:
        orgkas.delete(
            connection,
            org=found,
            user=user,
            actor=removed_by,
            record_id=named,
            version=shown,
            now=now,
            caller=principal,
        )
        return account_change(connection, user, "credential_changed", now, target=orgkas.KIND)

    await publish_rows_async(context, await _in_transaction(context, work))
    return {}


@router.post("/v1/orgs/{org}/kas/reveal", auth="browser", right="org:admin", feature=ORG_KAS)
async def reveal_org_kas(context: Context, principal: CurrentPrincipal, org: str, body: RevealBody) -> dict[str, Any]:
    """The audit row of a password an admin's client shows (`orgkas.reveal`, module docstring): the person's own
    identity with its request alone, the person's agent with full access with the proof of its own key - its first
    request answers the statement to sign (`proof`), its second carries the signature. The agent of an ordinary
    session, and every agent without full access, is `403 forbidden` `human_only`."""
    user, found, now = user_id(principal), _org_kas(context, org), context.clock()
    shown_to = records.Author(id=user, kind="user", sig_public=b"")
    person = actor(principal).kind == "user" and not session_paired(principal)
    signed = None if body.proof is None else (UUID(body.proof.proof_id), body.proof.signature)

    def work(connection: Any) -> tuple[dict[str, Any], list[Notification]]:
        # the 404 rule first (ADR-1892): only an active admin learns that an agent is refused
        rights.require(connection, user, rights.ORG_ADMIN, org_id=found)
        if orgkas.limited(principal):
            raise HubError("forbidden", detail={"reason": "human_only"})
        if person and signed is not None:  # a person proves nothing with a key of an agent
            raise HubError("request_invalid", detail={"pointers": ["/proof"]})
        return orgkas.reveal(
            connection,
            org=found,
            user=user,
            actor=shown_to,
            record_id=UUID(body.record_id),
            version=body.version,
            now=now,
            own=None if person else orgkas.OwnProof(principal, signed),
        )

    answer, told = await _in_transaction(context, work)
    await publish_rows_async(context, told)  # after the commit: telling the person never holds the act
    return answer


@router.post("/v1/orgs/{org}/kas/move", auth="browser", right="org:admin", feature=ORG_KAS)
async def move_org_kas(context: Context, principal: CurrentPrincipal, org: str, body: RecordBody) -> dict[str, Any]:
    """Move the caller's own `kas` record to the organization (`orgkas.move`)."""
    user, found, now = user_id(principal), _org_kas(context, org), context.clock()

    def work(connection: Any) -> tuple[records.Change, list[Notification]]:
        change = orgkas.move(
            connection,
            org=found,
            user=user,
            author=user_author(connection, principal),
            record=body.record,
            expected_version=body.expected_version,
            now=now,
            root_key=context.config.platform_root_key,
            caller=principal,
        )
        return change, account_change(connection, user, "credential_changed", now, target=orgkas.KIND)

    change, account = await _in_transaction(context, work)
    notices.hint_devices(change.devices, user)
    await publish_rows_async(context, account)
    return {"version": change.version}


RULES = records.PERSONAL_RULES


async def _after_rules(context: HubContext, change: records.Change, user: UUID, account: list[Notification]) -> None:
    notices.hint_devices(change.devices, user)
    await publish_rows_async(context, account)


@router.get("/v1/me/personal-rules", auth="browser", right="user", read_resource="me.personal_rules")
async def get_personal_rules_list(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user = user_id(principal)
    return {"personal_rules": await _in_transaction(context, lambda c: personal_rules.rows_for(c, user))}


@router.get("/v1/personal-rules/{id}", auth="browser", right="user", read_resource="personal_rules")
async def get_personal_rules(context: Context, principal: CurrentPrincipal, id: str) -> dict[str, Any]:
    user, record_id = user_id(principal), _owner(id, write=False)
    return await _in_transaction(context, lambda c: personal_rules.answer(*personal_rules.own(c, record_id, user)))


@router.put("/v1/personal-rules/{id}", auth="browser", right="user", max_body=EVENT_BATCH_BYTES)
async def put_personal_rules(
    context: Context, principal: CurrentPrincipal, id: str, body: RulesPutBody
) -> dict[str, Any]:
    user, record_id, now = user_id(principal), _owner(id, write=True), context.clock()

    def work(connection: Any) -> tuple[records.Change, list[Notification]]:
        change = personal_rules.put(
            connection,
            user=user,
            record_id=record_id,
            record=body.record,
            expected_version=body.expected_version,
            wg=UUID(body.wg),
            author=user_author(connection, principal),
            now=now,
            root_key=context.config.platform_root_key,
        )
        return change, account_change(connection, user, "credential_changed", now, target=RULES)

    change, account = await _in_transaction(context, work)
    await _after_rules(context, change, user, account)
    return {"version": change.version}


@router.delete("/v1/personal-rules/{id}", auth="browser", right="user")
async def delete_personal_rules(context: Context, principal: CurrentPrincipal, id: str) -> dict[str, Any]:
    user, record_id, now = user_id(principal), _owner(id, write=False), context.clock()

    def work(connection: Any) -> tuple[records.Change, list[Notification]]:
        root_key = context.config.platform_root_key
        change = personal_rules.delete(connection, record_id, user, now=now, root_key=root_key)
        return change, account_change(connection, user, "credential_changed", now, target=RULES)

    change, account = await _in_transaction(context, work)
    await _after_rules(context, change, user, account)
    return {}


@router.get(
    "/v1/device/personal-rules/{owner}",
    auth="device",
    right="device_eligible",
    read_resource="device.personal_rules",
)
async def get_device_personal_rules(
    context: Context, principal: ActiveDevice, owner: str, *, wg_id: str | None = None
) -> dict[str, Any]:
    device, owner_id, wg = device_id(principal), _owner(owner, write=False), _owner(wg_id or "", write=False)

    def work(connection: Any) -> dict[str, Any] | None:
        if not holds(connection, device, owner_id, context.config.platform_root_key):
            return None
        return personal_rules.for_device(connection, owner_id, wg)

    found = await _in_transaction(context, work)
    if found is None:
        raise HubError("not_found")
    return found
