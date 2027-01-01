"""Routes of the delegated agent access (11-agent-access.md section 4, ADR-056).

- `POST /v1/agent-pairings` (anon): the agent registers its public keys with a proof of possession.
- `GET /v1/agent-pairings/{id}` (anon): public keys and state while open or confirmed (the browser's fingerprint
  check), else `404 pairing_unknown`; signed by a user (browser session or agent) also `gen`, the generation the
  user's certificate of this pairing must name (`store.next_gen`, ADR-082 section 9.1).
- `POST /v1/me/agents` (browser session; agent of an account without a passkey): the user confirms with the session
  of the pairing-tagged login (the passkey gesture). The new agent joins the user's other orchestrators; none of them
  is revoked (ADR-432, `store.confirm`). The agent of an account without a passkey (an account of an agent alone,
  KOR-62) confirms another agent, with no gesture; so does an own-identity agent with full access, with its own key
  (ADR-5003: the new agent ends with it). An agent that still holds the identity of a person with a passkey gets
  `403 forbidden`. With `claim` an own-identity agent also activates the agent it confirms: the standby agent behind a
  recovery code it drew (ADR-5003 section 8). The new form
  (ADR-082 section 2) carries `gen`, `cert`, `user_ct`, `batches` and `cred_wraps` instead of `bundle_ct`; the
  confirmation and every batch are stored in one transaction (`agents.identity.apply_batches`) and
  the log frames are published after the commit. The old form (`bundle_ct`) is `409 client_outdated` for a browser.
- `POST /v1/agent/identity` (agent key, `active`): an agent that still holds its user's identity converts itself
  (ADR-082 section 5) with `{gen, cert, user_ct, batches, cred_wraps}`; one transaction, audit `agent.identity`.
- `POST /v1/agent-accounts` (anon): an account of an agent alone through an invitation (`agents/accounts.py`).
- `GET /v1/me/agents`, `DELETE /v1/me/agents/{id}`, `DELETE /v1/me/agents` (user: browser session or agent): list
  (with `state`, `before` or `limit` one page and the total, `agents/listing.py`), revoke one, revoke all.
  Account-changing actions of an agent notify the user (`agents/notify.py`).
- `PUT /v1/me/agents/{id}/renewal` (user): the renewal of an agent's full access, signed by the user's identity in an
  open client without a question (`agents/renewal.py`, ADR-4880).
- `POST /v1/agent/claim` (agent key, `confirmed`): the agent proves the claim from the loopback (or from the
  handover of a remote pairing) and gets its keys.
- `GET /v1/agent/handover` (agent key, `confirmed`): the handover of a confirmed remote pairing, sealed to the agent
  by the confirming browser (ADR-067); the confirmation of a remote pairing notifies every client of the user
  (`agent_paired_remote`).
- `GET /v1/agent/me` (agent key, `active`): the agent's own row with the sealed identity, or with the sealed user
  anchor of an own-identity agent (`store.me`: `identity`, `gen`, `migrate`, `migrate_gen`).

The main orchestrator on platform hardware (ADR-082 section 6, `agents/orchestrator.py`):

- `POST /v1/sessions/{session}/orchestrator` (the task owner's browser session or agent with full access, ADR-5003):
  the request; `GET` the same path (the task owner's browser session or agent with full access, not the agent of a
  session): the session's device, `available`/`reason` and the pairing with `device_sig`.
- `POST /v1/device/orchestrator-pairings` (device of the session): the keys the session drew, with `device_sig`.
- `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover` (the same two): the handover sealed to the session's
  key with the signature `sig` of who confirmed the pairing.
- `GET /v1/device/sessions/{session}/orchestrator` (device of the session): the owner, whether keys are requested
  and the pairing with the stored handover.
The device is hinted (`session.orchestrator {session_id}`) after the request and after the handover.

- `GET /v1/me/orchestrator` (user: browser session or agent): the user's one hosted orchestrator (ADR-320, ADR-763,
  `agents/hosted.py`) with its task, newest main session and that session's orchestrator agent, or null while the
  user has none; the same entry in the list of the clients of ADR-432 section 7 while its task is not closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, cast
from uuid import UUID

import psycopg
from fastapi import Request
from pydantic import Field, StrictInt, StringConstraints

from agent_hub.agents import accounts, fullaccess, hosted, listing, orchestrator, renewal, steps, store
from agent_hub.agents.identity import Batch, apply_batches
from agent_hub.agents.notify import account_change, remote_notice
from agent_hub.agents.revocation import revoke_agents
from agent_hub.auth.fields import B64u16Id, B64u32, BundleCt, Empty, Strict, Uuid7, decode
from agent_hub.auth.keys import Principal
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.pipeline import source_address
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.orgs import logs
from agent_hub.orgs.append import AppendResult
from agent_hub.orgs.routes import publish_append
from agent_hub.stream.publish import hint
from agent_hub.workgroups.routes import path_id

Connection = psycopg.Connection[Any]
router = HubRouter()

B64u64Sig = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{85}[AQgw]$")]
Time = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
    ),
]


class PublicKeys(Strict):
    kem: B64u32
    sig: B64u32


class PairingCreate(Strict):
    pairing_id: Uuid7
    pub: PublicKeys
    pop: B64u64Sig
    remote: bool = False


class LogBatch(Strict):
    """One append batch of a confirmation or conversion (the body of `POST /v1/orgs/{org}/log` plus its org)."""

    org: Uuid7
    expected_seq: StrictInt = Field(ge=0)
    entries: list[dict[str, Any]] = Field(min_length=1, max_length=1000)
    wraps: list[dict[str, Any]] = Field(max_length=10000)


class OwnForm(Strict):
    """The parts of the new form (ADR-082 section 2)."""

    gen: StrictInt = Field(ge=1, le=2**31 - 1)
    cert: B64u64Sig
    user_ct: BundleCt
    batches: list[LogBatch] = Field(max_length=1000)
    cred_wraps: list[dict[str, Any]] = Field(max_length=1000)


class AgentConfirm(Strict):
    pairing_id: Uuid7
    label_ct: BundleCt
    claim_hash: B64u32
    handover_ct: BundleCt | None = None
    bundle_ct: BundleCt | None = None
    gen: StrictInt | None = Field(default=None, ge=1, le=2**31 - 1)
    cert: B64u64Sig | None = None
    user_ct: BundleCt | None = None
    batches: list[LogBatch] | None = Field(default=None, max_length=1000)
    cred_wraps: list[dict[str, Any]] | None = Field(default=None, max_length=1000)
    claim: B64u32 | None = None
    """The claim of an agent whose keys the confirming agent derived from a recovery code it drew (ADR-5003 section 8,
    `agent_platform.standby`): the new agent is active at once, as nobody runs it until the code is used."""

    def own_form(self) -> OwnForm | None:
        """The new form, None for the old one; `400 request_invalid` unless exactly one form is complete."""
        if self.bundle_ct is not None:
            if (self.gen, self.cert, self.user_ct, self.batches, self.cred_wraps) == (None,) * 5:
                return None
        elif self.gen is not None and self.cert is not None and self.user_ct is not None and self.batches is not None:
            return OwnForm(
                gen=self.gen,
                cert=self.cert,
                user_ct=self.user_ct,
                batches=self.batches,
                cred_wraps=self.cred_wraps or [],
            )
        raise HubError("request_invalid", detail={"pointers": ["/bundle_ct"]})


class IdentityConvert(OwnForm):
    """Body of `POST /v1/agent/identity`."""


class AgentRenewal(Strict):
    """Body of `PUT /v1/me/agents/{agent_id}/renewal`."""

    fresh_until: Time
    issued_at: Time
    sig: B64u64Sig


class AgentClaim(Strict):
    claim: B64u32


class OrchestratorPairing(Strict):
    """Body of `POST /v1/device/orchestrator-pairings`."""

    session_id: Uuid7
    pairing_id: Uuid7
    pub: PublicKeys
    pop: B64u64Sig
    fp: B64u16Id
    device_sig: B64u64Sig


class OrchestratorHandover(Strict):
    """Body of `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover`."""

    ct: BundleCt
    sig: B64u64Sig


def _uuid(text: str) -> UUID:
    value = UUID(text) if len(text) == 36 else None
    if value is None or str(value) != text or value.version != 7:
        raise HubError("not_found")
    return value


def _session_user(principal: Principal) -> UUID:
    """The user of a browser session or of an active agent (both may manage the user's agents, ADR-056 §4)."""
    if principal.kind not in ("session", "agent") or principal.principal_id is None or principal.key_id is None:
        raise HubError("forbidden")
    return principal.principal_id


def _agent_id(principal: Principal) -> UUID:
    agent = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    if not isinstance(agent, UUID):
        raise HubError("forbidden")
    return agent


def _create(context: HubContext, body: PairingCreate, source: str) -> dict[str, Any]:
    now = context.clock()
    with transaction(context.pool) as connection:
        pairing = store.create_pairing(
            connection,
            UUID(body.pairing_id),
            kem=body.pub.kem,
            sig=body.pub.sig,
            pop=body.pop,
            source=source,
            now=now,
            remote=body.remote,
        )
    answer = store.pairing_json(pairing, now)
    return {"pairing_id": answer["pairing_id"], "expires_at": answer["expires_at"], **store.remote_json(pairing)}


@router.post("/v1/agent-pairings", auth="anon", right="anon")
async def create_pairing(body: PairingCreate, request: Request, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_create, context, body, source_address(request.scope))


def _get(context: HubContext, pairing_id: str, principal: Principal) -> dict[str, Any]:
    try:
        key = _uuid(pairing_id)
    except HubError:
        raise HubError("pairing_unknown") from None
    with context.pool.connection() as connection:
        now = context.clock()
        pairing = store.visible_pairing(connection, key, now)
        answer = store.pairing_json(pairing, now)
        if principal.kind in ("session", "agent") and principal.principal_id is not None:
            # the generation the user's certificate must name (ADR-082 section 9.1)
            answer["gen"] = store.next_gen(connection, principal.principal_id)
    return answer


@router.get("/v1/agent-pairings/{pairing_id}", auth="anon", right="anon")
async def get_pairing(pairing_id: str, principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_get, context, pairing_id, principal)


def _sealed(text: str, pointer: str) -> bytes:
    """A sealed value of at least `store.MIN_SEALED_BYTES` (an HPKE seal is never shorter; the general `bundle_ct`
    form of the contract allows 28 bytes, the table refuses fewer than 48)."""
    raw = decode(text)
    if len(raw) < store.MIN_SEALED_BYTES:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return raw


def _own(form: OwnForm) -> store.OwnIdentity:
    return store.OwnIdentity(gen=form.gen, cert=decode(form.cert), user_ct=_sealed(form.user_ct, "/user_ct"))


def _batches(form: OwnForm) -> list[Batch]:
    return [Batch(UUID(item.org), item.expected_seq, item.entries, item.wraps) for item in form.batches]


def _confirm(context: HubContext, principal: Principal, body: AgentConfirm) -> dict[str, Any]:
    if principal.kind not in ("session", "agent") or principal.principal_id is None or principal.key_id is None:
        raise HubError("forbidden")
    # an own-identity agent holds no identity of its user (ADR-082 section 7): one with full access confirms with its
    # own key, and the new agent ends with it (ADR-5003)
    confirming = _agent_id(principal) if principal.attributes.get("own_identity") is True else None
    user = principal.principal_id
    form = body.own_form()
    if body.claim is not None and (confirming is None or body.handover_ct is not None):
        # only an agent claims for the standby agent it confirms with its own key, never for a pairing of elsewhere
        raise HubError("request_invalid", detail={"pointers": ["/claim"]})
    confirmation = store.Confirmation(
        pairing_id=UUID(body.pairing_id),
        bundle_ct=None if body.bundle_ct is None else _sealed(body.bundle_ct, "/bundle_ct"),
        label_ct=_sealed(body.label_ct, "/label_ct"),
        claim_hash=decode(body.claim_hash),
        handover_ct=None if body.handover_ct is None else _sealed(body.handover_ct, "/handover_ct"),
        own=None if form is None else _own(form),
    )
    now = context.clock()
    appended: list[AppendResult] = []
    notices: list[Notification] = []
    with transaction(context.pool) as connection:
        if principal.kind == "agent":
            # also the agent of an account without a passkey, which confirms with the identity it holds: revoked
            # meanwhile, it confirms nobody.
            # the rows of the organizations, then the audit lock and the agent's row (`agents.fullaccess`, Locks)
            store.lock_user(connection, user)
            for batch in sorted(form.batches if form else [], key=lambda item: item.org):
                logs.org_row(connection, UUID(batch.org), lock=True)
            fullaccess.require_active_full(connection, principal)
        confirmed = store.confirm(
            connection,
            user,
            principal.key_id,
            confirmation,
            now,
            by_agent=principal.kind == "agent",
            confirming=confirming,
        )
        if confirmed.changed and form is not None and confirmation.own is not None:
            appended = apply_batches(
                connection,
                user=user,
                agent_id=confirmation.pairing_id,
                own=confirmation.own,
                pub=confirmed.pub,
                batches=_batches(form),
                cred_wraps=form.cred_wraps,
                now=now,
                root_key=context.config.platform_root_key,
                confirming=confirming,
            )
        if (
            confirmed.changed
            and body.claim is not None
            and store.claim(connection, confirmation.pairing_id, decode(body.claim), now) is None
        ):
            raise HubError("claim_invalid")
        changed_remote = confirmed.changed and confirmed.remote
        if confirmed.changed and principal.kind == "agent" and not (confirming is None and confirmed.remote):
            # the proof of this step is the agent's signature on the new agent's certificate beside its request
            notices = steps.taken(connection, principal, "agent_confirm", confirmation.pairing_id, now)
        elif changed_remote and principal.kind == "agent":
            # the agent of an account without a passkey confirmed its successor (KOR-62): the notice names it
            notices = account_change(connection, user, "agent_paired_remote", now, target=confirmation.pairing_id)
        elif changed_remote:
            notices = remote_notice(connection, user, now, confirmation.pairing_id)
    publish_rows(notices, context.pool)
    for result in appended:
        publish_append(result, context.pool)
    return {"agent_id": str(confirmation.pairing_id)}


@router.post("/v1/me/agents", auth="browser", right="user", max_body=EVENT_BATCH_BYTES)
async def confirm_agent(body: AgentConfirm, principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_confirm, context, principal, body)


def _list(
    context: HubContext, principal: Principal, state: str | None, window: paging.Window | None, asked: views.View
) -> dict[str, Any]:
    user, now = _session_user(principal), context.clock()
    with context.pool.connection() as connection:
        if window is None:
            return {"agents": store.list_agents(connection, user, now)}
        return listing.page_agents(connection, user, now, state=state, window=window, asked=asked)


@router.get("/v1/me/agents", auth="browser", right="user", read_resource="me.agents")
async def list_agents(
    principal: CurrentPrincipal,
    context: Context,
    *,
    state: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """Without a parameter every agent of the user; with any of them one page and the total (`listing`)."""
    asked = views.view(sort)
    if state is not None and state not in listing.STATES:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    paged = asked.named or state is not None or before is not None or limit is not None
    asked = asked.bound_to(state=state)
    window = paging.page(before, limit, asked.key(UUID)) if paged else None
    return await asyncio.to_thread(_list, context, principal, state, window, asked)


def _revoke(context: HubContext, principal: Principal, agent_id: str) -> dict[str, Any]:
    revoke_agents(context, _session_user(principal), _uuid(agent_id), principal)
    return {}


def _revoke_all(context: HubContext, principal: Principal) -> dict[str, Any]:
    return {"revoked": len(revoke_agents(context, _session_user(principal), None, principal))}


def _hosted(context: HubContext, principal: Principal) -> dict[str, Any]:
    user = _session_user(principal)
    with context.pool.connection() as connection:
        return hosted.view(connection, user, context.clock())


@router.get("/v1/me/orchestrator", auth="browser", right="user", read_resource="me.orchestrator")
async def hosted_orchestrator(principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_hosted, context, principal)


@router.delete("/v1/me/agents", auth="browser", right="user")
async def revoke_all_agents(principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_revoke_all, context, principal)


@router.delete("/v1/me/agents/{agent_id}", auth="browser", right="user")
async def revoke_agent(agent_id: str, principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_revoke, context, principal, agent_id)


def _renew(context: HubContext, principal: Principal, agent_id: str, body: AgentRenewal) -> dict[str, Any]:
    user, key = _session_user(principal), _uuid(agent_id)
    with transaction(context.pool) as connection:
        renewal.renew(connection, user, key, body.model_dump(), context.clock())
    return {}


@router.put("/v1/me/agents/{agent_id}/renewal", auth="browser", right="user")
async def renew_agent(
    agent_id: str, body: AgentRenewal, principal: CurrentPrincipal, context: Context
) -> dict[str, Any]:
    return await asyncio.to_thread(_renew, context, principal, agent_id, body)


def _claim(context: HubContext, principal: Principal, body: AgentClaim) -> dict[str, Any]:
    agent_id = _agent_id(principal)
    with transaction(context.pool) as connection:
        answer = store.claim(connection, agent_id, decode(body.claim), context.clock())
    if answer is None:
        raise HubError("claim_invalid")
    return answer


@router.post("/v1/agent/claim", auth="agent", right="agent:confirmed")
async def claim(body: AgentClaim, principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_claim, context, principal, body)


def _me(context: HubContext, principal: Principal) -> dict[str, Any]:
    agent_id = _agent_id(principal)
    with context.pool.connection() as connection:
        return store.me(connection, agent_id)


@router.get("/v1/agent/me", auth="agent", right="agent", read_resource="agent.me")
async def agent_me(principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_me, context, principal)


def _handover(context: HubContext, principal: Principal) -> dict[str, Any]:
    agent_id = _agent_id(principal)
    with context.pool.connection() as connection:
        return store.handover(connection, agent_id, context.clock())


@router.get("/v1/agent/handover", auth="agent", right="agent:confirmed", read_resource="agent.handover")
async def agent_handover(principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_handover, context, principal)


def _convert(context: HubContext, principal: Principal, body: IdentityConvert) -> dict[str, Any]:
    agent_id = _agent_id(principal)
    user = cast(UUID, principal.principal_id)  # an agent principal always has its user
    own = _own(body)
    now = context.clock()
    appended: list[AppendResult] = []
    with transaction(context.pool) as connection:
        converted = store.convert(connection, agent_id, user, own, now)
        if converted.changed:
            appended = apply_batches(
                connection,
                user=user,
                agent_id=agent_id,
                own=own,
                pub=converted.pub,
                batches=_batches(body),
                cred_wraps=body.cred_wraps,
                now=now,
                root_key=context.config.platform_root_key,
            )
    for result in appended:
        publish_append(result, context.pool)
    return {"agent_id": str(agent_id), "gen": own.gen}


@router.post("/v1/agent/identity", auth="agent", right="agent", max_body=EVENT_BATCH_BYTES)
async def convert_identity(body: IdentityConvert, principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_convert, context, principal, body)


@router.post("/v1/agent-accounts", auth="anon", right="anon")
async def create_account(body: accounts.AgentAccountCreate, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(accounts.create, context, body)


def _person(connection: Connection, principal: Principal) -> bool:
    """Whether the caller may make a session the main orchestrator like the person: the person's browser session, or
    the person's agent with full access (ADR-5003). The agent of an account without a passkey holds the account's
    identity and signs with it as the browser does; one that holds a copy of the identity of a person with a passkey
    converts itself first. The agent of a session is refused (`orchestrator.request`)."""
    own = principal.kind != "agent" or principal.attributes.get("own_identity") is True
    if not own and principal.principal_id is not None:
        own = not store.has_passkey(connection, principal.principal_id)
    return own and store.full_access(connection, principal)


def _step(  # noqa: PLR0917 - who takes which step on what
    connection: Connection, principal: Principal, act: str, target: object, now: datetime, notices: list[Notification]
) -> Callable[[], None] | None:
    """The agent's step on `target`, taken inside the act (`agents.steps.taken`); None for the person's session."""
    if principal.kind != "agent":
        return None
    return lambda: notices.extend(steps.taken(connection, principal, act, target, now))


def _hint(device: UUID | None, session_id: str) -> None:
    if device is not None:
        hint(device, orchestrator.HINT, {"session_id": session_id})


def _request(context: HubContext, principal: Principal, session_id: UUID) -> dict[str, Any]:
    user, now = _session_user(principal), context.clock()
    notices: list[Notification] = []
    with transaction(context.pool) as connection:
        answer, device = orchestrator.request(
            connection,
            user,
            session_id,
            now,
            person=_person(connection, principal),
            step=_step(connection, principal, "session_orchestrator", session_id, now, notices),
        )
    publish_rows(notices, context.pool)
    _hint(device, answer["session_id"])
    return answer


@router.post("/v1/sessions/{session}/orchestrator", auth="browser", right="owner")
async def request_orchestrator(
    _body: Empty, session: str, principal: CurrentPrincipal, context: Context
) -> dict[str, Any]:
    return await asyncio.to_thread(_request, context, principal, path_id(session))


def _view(context: HubContext, principal: Principal, session_id: UUID) -> dict[str, Any]:
    """The read of the person: their browser session, and their agent with full access as they themselves
    (`store.full_access`: a local agent or the hosted orchestrator); the agent of a session is refused."""
    user = _session_user(principal)
    with context.pool.connection() as connection:
        person = store.full_access(connection, principal)
        return orchestrator.view(connection, user, session_id, context.clock(), person=person)


@router.get("/v1/sessions/{session}/orchestrator", auth="browser", right="owner", read_resource="session.orchestrator")
async def get_orchestrator(session: str, principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_view, context, principal, path_id(session))


def _register(context: HubContext, device: UUID, body: OrchestratorPairing) -> dict[str, Any]:
    registration = orchestrator.Registration(
        session_id=UUID(body.session_id),
        pairing_id=UUID(body.pairing_id),
        kem=decode(body.pub.kem),
        sig=decode(body.pub.sig),
        pop=body.pop,
        fp=body.fp,
        device_sig=body.device_sig,
    )
    with transaction(context.pool) as connection:
        return orchestrator.register(connection, device, registration, context.clock())


@router.post("/v1/device/orchestrator-pairings", auth="device", right="device:session")
async def register_orchestrator(body: OrchestratorPairing, principal: ActiveDevice, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_register, context, device_id(principal), body)


def _device_view(context: HubContext, device: UUID, session_id: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return orchestrator.device_view(connection, device, session_id, context.clock())


@router.get(
    "/v1/device/sessions/{session}/orchestrator",
    auth="device",
    right="device:session",
    read_resource="device.orchestrator",
)
async def device_orchestrator(session: str, principal: ActiveDevice, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(_device_view, context, device_id(principal), path_id(session))


def _store_handover(
    context: HubContext, principal: Principal, pairing_id: str, body: OrchestratorHandover
) -> dict[str, Any]:
    user, now = _session_user(principal), context.clock()
    notices: list[Notification] = []
    try:
        key = _uuid(pairing_id)
    except HubError:
        raise HubError("pairing_unknown") from None
    ct = _sealed(body.ct, "/ct")
    with transaction(context.pool) as connection:
        person = _person(connection, principal)
        if person and principal.kind == "agent":
            # the audit lock and the agent's row before the pairing's (`agents.fullaccess`, Locks)
            fullaccess.require_active_full(connection, principal)
        answer, device = orchestrator.store_handover(
            connection,
            user,
            key,
            ct=ct,
            sig=body.sig,
            now=now,
            person=person,
            step=_step(connection, principal, "orchestrator_handover", key, now, notices),
        )
    publish_rows(notices, context.pool)
    _hint(device, answer["session_id"])
    return answer


@router.post("/v1/agent-pairings/{pairing_id}/orchestrator-handover", auth="browser", right="owner")
async def orchestrator_handover(
    pairing_id: str, body: OrchestratorHandover, principal: CurrentPrincipal, context: Context
) -> dict[str, Any]:
    return await asyncio.to_thread(_store_handover, context, principal, pairing_id, body)
