"""Routes of the Telegram status (03-api.md sections 4.8 and 6.1; metadata only, never a token or a text).

| Route | Right |
|---|---|
| `PUT /v1/device/telegram/{owner}` | `device:session`: newest main session with a device of the hosted orchestrator |
| `GET /v1/me/telegram` | `user`: the status of the caller's bot |
| `POST /v1/me/telegram/test` | `user`: one test message to the caller's own chats (ADR-1495 section 4, `post_test`) |
| `POST /v1/device/telegram/{owner}/inbox` | `device:session`: the serving device hands over sealed messages |
| `GET /v1/me/telegram/inbox` | `user`: the calling agent with full access reads its sealed messages |

The two inbox routes carry the incoming messages of the linked account to the owner's local agents with full access
(ADR-5556, `agent_hub.telegram.inbox`): the hub stores and answers envelopes it cannot open. A status the hub takes
also names those agents (`inbox_agents`).

The bridge of the runner that runs the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`,
also when closed) talks to Telegram and reports here what the page "Telegram" shows: the state of the bot (`unchecked`,
`ok`, `token_revoked`, `conflict`, `unreachable`, `mismatch`) and the counters of refused and blocked updates
(`agent_hub.telegram.store.report`). Only the newest main session of that orchestrator that has a device
(`agent_hub.agents.hosted.channel`), named as `session_id`, on that device reports; any other device or session, and
every device for a user without such a session on a device (also an unknown or malformed ID), is `403
device_not_assigned` alike (the code of the device request `telegram.link` for a device that does not serve the
channel), so the route tells no device whether a user has a hosted orchestrator. The serving device of an owner without
a `telegram_bot` record gets `404 not_found`. Every report names the record (`record_id`, `record_version`) whose token
the device checked (missing: `400 request_invalid` with its pointer); a report of another record or of another
version than the stored one - of any state - is `409 version_conflict` with reason `record_outdated` (the stored
version as `expected`; nothing written: the device checks the newer version first, so a stale `token_revoked` never
overwrites the `unchecked` of a new token; a device learns a version only from the hub, so a higher one is a former
record under an ID written again). With `ok` the device also names the `bot_id` its `getMe` confirmed (`400
request_invalid` `/bot_id` when it is missing, and when it is sent with any other state). A `bot_id` that is not the
row's is stored as the state `mismatch` (the record's claim on its bot released, `state_at` moved, the counters and
the device that counted them kept) and answered `400 request_invalid` `/bot_id` (the owner's write named another bot
than its sealed token's). The report
also decides the claim (`store.report`: `409 id_conflict` with reason `bot_in_use` when another user's claim holds the
bot); a new claim is taken only while that newest main session has not ended (`stopped`, `failed`): the device of an
ended one still reports, and answers the chat "not running", but takes no new claim (a held one stays). Every change
of the state, the claim, the reporting device or the counters is audited as `telegram.status`
(state, counters and the claim afterwards; a stored mismatch with result `rejected` and the counters it reported,
`reported_*`, which the row does not take); one that replaces counters or the device carries the former device and the
counters the row held (`previous_*`), so every value the counters had at the hub stays in the audit (E-66). The device
sends higher counters alone at most once per `agent_runner.telegram.forms.COUNTER_WINDOW_S` (300 s), so a stranger who
writes to the bot adds at most one row per window; an unchanged report - also a repeated mismatch - writes nothing and
declares itself (`recorder.unchanged`: the route is no generic write of `agent_hub.audit.generic_routes`, the
pipeline's windowed `request.write` or `request.refused` is its audit, ADR-063).
A status the hub takes is answered `{"forwarded_group": {"gap_s", "wait_s"}}` (`FORWARDED_GROUP`, ADR-911): how the
device groups the user's text with the messages forwarded with it.
`GET /v1/me/telegram` answers `{"telegram": null}` without a record, else `{"telegram": {bot_id, state, state_at,
refused, blocked}}` (read audit `read.me.telegram`). The hosted orchestrator's agent reads it as every agent of its
user does (ADR-1528); the device's route stays the device's.

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt. These routes take the status that device reports.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.agents import hosted
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Empty, Uuid7
from agent_hub.credentials.routes import MAX_SAFE_INTEGER, BotId
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.monitorops import messages, notices, orchestrator
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.notifications.rules import publish_rows_async
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.platform.routes import in_transaction
from agent_hub.sessions.derive import FINAL
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import lock_tasks
from agent_hub.telegram import inbox, store

router = HubRouter()
SEQ_MAX = 2**53 - 1
"""The largest `seq` a client names (`contracts/api/me-telegram-inbox-get.response.json`)."""
SEQ_DIGITS = 18
"""The most digits of a number of the query (`contracts/api/me-telegram-inbox-get.request.json`)."""
Counter = Annotated[int, Field(strict=True, ge=0, le=store.COUNTER_MAX)]
NOT_SERVING = "device_not_assigned"
"""The refusal of a device or session that does not serve the owner's Telegram channel (also of `telegram.link`)."""
BOT_POINTER = {"pointers": ["/bot_id"]}
"""The refusal's pointer of a report whose `bot_id` is missing with `ok`, sent with another state, or not the row's."""
RecordVersion = Annotated[int, Field(strict=True, ge=1, le=MAX_SAFE_INTEGER)]
"""The version of the `telegram_bot` record whose token the device checked (a record header's `version`)."""
FORWARDED_GROUP = {"gap_s": 2, "wait_s": 3}
"""How the serving device groups the user's own text with the messages forwarded with it (ADR-911 §2), sent with every
status the hub takes (E-76: the hub decides, the device carries it out): two messages of one chat whose Telegram
`date`s are at most `gap_s` apart belong to one group - a Telegram app sends the user's comment and the messages
forwarded with it within a second -, and the device hands a group over once `wait_s` passed after the `date` of its
newest message. `wait_s` lies above `gap_s`, so a message that comes after the wait cannot join a group handed over
already."""


class StatusBody(BaseModel):
    """Body of `PUT /v1/device/telegram/{owner}`."""

    model_config = ConfigDict(extra="forbid")
    session_id: Uuid7
    state: store.Reported
    refused: Counter
    blocked: Counter
    record_id: Uuid7
    record_version: RecordVersion
    bot_id: BotId | None = None


@router.put("/v1/device/telegram/{owner}", auth="device", right="device:session")
async def put_status(context: Context, principal: ActiveDevice, owner: str, body: StatusBody) -> dict[str, Any]:
    device, owner_id, now = device_id(principal), parse_id(owner), context.clock()
    if (body.state == "ok") != (body.bot_id is not None):  # `bot_id` with `ok` and only there
        raise HubError("request_invalid", detail=BOT_POINTER)
    session, record = UUID(body.session_id), (UUID(body.record_id), body.record_version)
    found = store.Report(body.state, body.refused, body.blocked, record, body.bot_id)

    def work(connection: Any) -> tuple[bool, list[str]]:
        serving = None if owner_id is None else hosted.channel(connection, owner_id)
        if owner_id is None or serving != (session, device):
            raise HubError(NOT_SERVING)
        taken = report(connection, owner_id)
        # the owner's local agents with full access: the device hands each incoming message to them as well (ADR-5556)
        return taken, [str(agent) for agent in inbox.local_agents(connection, owner_id)] if taken else []

    def report(connection: Any, owner_id: UUID) -> bool:
        # an ended newest main session still serves the chat ("not running"), but its device takes no claim
        ended = connection.execute("SELECT state FROM hub.session WHERE id = %s", (session,)).fetchone()
        may_claim = ended is None or ended[0] not in FINAL
        outcome = store.report(connection, owner_id, device, found, now, may_claim=may_claim)
        if outcome is None:
            raise HubError("not_found")
        if not outcome.changed:  # also a repeated mismatch: nothing written, only the pipeline's `request.write`
            unchanged()
            return not outcome.mismatch
        # every change is audited, with what it replaced (E-66);
        # a mismatch is stored (state `mismatch`, the claim released) and audited; the report is refused afterwards
        detail = store.audit_detail(connection, owner_id, outcome)
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="device",
                actor_id=device,
                action="telegram.status",
                result="rejected" if outcome.mismatch else "ok",
                device_id=device,
                target_kind="user",
                target_id=str(owner_id),
                detail=detail,
            ),
        )
        return not outcome.mismatch

    taken, agents = await in_transaction(context, work)
    if not taken:
        raise HubError("request_invalid", detail=BOT_POINTER)
    return {"forwarded_group": dict(FORWARDED_GROUP), "inbox_agents": agents}


class InboxMessage(BaseModel):
    """One message of `POST /v1/device/telegram/{owner}/inbox` (the envelope's form is checked by `inbox.store`)."""

    model_config = ConfigDict(extra="forbid")
    agent_id: Uuid7
    envelope: dict[str, Any]


class InboxBody(BaseModel):
    """Body of `POST /v1/device/telegram/{owner}/inbox`."""

    model_config = ConfigDict(extra="forbid")
    session_id: Uuid7
    messages: Annotated[list[InboxMessage], Field(min_length=1, max_length=inbox.MAX_MESSAGES)]


@router.post("/v1/device/telegram/{owner}/inbox", auth="device", right="device:session")
async def post_inbox(context: Context, principal: ActiveDevice, owner: str, body: InboxBody) -> dict[str, Any]:
    """`{stored, known, dropped}`: the serving device hands over incoming messages of the owner's linked Telegram
    account, each sealed to one of the owner's local agents with full access (ADR-5556, `agent_hub.telegram.inbox`).
    Only the device and session that serve the owner's channel (`403 device_not_assigned`, as the status). The hub
    stores what it cannot open; a hand-over that stores nothing declares itself unchanged."""
    device, owner_id, now = device_id(principal), parse_id(owner), context.clock()
    session = UUID(body.session_id)
    messages = [inbox.Message(UUID(item.agent_id), item.envelope) for item in body.messages]

    def work(connection: Any) -> inbox.Stored:
        if owner_id is None or hosted.channel(connection, owner_id) != (session, device):
            raise HubError(NOT_SERVING)
        outcome = inbox.store(connection, owner_id, device, messages, now)
        if not outcome.stored:
            unchanged()
        return outcome

    outcome = await in_transaction(context, work)
    await publish_rows_async(context, outcome.notices)
    return outcome.answer()


def _number(value: str | None, name: str, least: int, most: int, default: int) -> int:
    """A whole number of the query within its bounds (`400 request_invalid` with its pointer otherwise)."""
    if value is None:
        return default
    if not value.isascii() or not value.isdigit() or (len(value) > 1 and value[0] == "0"):
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    found = int(value) if len(value) <= SEQ_DIGITS else most + 1
    if not least <= found <= most:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return found


@router.get("/v1/me/telegram/inbox", auth="browser", right="user", read_resource="me.telegram_inbox")
async def get_inbox(
    context: Context, principal: CurrentPrincipal, *, after: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    """`{messages, next, channel}`: the sealed messages the hub holds for the calling agent, oldest first (ADR-5556,
    `inbox.page`). Only the person's active agent with full access, decided in the read's transaction: `401
    key_revoked` for a revoked agent, `403 forbidden` for every other caller. `channel` says whether a device takes
    the person's messages at all."""
    start = _number(after, "after", 0, SEQ_MAX, 0)
    size = _number(limit, "limit", 1, inbox.PAGE_MAX, inbox.PAGE)
    return await in_transaction(context, lambda connection: inbox.page(connection, principal, start, size))


@router.get("/v1/me/telegram", auth="browser", right="user", read_resource="me.telegram")
async def get_status(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user: UUID = user_id(principal)
    return {"telegram": await in_transaction(context, lambda connection: store.status(connection, user))}


@router.post("/v1/me/telegram/test", auth="browser", right="user")
async def post_test(context: Context, principal: CurrentPrincipal, _body: Empty) -> dict[str, Any]:
    """`{message_id, ordered}`: one test message `Testnachricht: Monitor-Meldungen kommen an.` for the caller's own
    hosted orchestrator to pass on to the caller's Telegram chats, through the path of the monitors' dead-man alert
    (ADR-1495 section 4, `agent_hub.monitorops.messages.order_test`): at most one open per owner (a repeat answers the
    open one with `ordered` false and writes nothing), `409 conflict` (reason `no_orchestrator`) without a hosted
    orchestrator; audited `monitor.message`. The device of the caller's live orchestrator session is told at once
    (`notice_now`); while that session has ended, it is placed again as the monitor sweep does
    (`agent_hub.monitorops.orchestrator.place`).

    Lock order: the global audit lock and the orchestrator's task row (`lock_tasks` of the candidates takes the audit
    lock right before the rows), then the audit row of the test message, then `place` under the locks it already holds -
    the one order of `agent_hub.sessions.taskstate` that every other writer of that task keeps (the monitor sweep's
    `place`, prompts, session changes). An orchestrator whose session ends only after the candidates were read is placed
    by the next sweep."""
    user: UUID = user_id(principal)
    now = context.clock()
    online = context.config.device_online_seconds

    def work(connection: Any) -> tuple[UUID, bool, Effects]:
        ended = orchestrator.candidates_of(connection, user)
        lock_tasks(connection, [task_id for _owner, task_id in ended])  # audit lock -> task rows, as every writer
        message, ordered = messages.order_test(connection, user, now)
        effects = Effects()
        if not ordered:
            unchanged()
            return message, ordered, effects
        for device in notices.owner_devices(connection, user):
            effects.hint(device, NOTICE_HINT, {})
        for owner, task_id in ended:
            orchestrator.place(connection, owner, task_id, now, online_seconds=online, effects=effects)
        return message, ordered, effects

    message, ordered, effects = await in_transaction(context, work)
    effects.flush()
    return {"message_id": str(message), "ordered": ordered}
