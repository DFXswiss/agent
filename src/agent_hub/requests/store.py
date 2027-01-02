"""Device requests and their responses at the hub (03-api.md sections 4.10 and 6.1, 02-data-model.md section 2.7,
04-crypto.md section 4.5, ADR-035).

The hub routes end-to-end encrypted envelopes between a user and one device and never sees their content: it checks
the envelope form and the sender's signature (`agent_hub.crypto.request`), the addressing and the state machine.

States (`device_request.state`): `pending` (stored) → `delivered` (the device fetched it) → `answered` (a response
with `final:true` arrived; success or error is inside the ciphertext); `expired` 15 min after creation without a final
response (12 hours for `terminal.attach`, 10 minutes for `telegram.link`, `TTL_BY_KIND`; for a subscription's login that
waits for its place the 15 min begin with the place, `agent_hub.requests.places`); `failed` when a newer request of the
same kind replaced it or the device is no longer eligible. Every transition is audited as `device_request.<state>`.

A **chain** is a request with `follows = ""` (its root) and the follow-up requests that name it in `follows` (e.g. the
authorization code typed during `claude.login`). Rules:

- the envelope is signed by its sender `header.user`: the user (registered identity) or the user's own-identity agent
  (its key, certificate checked; ADR-082 section 1) - the request belongs to the user either way;
- the device must be eligible for the user (`agent_hub.credentials.eligibility`, the set of `GET /v1/me/devices`),
  else `403 device_not_assigned`;
- at most one active root per user, device, kind and `slot` (the plaintext subject of the root, e.g. the subscription a
  `claude.login` fills; KOR-73, ADR-100 section 2 - NULL is a slot of its own): a new root replaces an active one of
  the same slot, whose chain becomes `failed`; roots of different slots run side by side; the one exception is
  `telegram.link`: one open request per user on any device (its slot is the user, below), so a new link also ends an
  open one on another device;
- a `github.connect` for a company identity names the organization (`org_id`, ADR-078 section 1): only an active
  admin of it may send one, and only of kind `github.connect` (`ORG_REQUEST_KINDS`) or, while the switch
  `org_subscriptions` is on, of a kind of `ORG_SUBSCRIPTION_KINDS` (the organization's subscriptions: `claude.login`
  and `mailbox.check`, ADR-1892, and `program.login`, ADR-1882 as amended on 2026-12-21; `403 forbidden` otherwise);
  it is stored as `device_request.org_id`; for `github.connect` the device stores no record while answering it
  (`agent_hub.github.routes`);
- a `telegram.link` (the user links a Telegram account to the bot of its hosted orchestrator) is sent by the user or the
  user's own agent (also the hosted orchestrator's agent for its user, ADR-1528) and only to the
  device of the newest main session of the user's hosted orchestrator that has one (ADR-763, `GET
  /v1/me/orchestrator` `orchestrator`, also when closed; `agent_hub.agents.hosted.newest_main_device`; any other
  device is `403 device_not_assigned`); its slot is the user, so a new link replaces the open one; it lives 10
  minutes (`TTL_BY_KIND`) and lets the device write the user's `telegram_bot` record (`CREDENTIAL_KINDS`);
- a `program.login` (the second agent program's subscription login) goes only to a device that announced
  `login.program` - its runner handles the kind and the program's login command is there (`409 peer_outdated` with
  that device otherwise, a central executor included); with a `slot` it logs in the subscription of that ID, one of the
  owner's of the second program - the organization's or the sender's own - or a new further one (`_program_slot`,
  ADR-1882 amendments of 2026-12-24 and 2026-12-27), without one the owner's primary one;
- a `github.release_review` (the GitHub approval of a release, ADR-1821 section 7) comes only with the release
  approval that orders the merge (`APPROVAL_ONLY`, `agent_hub.release.review`), never through
  `POST /v1/device-requests`, and goes only to a valid central executor (`CENTRAL_ONLY`: `403 device_not_assigned` for
  every other device, `409 conflict` `central_unavailable` without one) that announced `github.release_review`;
- a `kas.call` (one call of the mail provider's API with a KAS login the sender opened, `KAS_CALL`, ADR-5505) is an
  act of the person: the agent of an ordinary session never sends one (`403 forbidden`, reason `human_only`), and the
  person's hosted orchestrator only while it is active and has full access, decided inside the transaction that stores
  the request (`_provider_sender`); with `org_id` it is the organization's login and takes the rule of the
  organization's subscriptions (`ORG_KINDS`);
- a follow-up is accepted only while its root (same user - senders compared through the user they act for, ADR-082
  section 9.12 -, device and kind, itself no follow-up) is `pending` or
  `delivered` and not past its expiry; anything else is `400 params_invalid` (pointer `/envelope/header/follows`;
  one answer for unknown, foreign and closed roots);
- a final response to any request of a chain answers the whole chain; when a root expires, its active follow-ups
  expire with it;
- responses carry `seq` 1, 2, ... without a gap (`409 seq_conflict` with `detail.expected_seq`); the same response
  again is accepted as a retry; new responses are accepted only while the request is active (`403 forbidden`).

Expiry is enforced lazily inside every write that depends on it and by the job `requests.expire`
(`agent_hub.requests.jobs`), which also fails the active requests of devices that are no longer eligible.

**The picture of a check for humans** (`claude.login` and `program.login`, ADR-100 section 4 and its amendment of
2026-12-12: the hub stores no pictures). A stored response never carries it; the device posts it apart (`POST
/v1/device/requests/{id}/picture`, `post_picture`): a response envelope sealed to the requester like every response,
whose header `seq` is the number of the picture (`frame`, 1 to `MAX_FRAMES`) and `final` false. It goes only into the
unlogged relay `hub.request_picture`, one row per root request: the newest picture replaces an older one (a picture
not newer than the stored one is answered and dropped), and `user_view` hands it to the requester with the request's
responses while the request is active. The row goes (`drop_picture`, `drop_ended_pictures`) with the next response
after the picture's own `verify` response (`after_seq`: the newest response `seq` when the picture came, so the
`verify` response that follows it keeps it and any later one ends it), when its chain ends (answered, failed,
expired, the device retired) and at the latest in the next pass of `requests.expire` after the request's expiry. The
hub never sees the picture: what it can check is the envelope, the addressing, the kind and the frame.

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import psycopg.errors

from agent_hub.agents import combinations, hosted
from agent_hub.agents.store import PAIRING_SECONDS, agent_author_key
from agent_hub.audit.chain import AuditRow, hold
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.keys import Principal
from agent_hub.central import store as central
from agent_hub.config import LIMITS
from agent_hub.credentials.eligibility import eligible_device_ids, eligible_users, holds, is_eligible, org_owners_held
from agent_hub.credentials.records import (
    MAX_SUBSCRIPTIONS,
    ORG,
    ORG_PRIMARY_KINDS,
    PROGRAM_SUBSCRIPTION,
    USER,
    Owner,
    device_key,
    held_subscriptions,
    identity_key,
    load_subscription,
    program_full,
    removed,
)
from agent_hub.crypto import request as request_format
from agent_hub.crypto.encoding import canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.device import runner_version
from agent_hub.device.features import PERSON_ACT as PERSON_ACT_FEATURE
from agent_hub.device.features import PROGRAM_LOGIN as PROGRAM_LOGIN_FEATURE
from agent_hub.device.features import (
    PROGRAM_PERSONAL,
    PROGRAM_RECORDS,
    SUBSCRIPTION_ADDRESSES,
    TELEGRAM,
    outdated_devices,
)
from agent_hub.device.features import RELEASE_REVIEW as RELEASE_REVIEW_FEATURE
from agent_hub.errors import ERROR_STATUSES, HubError
from agent_hub.features import MULTI_AGENT, Switches
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
PENDING, DELIVERED, ANSWERED, FAILED, EXPIRED = "pending", "delivered", "answered", "failed", "expired"
ACTIVE = (PENDING, DELIVERED)
TTL = timedelta(seconds=LIMITS["device_request_seconds"])
TELEGRAM_LINK = "telegram.link"
MODEL_CHECK, MODEL_LOGIN = "model.check", "model.login"
PROGRAM_LOGIN = "program.login"
"""The subscription login of the second agent program (`openai_subscription`; the owner decision of 2026-12-14, which
handles the second program's credentials exactly like the first program's): a request kind of its own, so the hub sees
in the signed header which login it routes - the plaintext of a request is sealed to the device. It is routed like
`claude.login`: to the device the client chose for it (`agent_hub.requests.purposes.PROGRAM_LOGIN`: a central executor
that serves it where one exists, else a runner device that serves it), stored only for a device that announced
`login.program` (`_program_login_device`, `409 peer_outdated` otherwise), and the device stores its result as the
owner's `openai_subscription` record under `CK` (`PUT /v1/device/credentials/{owner}/openai_subscription` with the
request, `CREDENTIAL_KINDS`) - or, for an admin's request naming the organization (`ORG_SUBSCRIPTION_KINDS`, ADR-1882
as amended on 2026-12-21), as the organization's record under its credential key."""
SUBSCRIPTION_LOGINS = frozenset({"claude.login", PROGRAM_LOGIN})
"""The logins whose device stores a subscription record (`_device_rule`), of either program: each writes one record,
which the hub names (`bound_record`)."""
RELEASE_REVIEW = "github.release_review"
"""The GitHub approval of a release of DFXswiss/agent through the platform's GitHub App in the approving person's name
(ADR-1821 section 7). Stored only for a valid central executor (`CENTRAL_ONLY`) that announced `github.release_review`
(`409 peer_outdated` otherwise)."""
PERSON_ACT = "github.person_act"
"""An act of a person on GitHub through their own connected account (ADR-3726). Stored only for a valid central executor
(`CENTRAL_ONLY`) that announced `github.person_act` (`409 peer_outdated` otherwise)."""
PERSON_ACT_ONLY = frozenset({PERSON_ACT})
"""The kind `POST /v1/device-requests` never takes either: only the act stores its request, in its own transaction
(`agent_hub.personacts.store.create` and the release approval)."""
UNWRITTEN = (
    " AND NOT EXISTS (SELECT FROM hub.person_act a WHERE a.request_id = device_request.id AND a.written_at IS NOT NULL)"
)
"""An act that has its permission may have been written on GitHub: its request stays open for the result."""
APPROVAL_ONLY = frozenset({RELEASE_REVIEW})
"""The kinds `POST /v1/device-requests` never takes (`400 header_invalid`, as an unknown kind): only the release
approval that orders a merge stores one, in its own transaction (`agent_hub.release.review.release`)."""
CENTRAL_ONLY = frozenset({MODEL_CHECK, MODEL_LOGIN, RELEASE_REVIEW, PERSON_ACT})
"""The kinds the hub offers only to a valid central executor (ADR-1027 section 3, ADR-538 section 2: "The hub offers
these device requests only to a central executor"): the check and the subscription login of the model-access records
that never go through a runner device (`agent_hub.model_credentials.store`), and the GitHub approval of a release
(`RELEASE_REVIEW`, ADR-1821 section 7) and an act of a person on GitHub (`PERSON_ACT`, ADR-3726), which no runner
device submits. Since the second program's login is
`PROGRAM_LOGIN`, a `model.login` is the login of the held family only (`google_subscription`): it is refused at its
creation with `409 combination_unavailable` and the reason `owner_decision_open` until the owner decides ADR-1027
section 12 b and c (`_central_only`), whatever kind its sealed body names - nothing is stored, nothing is sent."""
KAS_CALL = "kas.call"
"""One call of the mail provider's API (`get_mailaccounts`, `update_mailaccount`) with a KAS login the sender opened
and sealed into the request (ADR-5505): the device that checks the mailboxes of the same command makes the call, since
a session's guest reaches the hub alone. The hub never opens the login; what it decides is who may send the request
(`_provider_sender`) and which device takes it - one eligible for the sender's person, or with `org_id` one that holds
the organization's credential key (`ORG_PROVIDER_KINDS`). The device writes no record while answering it."""
TTL_BY_KIND = {"terminal.attach": timedelta(hours=12), TELEGRAM_LINK: timedelta(seconds=PAIRING_SECONDS)}
"""A kind that lives longer or shorter than `TTL`: the person's terminal of a window stays open for hours (KONZEPT E-56,
ADR-544); a Telegram link lives the existing window of a one-time code a person carries to another place, the pairing
window `agent_hub.agents.store.PAIRING_SECONDS` (10 minutes), not `TTL`'s 15: `TTL` is how long a device may take to
answer a request, while the request of `telegram.link` is also the validity of a bearer code that travels in clear in a
deep link and through Telegram (whoever sends `/start <code>` first links an account, ADR-706 section 3). The runner
keeps the same times (`agent_runner.requests.service.EXPIRY_BY_KIND`, compared by a test)."""
FOLLOWS_POINTER = "/envelope/header/follows"
REQUEST_KINDS = frozenset(
    {
        "github.connect",
        "claude.login",
        "credential.check",
        "mailbox.check",
        "vnc.open",
        "browser.operate",
        "mac.restore",
        "process.profile",
        "terminal.attach",
        TELEGRAM_LINK,
        MODEL_CHECK,
        MODEL_LOGIN,
        PROGRAM_LOGIN,
        KAS_CALL,
    }
)
KIND_FEATURES = {PROGRAM_LOGIN: MULTI_AGENT}
"""The request kinds that belong to a feature (`agent_hub.features`): while it is off in the hub's environment the kind
is answered like an unknown one (`400 header_invalid`, `request_kinds`) - the second program's login is part of
`multi_agent` (condition 3 of the owner decision of 2026-12-14)."""


def request_kinds(switches: Switches) -> frozenset[str]:
    """The request kinds a hub with `switches` takes (`KIND_FEATURES`)."""
    return REQUEST_KINDS - {kind for kind, feature in KIND_FEATURES.items() if not switches.enabled(feature)}


MAX_ENVELOPE_CT_CHARS = 349526
"""The `ct` limit of `contracts/common.json` `device_request_envelope`/`device_response_envelope` (256 KiB)."""
MAX_RESPONSES = 100
"""At most this many responses per request (`contracts/api/requests-get.response.json`)."""
PICTURE_KINDS = frozenset({"claude.login", PROGRAM_LOGIN})
"""The kinds whose root may relay the picture of a check for humans (module docstring)."""
MAX_FRAMES = 100
"""The highest number of a picture (`contracts/requests/claude.login.picture.json` and
`program.login.picture.json` `frame`)."""
CREDENTIAL_KINDS = {
    "github.connect": frozenset({"github"}),
    "claude.login": frozenset({"claude_subscription"}),
    TELEGRAM_LINK: frozenset({"telegram_bot"}),
    MODEL_LOGIN: frozenset({"google_subscription"}),
    PROGRAM_LOGIN: frozenset({"openai_subscription"}),
}
"""The credential kinds a device may write while answering a request of the kind (03-api.md section 6.1). For
`program.login`: the second program's `openai_subscription` under `CK`, or the organization's under its credential key
for an admin's request naming it (`PUT /v1/device/credentials`). For
`model.login`: the third program's `google_subscription`, only in the central store, written only by a central
executor and refused there until the owner decides (`agent_hub.model_credentials.store`) - no such request is taken
before that (`CENTRAL_ONLY`)."""

_COLUMNS = "id, user_id, device_id, kind, state, envelope, created_at, expires_at"


@dataclass(frozen=True)
class Actor:
    """Who caused a transition: a user, a device or the hub (jobs)."""

    kind: str
    id: UUID | None


HUB = Actor("hub", None)


@dataclass(frozen=True)
class RequestRow:
    """One `device_request` row."""

    id: UUID
    user_id: UUID
    device_id: UUID
    kind: str
    state: str
    envelope: str
    created_at: datetime
    expires_at: datetime

    @property
    def follows(self) -> str:
        """The `follows` header field (`""` for a root)."""
        return cast(str, json.loads(self.envelope)["header"]["follows"])

    @property
    def sender(self) -> UUID:
        """The `user` header field: the user, or the user's own-identity agent that signed the envelope."""
        return UUID(cast(str, json.loads(self.envelope)["header"]["user"]))

    @property
    def root(self) -> UUID:
        """The root of the request's chain."""
        return UUID(self.follows) if self.follows else self.id

    def active(self, now: datetime) -> bool:
        """`pending`/`delivered` and not past its expiry."""
        return self.state in ACTIVE and self.expires_at > now

    def effective_state(self, now: datetime) -> str:
        """The state, `expired` for an active request past its expiry that the job has not closed yet."""
        return EXPIRED if self.state in ACTIVE and self.expires_at <= now else self.state


@dataclass(frozen=True)
class Created:
    """The outcome of `create_request`."""

    row: RequestRow
    replayed: bool
    replaced: bool = False
    """An active request of the same kind was replaced (its chain is `failed`)."""


@dataclass(frozen=True)
class Responded:
    """The outcome of `add_response`: the stored `seq` and whether it was stored now (False for a retry)."""

    user_id: UUID
    seq: int
    stored: bool


def envelope_too_large(envelope: dict[str, Any]) -> bool:
    """The envelope's `ct` text is longer than the contract allows."""
    ct = envelope.get("ct")
    return isinstance(ct, str) and len(ct) > MAX_ENVELOPE_CT_CHARS


def _crypto_refusal(error: CryptoError) -> HubError:
    return HubError(error.code if error.code in ERROR_STATUSES else "request_invalid")


def _row(record: Any) -> RequestRow:
    return RequestRow(*record)


def load(connection: Connection, request_id: UUID, *, lock: bool = False) -> RequestRow | None:
    """One request, None if unknown."""
    suffix = " FOR UPDATE" if lock else ""
    record = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.device_request WHERE id = %s{suffix}", (request_id,)
    ).fetchone()
    return None if record is None else _row(record)


def _set_state(
    connection: Connection, row: RequestRow, state: str, *, now: datetime, actor: Actor, error_code: str | None = None
) -> None:
    connection.execute("UPDATE hub.device_request SET state = %s WHERE id = %s", (state, row.id))
    if state not in ACTIVE:
        drop_picture(connection, row.id)
    audit_state(connection, row, state, now=now, actor=actor, error_code=error_code)


def drop_picture(connection: Connection, request_id: UUID) -> None:
    """Remove the relayed picture of a request (module docstring)."""
    connection.execute("DELETE FROM hub.request_picture WHERE request_id = %s", (request_id,))


def drop_ended_pictures(connection: Connection, now: datetime) -> int:
    """Remove every relayed picture whose request is no longer active (also one past its expiry that the job has not
    closed yet); the number removed."""
    removed = connection.execute(
        "DELETE FROM hub.request_picture p WHERE NOT EXISTS (SELECT 1 FROM hub.device_request r"
        " WHERE r.id = p.request_id AND r.state IN ('pending', 'delivered') AND r.expires_at > %s)",
        (now,),
    )
    return removed.rowcount


def fail_device(connection: Connection, device_id: UUID) -> list[RequestRow]:
    """Lock the device's active requests and set them `failed`, without their audit rows (the retirement of a device,
    `agent_hub.platform.retire`, which writes them with `audit_state` after its other row locks, so that the audit lock
    comes last); the failed requests as they were."""
    rows = [
        _row(record)
        for record in connection.execute(
            f"SELECT {_COLUMNS} FROM hub.device_request WHERE device_id = %s AND state IN ('pending', 'delivered')"
            " ORDER BY created_at, id FOR UPDATE",
            (device_id,),
        )
    ]
    if rows:
        ids = [str(row.id) for row in rows]
        connection.execute("UPDATE hub.device_request SET state = %s WHERE id = ANY(%s::uuid[])", (FAILED, ids))
        connection.execute("DELETE FROM hub.request_picture WHERE request_id = ANY(%s::uuid[])", (ids,))
    return rows


def fail_agents(connection: Connection, user_id: UUID, agent_ids: Collection[UUID]) -> list[RequestRow]:
    """Lock the active requests these agents of the user signed and set them `failed`, without their audit rows (the
    revocation of the agents, `agent_hub.agents.revocation`, which writes them with `audit_state` after its other
    locks, as `fail_device`); the failed requests as they were."""
    rows = [
        _row(record)
        for record in connection.execute(
            f"SELECT {_COLUMNS} FROM hub.device_request WHERE user_id = %s AND state IN ('pending', 'delivered')"
            " AND envelope::jsonb #>> '{header,user}' = ANY(%s::text[]) ORDER BY created_at, id FOR UPDATE",
            (user_id, [str(agent) for agent in agent_ids]),
        )
    ]
    if rows:
        ids = [row.id for row in rows]
        connection.execute("UPDATE hub.device_request SET state = %s WHERE id = ANY(%s::uuid[])", (FAILED, ids))
        connection.execute("DELETE FROM hub.request_picture WHERE request_id = ANY(%s::uuid[])", (ids,))
    return rows


def audit_state(
    connection: Connection, row: RequestRow, state: str, *, now: datetime, actor: Actor, error_code: str | None = None
) -> None:
    """The audit row `device_request.<state>` of a transition of `row` (every transition is audited): kept back inside a
    caller's `held` block on `connection` - the release approval, whose request may expire or replace older ones before
    its order locks the merge request, so the global audit lock still comes last -, appended at once everywhere else
    (`audit.chain.hold`)."""
    hold(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor.kind,
            actor_id=actor.id,
            action=f"device_request.{state}",
            result="ok",
            device_id=row.device_id,
            target_kind="device_request",
            target_id=str(row.id),
            detail={"kind": row.kind, "error_code": error_code},
        ),
    )


def end_chain(
    connection: Connection, root: UUID, state: str, *, now: datetime, actor: Actor, error_code: str | None = None
) -> list[RequestRow]:
    """Close every active request of a chain with `state` (and `error_code` in their audit rows): every row is locked,
    root first, before the first audit row; the closed requests."""
    rows = [
        _row(record)
        for record in connection.execute(
            f"SELECT {_COLUMNS} FROM hub.device_request WHERE state IN ('pending', 'delivered')"
            " AND (id = %(root)s OR envelope::jsonb #>> '{header,follows}' = %(root)s::text)"
            " ORDER BY created_at, id FOR UPDATE",
            {"root": root},
        )
    ]
    for row in rows:
        _set_state(connection, row, state, now=now, actor=actor, error_code=error_code)
    return rows


def expire_due(connection: Connection, now: datetime, *, user_id: UUID | None = None) -> int:
    """Close the active requests past their expiry (of one user, or all) with their chains; the number closed.

    A follow-up is created after its root and expires after it, so a due request always closes its whole chain."""
    closed = 0
    while (count := expire_next(connection, now, user_id=user_id)) is not None:
        closed += count
    return closed


def expire_next(connection: Connection, now: datetime, *, user_id: UUID | None = None) -> int | None:
    """Close the chain of the next active request past its expiry (of one user, or all): the number closed, None when
    no request is due. The oldest chain comes first, the lock order of `fail_device` and of a report of a device's
    sign-ins (`agent_hub.requests.places`), which moves expiries, so their order is not that of the creation. The job
    `requests.expire` closes each chain in a transaction of its own (`requests.jobs`)."""
    record = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.device_request WHERE state IN ('pending', 'delivered') AND expires_at <= %s"
        " AND (%s::uuid IS NULL OR user_id = %s) ORDER BY created_at, id LIMIT 1 FOR UPDATE",
        (now, user_id, user_id),
    ).fetchone()
    if record is None:
        return None
    return len(end_chain(connection, _row(record).root, EXPIRED, now=now, actor=HUB))


_ACTIVE_SENDERS = "SELECT id FROM hub.agent WHERE id = ANY(%s::uuid[]) AND state = 'active'"


def active_senders(connection: Connection, rows: Collection[RequestRow]) -> set[UUID]:
    """The senders among those of `rows` that may still ask a device for something: every user, and an agent while it
    is active. No statement when no agent sent one of them."""
    users = {row.user_id for row in rows}
    agents = {row.sender for row in rows} - users
    if not agents:
        return users
    return users | {found[0] for found in connection.execute(_ACTIVE_SENDERS, (list(agents),))}


def serves(connection: Connection, device_id: UUID, row: RequestRow, root_key: bytes) -> bool:
    """The device still serves the request: its sender may still ask (`active_senders`: from the commit of an agent's
    revocation on, no device is served or answers a request the agent signed, also one it stored at the same moment,
    ADR-4880), and the device may still take it: for an admin's request about an organization's subscription (ADR-1892)
    a device that holds the organization's credential key (`org_device`) while the sender is still an active admin of
    it - the rule
    `create_request` admitted the device by (`_require_device`) -, for every other request a device eligible for the
    user's `CK`. The device end of a VNC tunnel asks the same (`agent_hub.vnc.routes.addressed`)."""
    if row.sender not in active_senders(connection, [row]):
        return False
    org = request_org(connection, row.id) if row.kind in ORG_KINDS else None
    if org is not None:
        return rights.can(connection, row.user_id, rights.ORG_ADMIN, org_id=org) and org_device(
            connection, device_id, org, row.kind, root_key
        )
    return is_eligible(connection, device_id, row.user_id)


def org_device(connection: Connection, device_id: UUID, org: UUID, kind: str, root_key: bytes) -> bool:
    """The device serves an admin's request of `kind` about the organization's subscription (ADR-1892): it holds the
    organization's credential key (`holds`) - one rule for every kind of `ORG_KINDS`, the login of the organization's
    subscription of the second agent program (`PROGRAM_LOGIN`) as that of its first-program subscriptions
    (`claude.login`, ADR-1882 amendment of 2026-12-23)."""
    del kind  # every kind of `ORG_KINDS` goes to the holders of the organization's key alike
    return holds(connection, device_id, org, root_key)


def active_requests(connection: Connection) -> list[RequestRow]:
    """The active requests, oldest first, read without a lock."""
    return [
        _row(record)
        for record in connection.execute(
            f"SELECT {_COLUMNS} FROM hub.device_request WHERE state IN ('pending', 'delivered') ORDER BY created_at, id"
        )
    ]


def fail_request(connection: Connection, request_id: UUID, now: datetime) -> int:
    """Fail a request whose device no longer serves it (`device_not_assigned`), decided before (`serves`); only what is
    still active - a request that expired or ended since keeps its state; the number failed. A root fails with its
    active follow-ups at once (`end_chain`: every row of the chain locked, root first, before the first audit row), so
    no follow-up outlives its failed root, as when a single transaction failed them all (Review 2 of #2419). The root
    is locked first in a statement of its own and the chain read in the next one: a statement that waited on the root
    keeps its snapshot, so a follow-up whose creator held the root (`_check_follows`) and committed meanwhile would be
    missed, and none can be admitted once the root is held. A follow-up is locked after its root (the lock order of
    `end_chain`, as `_addressed`) and fails alone: its root's device still served the root when the job decided."""
    found = load(connection, request_id)
    if found is None:
        return 0
    load(connection, found.root, lock=True)
    if not found.follows:
        return len(end_chain(connection, found.id, FAILED, now=now, actor=HUB, error_code="device_not_assigned"))
    row = load(connection, request_id, lock=True)
    if row is None or row.state not in ACTIVE:
        return 0
    _set_state(connection, row, FAILED, now=now, actor=HUB, error_code="device_not_assigned")
    return 1


def fail_ineligible(connection: Connection, now: datetime, root_key: bytes = b"") -> int:
    """Fail the active requests whose device no longer serves them (`serves`, then `fail_request`) in the caller's
    transaction; the number failed, a root's follow-ups counted with it. The job `requests.expire` takes the same steps,
    each in a transaction of its own (`requests.jobs`)."""
    decided = [row.id for row in active_requests(connection) if not serves(connection, row.device_id, row, root_key)]
    return sum(fail_request(connection, request_id, now) for request_id in decided)


def lock_user(connection: Connection, user_id: UUID) -> None:
    """One request of a user is created at a time."""
    connection.execute("SELECT 1 FROM hub.principal WHERE id = %s FOR UPDATE", (user_id,))


def lock_logins(connection: Connection, user_id: UUID, kind: str) -> None:
    """Lock the user's active requests, oldest first, before a new login (any other `kind`: nothing) closes
    those that are due and those it replaces, which may be older. A report of a device's sign-ins
    (`agent_hub.requests.places`) locks several in this order, so neither ever holds a younger one while it waits for
    an older one."""
    if kind not in SUBSCRIPTION_LOGINS:
        return
    connection.execute(
        "SELECT 1 FROM hub.device_request WHERE user_id = %s AND state IN ('pending', 'delivered')"
        " ORDER BY created_at, id FOR UPDATE",
        (user_id,),
    )


def _check_follows(
    connection: Connection, header: dict[str, object], user_id: UUID, now: datetime, org_id: UUID | None = None
) -> RequestRow:
    """The root a follow-up names: the same user, device and kind, active, and - for a request about an organization's
    subscription (ADR-1892) - the same organization, so a step never moves to another owner's subscription."""
    original = load(connection, UUID(cast(str, header["follows"])), lock=True)
    if (
        original is None
        or original.user_id != user_id
        or str(original.device_id) != header["device"]
        or original.kind != header["kind"]
        or original.follows
        or not original.active(now)
        or (original.kind in ORG_KINDS and request_org(connection, original.id) != org_id)
    ):
        raise HubError("params_invalid", detail={"pointers": [FOLLOWS_POINTER]})
    return original


ORG_REQUEST_KINDS = frozenset({"github.connect"})
"""The kinds a request of an admin may name an organization for: a company identity (ADR-078)."""
ORG_SUBSCRIPTION_KINDS = frozenset({"claude.login", "mailbox.check", PROGRAM_LOGIN})
"""The kinds an admin's request names an organization for while the switch `org_subscriptions` is on (ADR-1892): the
login and the mailbox check of the organization's subscription, and the login of the organization's subscription of
the second agent program (ADR-1882 as amended on 2026-12-21 and 2026-12-23: its `openai_subscription` record, held by
the organization like its Claude subscriptions and stored under the organization's credential key; every device that
holds that key serves it, the rule of its first-program subscriptions, `org_device`). While answering one the device
writes only the organization's subscription, never the sender's own record (`_owner_of`)."""
ORG_SCREEN_KINDS = frozenset({"vnc.open"})
"""The kinds an admin's request names an organization for besides `ORG_SUBSCRIPTION_KINDS`, under the same switch and
the same device rule: the screen of the check for humans of the organization's login (ADR-106 for ADR-1892). The device
writes no record while answering it."""
ORG_PROVIDER_KINDS = frozenset({KAS_CALL})
"""The kinds an admin's request names an organization for besides those, under the same switch and the same device
rule: a call of the mail provider with the organization's KAS login (`KAS_CALL`, ADR-5505), which so stays with the
devices that hold the organization's credential key. The device writes no record while answering it."""
ORG_KINDS = ORG_SUBSCRIPTION_KINDS | ORG_SCREEN_KINDS | ORG_PROVIDER_KINDS
"""Every kind an admin's request may name an organization for (`ORG_SUBSCRIPTION_KINDS`, `ORG_SCREEN_KINDS`,
`ORG_PROVIDER_KINDS`): admitted, listed, delivered and kept by the device rule of the organization's key (`serves`)."""


def _owner_of(connection: Connection, row: RequestRow, owner_id: UUID) -> bool:
    """`owner_id` is the one owner the request authorizes a write of (`authorizes_write`): for a request of
    `ORG_SUBSCRIPTION_KINDS` that names an organization that organization, while the sender is still an active admin of
    it (ADR-1892) - the device writes the organization's subscription while answering it, and nothing of the sender;
    for every other request its sender."""
    org = request_org(connection, row.id) if row.kind in ORG_SUBSCRIPTION_KINDS else None
    if org is None:
        return row.user_id == owner_id
    return org == owner_id and rights.can(connection, row.user_id, rights.ORG_ADMIN, org_id=org)


_BINDINGS = "SELECT credential_id FROM hub.device_request WHERE id = %s AND kind = ANY(%s)"
"""The binding a `program.login` holds in its own row (the hub of #2325 and the previous hub code write it there), read
without a lock by the request's primary key; no row for a request of another kind (`bind_record`)."""
_BIND = (
    "INSERT INTO hub.request_binding (request_id, credential_id) VALUES (%s, %s) ON CONFLICT (request_id) DO NOTHING"
)
"""The binding of `bind_record` in `hub.request_binding`; a request bound already keeps its row."""


def bind_record(
    connection: Connection, request_id: UUID, record_id: str, kinds: Collection[str] = (PROGRAM_LOGIN,)
) -> bool:
    """Bind a login request to the record its first stored write named, in the write's transaction (the
    migration `20261223200001_transfer_login_replay_order`): False when the request is bound to another record
    already. A repeat of the login's write after its answer was lost - and after a transfer moved that record to
    another owner meanwhile - can then never create a second record of the same login under the former owner: the
    repeat that read the former owner's empty slot names a new record ID and is refused (ADR-1882 amendment). A request
    of another kind than `kinds` binds nothing (True): a `program.login` always binds, a `claude.login` with every
    write of a subscription as well (`SUBSCRIPTION_LOGINS`), so the client that followed it can compare its account
    (`agent_platform.orgsubs.refuse_same_account`).

    The binding lives outside the request's row (`hub.request_binding`, the migration
    `20261224005232_request_binding`), and the request is read without a lock, as `authorizes_write` reads it: the
    write holds the audit lock here (`records.put_record`), and a device's response, the expiry, a new request and the
    job `requests.expire` lock request rows and then take the audit lock, so a write that waited for a request row
    would close a cycle. Two writes of one request are serialized by the owner's lock (`records.lock_owner`), which
    each takes first, before any other lock; the primary key refuses a second binding anyway (`ON CONFLICT DO
    NOTHING`). A binding the hub of #2325 or the previous hub code wrote into the request's row
    (`hub.device_request.credential_id`, kept for the roll-out and a rollback) is honoured as well: the write is refused
    when its record differs from any binding."""
    found = connection.execute(_BINDINGS, (request_id, list(kinds))).fetchone()
    if found is None:
        return True
    connection.execute(_BIND, (request_id, UUID(record_id)))
    bound = connection.execute(
        "SELECT credential_id FROM hub.request_binding WHERE request_id = %s", (request_id,)
    ).fetchone()
    bindings = {str(item) for item in (found[0], cast(tuple[Any], bound)[0]) if item is not None}
    return bindings == {str(UUID(record_id))}


def bound_record(connection: Connection, request_id: UUID) -> UUID | None:
    """The record a login wrote already (`bind_record`), None before its first stored write."""
    row = connection.execute(
        "SELECT credential_id FROM hub.request_binding WHERE request_id = %s", (request_id,)
    ).fetchone()
    return None if row is None else cast(UUID, row[0])


def login_record(connection: Connection, request_id: UUID) -> UUID | None:
    """The subscription a login of either program names (`slot`), None for the owner's primary one; read without a lock
    by the request's primary key, as `authorizes_write` reads it."""
    row = connection.execute(
        "SELECT slot FROM hub.device_request WHERE id = %s AND kind = ANY(%s)",
        (request_id, sorted(SUBSCRIPTION_LOGINS)),
    ).fetchone()
    return None if row is None else cast(UUID | None, row[0])


def request_org(connection: Connection, request_id: UUID) -> UUID | None:
    """The organization a request names (`github.connect` for a company identity), None for a user's request."""
    row = connection.execute("SELECT (SELECT org_id FROM hub.device_request WHERE id = %s)", (request_id,)).fetchone()
    return cast(UUID | None, cast(tuple[Any], row)[0])


def _checked_header(
    connection: Connection,
    user_id: UUID,
    envelope: dict[str, Any],
    org_id: UUID | None,
    sender: UUID,
    *,
    kinds: frozenset[str] = REQUEST_KINDS,
    org_subscriptions: bool = False,
) -> dict[str, object]:
    """The request's verified header: the sender's signature (the user or the user's own-identity agent), a known
    kind (of `kinds`, `request_kinds`), the size, the sender and the organization."""
    user_sig = identity_key(connection, user_id) if sender == user_id else agent_author_key(connection, user_id, sender)
    if user_sig is None:
        raise HubError("forbidden")
    try:
        header = request_format.verify_request(envelope, user_sig)
    except CryptoError as error:
        raise _crypto_refusal(error) from None
    if header["kind"] not in kinds:
        raise HubError("header_invalid")
    if envelope_too_large(envelope):
        raise HubError("size_exceeded")
    if header["user"] != str(sender):
        raise HubError("forbidden")
    org_kinds = ORG_REQUEST_KINDS | (ORG_KINDS if org_subscriptions else frozenset())
    if org_id is not None and (
        header["kind"] not in org_kinds or not rights.can(connection, user_id, rights.ORG_ADMIN, org_id=org_id)
    ):
        raise HubError("forbidden")
    return header


def _telegram_slot(connection: Connection, user_id: UUID, device_id: UUID) -> UUID:
    """The slot of a `telegram.link` (the user: one open link per user) after its rule: only to the device of the newest
    main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`,
    also when closed), where its Telegram channel runs (`403 device_not_assigned` for any other device, as for a
    device that cannot serve the user). The sender is the user or the user's own agent as for every request, also the
    hosted orchestrator's agent for its user (ADR-1528). A device whose runner has not announced the Telegram bridge
    (`agent_hub.device.features.TELEGRAM`) is `409 peer_outdated` with that device: its
    runner would answer the link `upstream_error` at once and never read the bot (production 2026-12-10, devices left
    on an older runner after the hub's release)."""
    if hosted.newest_main_device(connection, user_id) != device_id:
        raise HubError("device_not_assigned")
    outdated = outdated_devices(connection, [str(device_id)], TELEGRAM)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated})
    return user_id


def _program_login_device(connection: Connection, device_id: UUID) -> None:
    """A `program.login` goes only to a device that runs the second program's login (`login.program`,
    `agent_hub.device.features.PROGRAM_LOGIN`; the purpose `program_login` offers no other): `409 peer_outdated` with
    that device otherwise - a runner without the handler or without the program's login command would end the login at
    once. The same for a central executor: it serves the login only with the announcement."""
    outdated = outdated_devices(connection, [str(device_id)], PROGRAM_LOGIN_FEATURE)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated})


def _program_slot(connection: Connection, device_id: UUID, owner: Owner, slot: UUID, *, create: bool) -> None:
    """The subscription a `program.login` names (`slot`, ADR-1882 amendments of 2026-12-24 and 2026-12-27): a stored one
    of `owner` - of the organization the request names, else the sender's own - or a new further one, for an
    organization only while `create`, the switch `org_program_subscriptions`, is on. Any other ID is `request_invalid`
    (pointer `/slot`), also the one of a further one that was removed (`records.removed`): a login never brings it back;
    a new one beyond the program's `MAX_SUBSCRIPTIONS` is `size_exceeded` (`program_full`) before anybody signs in. The
    device must take a login by an ID: an organization's with `model.program_records`, a person's with
    `model.program_personal`, also of the primary record. An older runner would write the login into the primary record,
    or refuse every login of a person that names a record (`upstream_error`), so it is `409 peer_outdated` with that
    device; the login without a slot still goes to it."""
    found = load_subscription(connection, slot)
    named = found is not None and found.kind in ORG_PRIMARY_KINDS and found.owner == owner
    feature = PROGRAM_PERSONAL if owner.kind == USER else PROGRAM_RECORDS
    outdated = outdated_devices(connection, [str(device_id)], feature)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated})
    if not named and (found is not None or (owner.kind == ORG and not create)):
        raise HubError("request_invalid", detail={"pointers": ["/slot"]})
    if found is None and removed(connection, owner, slot):
        raise HubError("request_invalid", detail={"pointers": ["/slot"]})
    if found is None and held_subscriptions(connection, owner.id, PROGRAM_SUBSCRIPTION) >= MAX_SUBSCRIPTIONS:
        raise program_full(PROGRAM_SUBSCRIPTION)


ANNOUNCED = {RELEASE_REVIEW: RELEASE_REVIEW_FEATURE, PERSON_ACT: PERSON_ACT_FEATURE}
"""The kinds a central executor takes only once it announced the feature (ADR-1821 section 7, ADR-3726)."""


def _device_rule(connection: Connection, kind: str, user_id: UUID, device_id: UUID, slot: UUID | None) -> UUID | None:
    """The rule of a kind bound to what its device runs, and the slot the request keeps: a `telegram.link` takes the
    user (`_telegram_slot`), a `program.login` needs `login.program` (`_program_login_device`); every other kind keeps
    `slot`. A `github.release_review` and a `github.person_act` need their feature announced, also by a central
    executor (`ANNOUNCED`). A login of a subscription needs `subscriptions.addresses`: its record is stored only with
    the address of its account (ADR-1892 section 6e), so on an older runner a finished login would be lost."""
    if kind == TELEGRAM_LINK:
        return _telegram_slot(connection, user_id, device_id)
    if kind in ANNOUNCED:
        outdated = outdated_devices(connection, [str(device_id)], ANNOUNCED[kind])
        if outdated:
            raise HubError("peer_outdated", detail={"devices": outdated})
    if kind == PROGRAM_LOGIN:
        _program_login_device(connection, device_id)
    if kind in SUBSCRIPTION_LOGINS:
        outdated = outdated_devices(connection, [str(device_id)], SUBSCRIPTION_ADDRESSES)
        if outdated:
            raise HubError("peer_outdated", detail={"devices": outdated})
    return slot


def require_central(connection: Connection, device_id: UUID, root_key: bytes) -> None:
    """A request of a kind of `CENTRAL_ONLY` goes to a valid central executor only (ADR-1027, ADR-538 section 2,
    ADR-1821 section 7): `409 conflict` with reason `central_unavailable` while no valid central executor exists, `403
    device_not_assigned` for any other device - every runner device."""
    if central.is_executor(connection, device_id, root_key):
        return
    if not central.executors(connection, root_key):
        raise HubError("conflict", detail={"reason": "central_unavailable"})
    raise HubError("device_not_assigned")


def _central_only(connection: Connection, header: dict[str, object], root_key: bytes) -> None:
    """A request of a kind of `CENTRAL_ONLY`: a `model.login` waits for the owner (the subscription login of the held
    family, ADR-1027 section 12 b and c: `409 combination_unavailable`, reason `owner_decision_open`); a `model.check`
    and a `github.release_review` go to a valid central executor only (`require_central`)."""
    if header["kind"] == MODEL_LOGIN:
        raise combinations.unavailable(combinations.OWNER_DECISION_OPEN)
    require_central(connection, UUID(cast(str, header["device"])), root_key)


def _require_device(
    connection: Connection,
    user_id: UUID,
    device_id: UUID,
    *,
    follows: bool,
    org_holder: UUID | None = None,
    root_key: bytes = b"",
    kind: str = "",
) -> None:
    """The device may take the request: one the user may reach (`403 device_not_assigned` otherwise) - for a request
    about an organization's subscription (`org_holder`, ADR-1892) one that holds the organization's credential key
    (`org_device`) -, and, for a new request (not a step
    that `follows` a chain running there already, which is running work), one whose runner meets the minimum
    runner version (KONZEPT E-89, `409 peer_outdated` with the device)."""
    if org_holder is not None:
        if not org_device(connection, device_id, org_holder, kind, root_key):
            raise HubError("device_not_assigned")
    elif device_id not in eligible_device_ids(connection, user_id):
        raise HubError("device_not_assigned")
    if not follows and runner_version.device_below(connection, device_id):
        raise HubError("peer_outdated", detail={"devices": [str(device_id)]})


def _provider_sender(connection: Connection, kind: object, caller: Principal | None, *, locked: bool) -> None:
    """Who may send a `kas.call` (`KAS_CALL`, ADR-5505), by the rule of the organization's KAS login
    (`agent_hub.credentials.orgkas`, ADR-4749 D6): the agent of an ordinary session never (`403 forbidden`, reason
    `human_only`, before anything is read: `locked` false); the person's hosted orchestrator only while it is active
    and has full access, asked once the request's rows are locked and before anything is written (`locked` true,
    `orgkas.allow`: `401 key_revoked` after its revocation, which waits for this transaction or came first). A person
    and the agent a person connected send one as they call the provider themselves. A request of another `kind` is
    not judged here."""
    if kind != KAS_CALL:
        return
    from agent_hub.credentials import orgkas  # noqa: PLC0415 - its imports reach modules that import this one

    if not locked:
        if orgkas.limited(caller):
            raise HubError("forbidden", detail={"reason": "human_only"})
        return
    orgkas.allow(connection, caller)


def create_request(
    connection: Connection,
    user_id: UUID,
    envelope: dict[str, Any],
    now: datetime,
    *,
    org_id: UUID | None = None,
    sender: UUID | None = None,
    slot: UUID | None = None,
    root_key: bytes = b"",
    kinds: frozenset[str] = REQUEST_KINDS,
    org_subscriptions: bool = False,
    org_program_subscriptions: bool = False,
    caller: Principal | None = None,
) -> Created:
    """Store a new request of the user (module docstring); an identical repeat is answered as `replayed`. `sender` is
    the user's own-identity agent that signs the envelope (default: the user); `slot` the root's subject (only kept for
    a root; a `telegram.link` always takes the user); `root_key` the platform root key that judges the central
    certificates of a kind of `CENTRAL_ONLY`; `kinds` the kinds the hub takes now (`request_kinds`);
    `org_subscriptions` the switch of ADR-1892: an admin's request of `ORG_KINDS` about an organization's subscription
    names the organization (`org_id`) and goes to a device that holds its credential key (`org_device`);
    `org_program_subscriptions` the switch of ADR-1882 under which a `program.login` may name a new subscription of the
    organization (`_program_slot`); `caller` the principal that signed the HTTP request when it is an agent, by which
    a `kas.call` is judged (`_provider_sender`)."""
    header = _checked_header(
        connection, user_id, envelope, org_id, sender or user_id, kinds=kinds, org_subscriptions=org_subscriptions
    )
    _provider_sender(connection, header["kind"], caller, locked=False)
    if header["kind"] in CENTRAL_ONLY:
        _central_only(connection, header, root_key)
    text = canonical(envelope).decode("ascii")
    lock_user(connection, user_id)
    request_id = UUID(cast(str, header["id"]))
    existing = load(connection, request_id)
    if existing is not None:
        if existing.user_id == user_id and existing.envelope == text and request_org(connection, request_id) == org_id:
            # a repeated `kas.call` is judged like a new one
            _provider_sender(connection, header["kind"], caller, locked=True)
            unchanged()
            return Created(row=existing, replayed=True)
        raise HubError("id_conflict")
    device_id = UUID(cast(str, header["device"]))
    org_holder = org_id if org_id is not None and header["kind"] in ORG_KINDS else None
    _require_device(
        connection,
        user_id,
        device_id,
        follows=bool(header["follows"]),
        org_holder=org_holder,
        root_key=root_key,
        kind=str(header["kind"]),
    )
    slot = _device_rule(connection, str(header["kind"]), user_id, device_id, slot)
    if header["kind"] == PROGRAM_LOGIN and slot is not None and not header["follows"]:
        _program_slot(
            connection,
            device_id,
            Owner(user_id, USER) if org_id is None else Owner(org_id, ORG),
            slot,
            create=org_program_subscriptions,
        )
    lock_logins(connection, user_id, str(header["kind"]))
    expire_due(connection, now, user_id=user_id)
    expires_at = now + TTL_BY_KIND.get(str(header["kind"]), TTL)
    if header["follows"]:
        expires_at = min(expires_at, _check_follows(connection, header, user_id, now, org_id).expires_at)
    replaced = False
    if header["follows"]:
        slot = None
    else:
        # one open root per device, kind and slot; a `telegram.link` is one per user on any device (its slot is the
        # user), so a link to the device the orchestrator moved to ends the one still open on the former device
        params: tuple[object, ...]
        if header["kind"] == TELEGRAM_LINK:
            where, params = "kind = %s", (TELEGRAM_LINK,)
        else:
            where, params = "device_id = %s AND kind = %s", (device_id, header["kind"])
        if header["kind"] == PERSON_ACT:
            where += UNWRITTEN
        for record in connection.execute(
            f"SELECT {_COLUMNS} FROM hub.device_request WHERE user_id = %s AND {where}"
            " AND slot IS NOT DISTINCT FROM %s"
            " AND state IN ('pending', 'delivered') AND envelope::jsonb #>> '{header,follows}' = ''"
            " ORDER BY created_at, id",
            (user_id, *params, slot),
        ).fetchall():
            end_chain(connection, _row(record).id, FAILED, now=now, actor=Actor("user", user_id))
            replaced = True
    # a `kas.call`: after every row of a request this transaction locks and before the request is written: the check
    # takes the audit lock, which a revocation takes behind the rows of the requests (`agents.revocation`)
    _provider_sender(connection, header["kind"], caller, locked=True)
    row = RequestRow(request_id, user_id, device_id, str(header["kind"]), PENDING, text, now, expires_at)
    try:
        with connection.transaction():
            connection.execute(
                f"INSERT INTO hub.device_request ({_COLUMNS}, org_id, slot)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    row.id,
                    row.user_id,
                    row.device_id,
                    row.kind,
                    row.state,
                    row.envelope,
                    row.created_at,
                    row.expires_at,
                    org_id,
                    slot,
                ),
            )
    except psycopg.errors.UniqueViolation:
        raise HubError("id_conflict") from None
    # kept back inside a caller's `held` block (the release approval, whose order locks merge requests after this),
    # appended at once everywhere else
    hold(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user_id,
            action="device_request.pending",
            result="ok",
            device_id=device_id,
            target_kind="device_request",
            target_id=str(row.id),
            detail={"kind": row.kind, "error_code": None},
        ),
    )
    return Created(row=row, replayed=False, replaced=replaced)


def responses(connection: Connection, request_id: UUID) -> list[dict[str, Any]]:
    """The responses of a request in `seq` order."""
    return [
        {"seq": seq, "envelope": json.loads(envelope), "created_at": format_time(created_at)}
        for seq, envelope, created_at in connection.execute(
            "SELECT seq, envelope, created_at FROM hub.device_response WHERE request_id = %s ORDER BY seq",
            (request_id,),
        )
    ]


def user_view(connection: Connection, user_id: UUID, request_id: UUID, now: datetime) -> dict[str, Any]:
    """`GET /v1/device-requests/{id}` for its user (`404 not_found` for anybody else); `org_id` the organization the
    request names (a company identity, or ADR-1892 the organization's subscription), null for a user's own, so a client
    follows such a request, its follow-ups and its screen with the device of the organization's key. A login of a
    subscription of either program also names the record it wrote (`subscription_id`, `bound_record`; null before its
    first stored write), so the admin's client that followed it compares exactly that one with the organization's others
    (ADR-1882 point 8); a follow-up with the code names the one of its root, whose request the device writes for."""
    row = load(connection, request_id)
    if row is None or row.user_id != user_id:
        raise HubError("not_found")
    org = request_org(connection, row.id)
    login = row.kind in SUBSCRIPTION_LOGINS
    bound = bound_record(connection, row.root) if login else None
    return {
        "request_id": str(row.id),
        "kind": row.kind,
        "device_id": str(row.device_id),
        "org_id": None if org is None else str(org),
        "state": row.effective_state(now),
        "created_at": format_time(row.created_at),
        "expires_at": format_time(row.expires_at),
        "responses": responses(connection, row.id),
        "picture": picture(connection, row, now),
        **({"subscription_id": None if bound is None else str(bound)} if login else {}),
    }


def picture(connection: Connection, row: RequestRow, now: datetime) -> dict[str, Any] | None:
    """The relayed picture of an active request `{frame, envelope}`, None without one (module docstring)."""
    if not row.active(now):
        return None
    found = connection.execute(
        "SELECT frame, envelope FROM hub.request_picture WHERE request_id = %s", (row.id,)
    ).fetchone()
    return None if found is None else {"frame": int(found[0]), "envelope": json.loads(found[1])}


def _addressed(connection: Connection, device_id: UUID, request_id: UUID, root_key: bytes) -> RequestRow:
    """The request, locked after its root (the lock order of `end_chain`, so no deadlock with it); a request of a kind
    of `CENTRAL_ONLY` only while the device is still a valid central executor."""
    found = load(connection, request_id)
    if found is not None and found.follows:
        load(connection, found.root, lock=True)
    row = load(connection, request_id, lock=True)
    if row is None or row.device_id != device_id or not serves(connection, device_id, row, root_key):
        raise HubError("not_found")
    if row.kind in CENTRAL_ONLY and not central.is_executor(connection, device_id, root_key):
        raise HubError("not_found")
    return row


def device_fetch(
    connection: Connection, device_id: UUID, request_id: UUID, now: datetime, *, root_key: bytes = b""
) -> dict[str, Any]:
    """`GET /v1/device/requests/{id}`: the envelope for the addressed device; a pending request becomes `delivered`."""
    row = _addressed(connection, device_id, request_id, root_key)
    if row.state == PENDING and row.active(now):
        _set_state(connection, row, DELIVERED, now=now, actor=Actor("device", device_id))
    return {"envelope": json.loads(row.envelope)}


def _response_header(
    connection: Connection, row: RequestRow, device_id: UUID, envelope: dict[str, Any]
) -> dict[str, object]:
    """The verified header of a response envelope of the device to `row` (signature, addressing, size)."""
    try:
        header = request_format.verify_response(envelope, device_key(connection, device_id))
    except CryptoError as error:
        raise _crypto_refusal(error) from None
    # the response names the request's sender: the user, or the user's own-identity agent (ADR-082)
    addressed = (str(row.id), str(device_id), row.kind)
    senders = (str(row.user_id), json.loads(row.envelope)["header"]["user"])
    if (header["in_reply_to"], header["device"], header["kind"]) != addressed or header["user"] not in senders:
        raise HubError("header_invalid")
    if envelope_too_large(envelope):
        raise HubError("size_exceeded")
    return header


def _last_seq(connection: Connection, request_id: UUID) -> int:
    last = connection.execute(
        "SELECT COALESCE(max(seq), 0) FROM hub.device_response WHERE request_id = %s", (request_id,)
    ).fetchone()
    return int(cast(tuple[int], last)[0])


def post_picture(
    connection: Connection,
    device_id: UUID,
    request_id: UUID,
    envelope: dict[str, Any],
    now: datetime,
    *,
    root_key: bytes = b"",
) -> bool:
    """`POST /v1/device/requests/{id}/picture` (module docstring): True when the picture was stored now (False for one
    not newer than the stored picture)."""
    row = _addressed(connection, device_id, request_id, root_key)
    if row.kind not in PICTURE_KINDS or row.follows:
        raise HubError("forbidden")
    header = _response_header(connection, row, device_id, envelope)
    frame = cast(int, header["seq"])
    if header["final"] is not False or frame > MAX_FRAMES:
        raise HubError("header_invalid")
    if not row.active(now):
        raise HubError("forbidden")
    stored = connection.execute(
        "INSERT INTO hub.request_picture (request_id, frame, after_seq, envelope, received_at)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (request_id) DO UPDATE SET frame = EXCLUDED.frame,"
        " after_seq = EXCLUDED.after_seq, envelope = EXCLUDED.envelope, received_at = EXCLUDED.received_at"
        " WHERE hub.request_picture.frame < EXCLUDED.frame RETURNING 1",
        (row.id, frame, _last_seq(connection, row.id), canonical(envelope).decode("ascii"), now),
    ).fetchone()
    return stored is not None


def asked_write(
    connection: Connection,
    device_id: UUID,
    request_id: UUID,
    now: datetime,
    *,
    kinds: Collection[str],
    root_key: bytes = b"",
) -> RequestRow:
    """The active request of one of `kinds` the central executor asks about before it writes, locked, so no answer of
    the request and no second question runs beside it (`agent_hub.release.review.ask`,
    `agent_hub.personacts.store.ask`)."""
    row = _addressed(connection, device_id, request_id, root_key)
    if row.kind not in kinds or not row.active(now):
        raise HubError("forbidden")
    return row


def add_response(
    connection: Connection,
    device_id: UUID,
    request_id: UUID,
    envelope: dict[str, Any],
    now: datetime,
    *,
    root_key: bytes = b"",
    settle: Callable[[RequestRow, bool], None] | None = None,
) -> Responded:
    """`POST /v1/device/requests/{id}/responses` (module docstring). `settle` is called with the request and whether the
    response is final once a new response is admitted, before it is stored and before any audit row."""
    row = _addressed(connection, device_id, request_id, root_key)
    header = _response_header(connection, row, device_id, envelope)
    seq = cast(int, header["seq"])
    text = canonical(envelope).decode("ascii")
    stored = connection.execute(
        "SELECT envelope FROM hub.device_response WHERE request_id = %s AND seq = %s", (row.id, seq)
    ).fetchone()
    expected = _last_seq(connection, row.id) + 1
    if stored is not None and stored[0] == text:
        return Responded(user_id=row.user_id, seq=seq, stored=False)
    if not row.active(now):
        raise HubError("forbidden")
    if seq != expected:
        raise HubError("seq_conflict", detail={"expected_seq": expected})
    if seq > MAX_RESPONSES:
        raise HubError("size_exceeded")
    if settle is not None:
        settle(row, bool(header["final"]))
    connection.execute(
        "INSERT INTO hub.device_response (request_id, seq, envelope, created_at) VALUES (%s, %s, %s, %s)",
        (row.id, seq, text, now),
    )
    # a picture lives only until the response after its own `verify` response (module docstring)
    connection.execute("DELETE FROM hub.request_picture WHERE request_id = %s AND after_seq + 1 < %s", (row.id, seq))
    actor = Actor("device", device_id)
    if row.state == PENDING:
        _set_state(connection, row, DELIVERED, now=now, actor=actor)
    if header["final"]:
        end_chain(connection, row.root, ANSWERED, now=now, actor=actor)
    return Responded(user_id=row.user_id, seq=seq, stored=True)


_ORG_REQUESTS = (
    "SELECT r.id, r.org_id, EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = r.org_id"
    " AND m.principal_id = r.user_id AND m.removed_seq IS NULL AND m.role = 'admin')"
    " FROM hub.device_request r WHERE r.id = ANY(%s::uuid[]) AND r.org_id IS NOT NULL"
)
"""`request_org` and the right `org:admin` of the sender there, of many requests (`active_for_device`)."""


_MAY_ASK = (
    "(envelope::jsonb #>> '{header,user}' = user_id::text OR EXISTS (SELECT 1 FROM hub.agent a"
    " WHERE a.id = (device_request.envelope::jsonb #>> '{header,user}')::uuid AND a.state = 'active'))"
)
"""`active_senders` for the sender of the row itself, so the device state needs no round trip of its own for it."""


def active_read(device_id: UUID, now: datetime) -> Read:
    """The read of the requests of `active_for_device`, each with whether its sender may still ask (`_MAY_ASK`)."""
    return Read(
        f"SELECT {_COLUMNS}, {_MAY_ASK} FROM hub.device_request"
        " WHERE device_id = %s AND state IN ('pending', 'delivered')"
        " AND expires_at > %s ORDER BY created_at, id",
        (device_id, now),
    )


def active_for_device(
    connection: Connection, device_id: UUID, now: datetime, root_key: bytes = b""
) -> list[dict[str, str]]:
    """The active requests addressed to the device (oldest first) that it still serves: `serves` for all of them at
    once (ADR-1191: one to six statements per request before), read in the device state's repeatable-read snapshot."""
    rows = [_row(record[:-1]) for record in kept.rows(connection, active_read(device_id, now)) if record[-1]]
    if not rows:
        return []
    named = [row.id for row in rows if row.kind in ORG_KINDS]
    # request -> (organization, its sender is an active admin of it), only for those that name an organization
    orgs = {found[0]: (found[1], found[2]) for found in connection.execute(_ORG_REQUESTS, (named,))} if named else {}
    held = (
        org_owners_held(connection, device_id, {org for org, _admin in orgs.values()}, root_key)[1] if orgs else set()
    )
    users = eligible_users(connection, device_id)

    def served(row: RequestRow) -> bool:
        if row.id in orgs:
            org, admin = orgs[row.id]
            return bool(admin) and org in held
        return row.user_id in users

    return [{"request_id": str(row.id)} for row in rows if served(row)]


def authorizes_write(
    connection: Connection, device_id: UUID, owner_id: UUID, *, request_id: UUID, kind: str, now: datetime
) -> bool:
    """A device may write the owner's credential of `kind` only while answering an active request of the owner
    addressed to it whose kind produces that credential (`CREDENTIAL_KINDS`); for a `telegram.link` only while the
    device is still the device of the newest main session with a device of the owner's hosted orchestrator
    (`hosted.newest_main_device`, as `_telegram_slot` checks it at the request) - the device only, not the session, so a
    device the orchestrator moved away from writes nothing more.

    A request authorizes exactly one owner (`_owner_of`): a request of `ORG_SUBSCRIPTION_KINDS` that names an
    organization writes only that organization's record, while its sender is still an active admin of it - never the
    sender's own record, also for a device that holds both keys; any other request writes only its sender's own.

    A request an agent signed authorizes nothing once the agent is revoked (`active_senders`, ADR-4880), also when the
    device fetched it before and its row is still open: a session's end or a recovery leaves the row to the job
    `requests.expire`, and a request stored at the moment of the revocation is open as well."""
    row = load(connection, request_id)
    return (
        row is not None
        and _owner_of(connection, row, owner_id)
        and row.device_id == device_id
        and row.active(now)
        and kind in CREDENTIAL_KINDS.get(row.kind, frozenset())
        and (row.kind != TELEGRAM_LINK or hosted.newest_main_device(connection, owner_id) == device_id)
        and row.sender in active_senders(connection, [row])
    )
