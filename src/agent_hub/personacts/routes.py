"""Routes of the acts of a person on GitHub (ADR-3726):

- `GET /v1/orgs/{org}/person-acts?repo=&number=&conditions=` (`org:member`): `store.of_page`, what the caller may do on
  the pull request with their own account, what each act passes over, and the newest acts, with `conditions` each with
  the first so many it passed over and their number.
- `GET /v1/orgs/{org}/person-acts/{act}` (`org:member`): `store.of_act`, one act of the caller and what came of it;
  `404` for anybody else's.
- `POST /v1/orgs/{org}/person-acts` (`org:member`): `store.create`. The person's browser sends the request it sealed,
  and so do the person's local agent and the hosted orchestrator, signed by the agent (ADR-4749,
  `agents.scope.SELF_SIGNED`); the person is told of it after the commit. One of them that sends no request asks for
  the act instead: the person confirms exactly it, and the request comes from that confirmation
  (`stepconfirm.gate.envelope_of`). An agent with neither is refused `403 forbidden` `human_only`, a session always.
- `POST /v1/orgs/{org}/person-pulls` (`org:member`): `outside.name`, a pull request of a repository the hub does not
  keep, which the hub then reads in the background; it answers the page of `GET`, with the same `conditions`.
- `POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release` (`org:member`): `rules.release`, the release of a
  pull request that changes rules documents by an admin of the organization its repository belongs to, or by an admin of
  the repository on GitHub (ADR-4767). The person's agents pass it on for the person whose they are; a session is
  refused `403 mode_needs_instruction`. After the commit the hub decides the repository's waiting pull requests again.
- `PUT /v1/me/github-account` (`user`): `rights.name`, the account of the caller's own sealed record, which the browser
  and the person's agents open. It takes the person's row first, as an order and an approval do (`rights`, "Held"), so
  no name comes between what they read.
- `POST /v1/device/requests/{id}/person-act` (`device_addressed`): `store.ask`, by a central executor before its write;
  with `permitted` `store.stands`, its question directly before the write whether that permission still stands.
- `POST /v1/device/requests/{id}/github-account` (`device_addressed`): `rights.prove`, by a central executor that asked
  GitHub whose token the person's own record holds, for a `credential.check` of the kind `github` or before the write
  of a `github.person_act` (`store.PROVES`). It writes that account with the record and its audit row in one commit, and
  refuses a record that is not the person's present one; the job `personacts.pulls` reads what the person named lately
  with it.

A release of DFXswiss/agent is approved with `POST /v1/workgroups/{wg}/release-approvals` instead (`release`). No route
waits for GitHub: each reads and writes the hub's own tables only (ADR-1191).
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query, Request

from agent_hub.agents.notify import agent_act
from agent_hub.audit.chain import append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.keys import Principal
from agent_hub.automerge import asked, hubdecide
from agent_hub.central import store as central
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.db import snapshot
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.http.writelog import guard_row
from agent_hub.modes.choice import session_agent, session_of_agent
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.orgs import rights as org_rights
from agent_hub.personacts import outside, rights, rules, store
from agent_hub.personacts.models import (
    COMMON,
    CONDITIONS_MAX,
    AccountBody,
    AskBody,
    PersonActBody,
    ProofBody,
    PullBody,
    RulesReleaseBody,
)
from agent_hub.pulls import frames
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
from agent_hub.release import gate as release_gate
from agent_hub.requests import store as device_requests
from agent_hub.stepconfirm import gate
from agent_hub.stream.publish import hint
from agent_hub.workflowruns.routes import switches
from agent_hub.workgroups.routes import path_id

router = HubRouter()
ACTS = "/v1/orgs/{org}/person-acts"
PULLS = "/v1/orgs/{org}/person-pulls"
ACCOUNT = "/v1/me/github-account"
ACT = "/v1/orgs/{org}/person-acts/{act}"
ASK = "/v1/device/requests/{id}/person-act"
PROVE = "/v1/device/requests/{id}/github-account"
RULES = "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release"
Repo = Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")]
Number = Annotated[int, Query(ge=1, le=2_147_483_647)]
Conditions = Annotated[int | None, Query(ge=1, le=CONDITIONS_MAX)]
"""How many of the conditions it passed over each of the newest acts holds, all of them without it."""


def _scope(context: HubContext, user: UUID, org: UUID) -> store.Scope:
    return store.Scope(user, org, context.clock(), switches(context.config.features))


def _page(context: HubContext, scope: store.Scope, repo: str, number: int, conditions: int | None) -> dict[str, Any]:
    return snapshot.read(context.pool, lambda connection: store.of_page(connection, scope, repo, number, conditions))


@router.get(ACTS, auth="browser", right="org:member", read_resource="org.person_acts")
async def get_person_acts(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    repo: Repo,
    number: Number,
    *,
    conditions: Conditions = None,
) -> dict[str, Any]:
    scope = _scope(context, cast(UUID, principal.principal_id), path_id(org))
    return await asyncio.to_thread(_page, context, scope, repo.lower(), number, conditions)


def _act(context: HubContext, user: UUID, org: UUID, act: UUID) -> dict[str, Any]:
    scope = _scope(context, user, org)
    return snapshot.read(context.pool, lambda connection: store.of_act(connection, scope, act))


@router.get(ACT, auth="browser", right="org:member", read_resource="org.person_act")
async def get_person_act(context: Context, principal: CurrentPrincipal, org: str, act: str) -> dict[str, Any]:
    return await asyncio.to_thread(_act, context, cast(UUID, principal.principal_id), path_id(org), path_id(act))


def _sealed(
    connection: Any, principal: Principal, body: PersonActBody, used: UUID | None
) -> tuple[dict[str, Any], store.Signer | None]:
    """The sealed request and the agent that signed it, None for the person: the browser's request, the agent's own
    (`agents.scope.SELF_SIGNED`), or that of the confirmation an agent used."""
    if principal.kind != "agent":
        if body.request is None:
            raise HubError("request_invalid", detail={"pointers": ["/request"]})
        return body.request, None
    if session_agent(connection, principal):
        raise HubError("mode_needs_instruction")
    if body.request is not None:
        own = principal.attributes.get("own_identity") is True
        return body.request, store.Signer(cast(UUID, principal.attributes["agent_id"]), own_key=own)
    found = gate.envelope_of(connection, cast(UUID, principal.principal_id), used)
    if found is None:
        raise HubError("forbidden", detail={"reason": "human_only"})
    return found, None


def _create(
    context: HubContext, principal: Principal, org: UUID, body: PersonActBody, used: UUID | None
) -> dict[str, Any]:
    fields = body.model_dump(exclude=(set(COMMON) | {"node_id"}) - {"act"})
    wanted = store.Asked(**{**fields, "repo": body.repo.lower()})
    person, notices = cast(UUID, principal.principal_id), list[Notification]()
    scope = _scope(context, person, org)
    with context.pool.connection() as connection, connection.transaction():
        org_rights.require(connection, person, org_rights.ORG_MEMBER, org_id=org)
        envelope, signer = _sealed(connection, principal, body, used)
        made, request = store.create(
            connection,
            scope,
            wanted,
            body.passed_over,
            envelope,
            root_key=context.config.platform_root_key,
            signed=body.node_id,
            account=body.account_id,
            signer=signer,
        )
        if signer is not None:  # the person is told of it, and waits for nothing
            notices = agent_act(connection, person, signer.agent, f"github_{body.act}", made["id"], scope.now)
    hint(request.device_id, "request", {"request_id": str(request.id)})  # after the commit
    publish_rows(notices, context.pool)
    return {"act": made}


@router.post(ACTS, auth="browser", right="org:member")
async def post_person_act(
    context: Context, principal: CurrentPrincipal, org: str, body: PersonActBody, request: Request
) -> dict[str, Any]:
    used = request.scope.get(gate.USED_KEY)
    return await asyncio.to_thread(_create, context, principal, path_id(org), body, used)


def _ask_read(context: HubContext, principal: Principal, org: UUID, body: PullBody) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    scope = _scope(context, user, org)
    with context.pool.connection() as connection, connection.transaction():
        org_rights.require(connection, user, org_rights.ORG_MEMBER, org_id=org)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")
        outside.name(connection, user, org, body.repo.lower(), body.number, now=scope.now)
        return store.of_page(connection, scope, body.repo.lower(), body.number, body.conditions)


@router.post(PULLS, auth="browser", right="org:member")
async def post_person_pull(context: Context, principal: CurrentPrincipal, org: str, body: PullBody) -> dict[str, Any]:
    return await asyncio.to_thread(_ask_read, context, principal, path_id(org), body)


def _release_rules(
    context: HubContext, principal: Principal, org: UUID, ref: tuple[str, int], head: str
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    agent = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    with context.pool.connection() as connection, connection.transaction():
        org_rights.require(connection, user, org_rights.ORG_MEMBER, org_id=org, write=True)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")  # no session releases the rules documents of its own pull request
        repo_id, answer = rules.release(
            connection,
            person=user,
            org=org,
            repo=ref[0],
            number=ref[1],
            head=head,
            agent=cast("UUID | None", agent),
            session=session_of_agent(connection, principal),
            now=context.clock(),
        )
    hubdecide.again(repo=repo_id)  # after the commit: a pull request that waited for it alone is decided at once
    frames.send([org])  # and the pages show what it waits for now
    return answer


@router.post(RULES, auth="browser", right="org:member")
async def post_rules_release(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    owner: str,
    name: str,
    number: str,
    body: RulesReleaseBody,
) -> dict[str, Any]:
    if not OWNER_RE.fullmatch(owner) or not NAME_RE.fullmatch(name):
        raise HubError("not_found")
    if not NUMBER_RE.fullmatch(number) or int(number) > NUMBER_MAX:
        raise HubError("not_found")
    ref = (f"{owner}/{name}".lower(), int(number))
    return await asyncio.to_thread(_release_rules, context, principal, path_id(org), ref, body.head_sha)


def _name(context: HubContext, principal: Principal, body: AccountBody) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()
    with context.pool.connection() as connection, connection.transaction():
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")
        device_requests.lock_user(connection, user)
        named = rights.name(connection, user, body.account_id, now)
        if not named:
            unchanged()
    if named:
        asked.every()  # after the commit: whose the pull requests of this account are, in every organization
    return {}


@router.put(ACCOUNT, auth="browser", right="user")
async def put_github_account(context: Context, principal: CurrentPrincipal, body: AccountBody) -> dict[str, Any]:
    return await asyncio.to_thread(_name, context, principal, body)


def _ask(context: HubContext, device: UUID, request: UUID, body: AskBody) -> dict[str, Any]:
    now, root = context.clock(), context.config.platform_root_key
    record = None if body.record_sig is None else b64u_decode(body.record_sig, 64)
    release_gate.relying(context.config)  # `release.held` verifies the approval of a release again with it
    kept = switches(context.config.features)
    with context.pool.connection() as connection, connection.transaction():
        row = device_requests.asked_write(connection, device, request, now, kinds=(store.KIND,), root_key=root)
        if body.permitted:
            return store.stands(connection, row.id, switches=kept, now=now)  # it reads, and changes nothing
        answer = store.ask(connection, row.id, body.account_id, record, switches=kept, now=now)
    asked.every()  # after the commit: the executor may have confirmed the account (`rights.confirm`)
    return answer


@router.post(ASK, auth="device", right="device_addressed")
async def ask_person_act(context: Context, principal: ActiveDevice, id: str, body: AskBody) -> dict[str, Any]:
    return await asyncio.to_thread(_ask, context, device_id(principal), path_id(id), body)


def _prove(context: HubContext, principal: Principal, request: UUID, body: ProofBody) -> dict[str, Any]:
    """The audit row of the request is written in the transaction of the proof, so both take one durable commit."""
    now, root, device = context.clock(), context.config.platform_root_key, device_id(principal)
    audit = guard_row(
        principal,
        method="POST",
        route=PROVE,
        status=200,
        code="ok",
        path_params={"id": str(request)},
        query={},
        at=now,
    )
    with context.pool.connection() as connection, connection.transaction():
        row = device_requests.asked_write(connection, device, request, now, kinds=store.PROVES, root_key=root)
        if not central.is_executor(connection, device, root):
            raise HubError("forbidden")
        rights.prove(connection, row.user_id, body.account_id, b64u_decode(body.record_sig, 64), now)
        append_audit(connection, audit)  # last: it holds the audit lock until the commit
    asked.every()  # after the commit: the account is confirmed, and one confirmed twice counts for nobody
    return {}


@router.post(PROVE, auth="device", right="device_addressed")
async def post_github_account(context: Context, principal: ActiveDevice, id: str, body: ProofBody) -> dict[str, Any]:
    return await asyncio.to_thread(_prove, context, principal, path_id(id), body)
