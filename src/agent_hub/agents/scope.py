"""What an agent may call: everything its user may (11-agent-access.md section 6, ADR-056 section 4).

Decision of the owner (2026-11-23): an AI agent that connects with its own key may do everything a person who
connects with a passkey may do. The request pipeline therefore admits an `active` agent on **every** route a browser
session of its user is admitted to (authentication classes `browser`, `anon_or_browser` and `anon`, and requests
that match no route, which get the same `404` as a browser's), with the same rights and without any filter on
body or query; the user's own rights apply in every handler, so an agent is never more and never less than its user,
apart from the exceptions below. Equality is the default: a browser route added later is open to agents without any
change here.

The only exceptions are the WebAuthn ceremonies themselves, which cannot be performed without an authenticator, and the
pass to a sandbox's screen (ADR-106 section 3a), which belongs to the button of the person's web page; each entry of
`EXCEPTIONS` names its reason. The confirmation of a main orchestrator (`POST /v1/me/agents`) is admitted
too, and its handler decides: for an account with a passkey its essence is the person's passkey approval (concept
idea 34), so an agent gets `403 forbidden` there; the agent of an account without a passkey (an account of an agent
alone, rule E-27, KOR-62) confirms a further orchestrator itself (ADR-432: next to the user's other agents, none is
replaced). The client end of a VNC tunnel
(`GET /v1/vnc/{request}`) is admitted as well, and its handler (`agent_hub.vnc.routes`) takes the one who signed the
request, the user or the user's agent, and closes it for every other key unless it presents the person's one-time pass
to that one screen (ADR-106 sections 3a and 3b). Where the web client
needs a passkey gesture (adding a passkey), the agent tool opens the page in the user's browser. A `confirmed` agent
(paired, not yet claimed) may only claim and fetch the handover of a remote pairing (`CONFIRMED_ROUTES`, ADR-067);
agents also have their own routes (authentication class `agent`). `tests/platform/hub/agents/test_scope.py` checks
every registered route against this rule.

The agent of a session whose task has the built-in profile `orchestrator`, which only the hosted orchestrator's task
gets, at its creation, is the user's hosted orchestrator. Since the decision of 2026-12-17 (ADR-1528) it may do what its
user may, for the user and with the user's rights, like every other agent of the user: the gate admits it on every
route above, apart from `ORCHESTRATOR_EXCEPTIONS`, the steps that stay with the person (the passkey, the account's
security and the person's approvals), each with its reason. The same exceptions hold for every agent paired to a
platform session (a main orchestrator made from a session, ADR-082 section 6; `session_paired`). ADR-1528 replaces
the limit of ADR-320 section 3 (the owner's decision of 2026-12-01, writes only to capture tasks and manage
sessions). The resolver marks the agent by the
profile snapshot of the agent's own task (`agent_hub.agents.keys.resolve_agent`), which never changes
(`hosted.locked`), so the exceptions stay with the agent for its whole life. Every request of it is audited with the
agent (`agent_hub.audit.chain.ACTING_AGENT`), as for every agent.

While the feature `step_confirmation` is on (ADR-1750 gap G1, the decision of 2026-12-19), one requirement holds for
both kinds of agent of a user with a passkey: a local agent and the hosted orchestrator take a step of
`ORCHESTRATOR_EXCEPTIONS` only with the person's single-use confirmation of exactly that request, given with a fresh
passkey assertion (`needs_confirmation`, `steps_confirmable`, `agent_hub.stepconfirm.gate`). An agent paired to a
session that is not the hosted orchestrator keeps the refusal, and an account without a passkey keeps the behaviour
above. The person's confirmation itself is an entry of `EXCEPTIONS`, so no agent confirms a step.

Since ADR-4749 an agent with full access takes the steps of `SELF_SIGNED` with its own signature instead
(`self_signed`): the same two kinds of agent, whatever the feature says. An agent of any other session keeps its
refusal.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from agent_hub.auth.keys import Principal

ACTIVE = "active"
CONFIRMED = "confirmed"
CLAIM = ("POST", "/v1/agent/claim")
HANDOVER = ("GET", "/v1/agent/handover")
CONFIRMED_ROUTES = frozenset({CLAIM, HANDOVER})
# The authentication classes a signed browser session passes, plus the agent's own class (decisions KOR-24 item 1).
# `device_enroll` is signed by the new device's key, which the enrolment route checks itself.
BROWSER_ADMITTED = frozenset({"browser", "anon_or_browser", "anon", "device_enroll", "agent"})

EXCEPTIONS: Mapping[tuple[str, str], str] = {
    ("POST", "/v1/passkeys/register/begin"): "creates a passkey: a WebAuthn create() ceremony needs an authenticator",
    ("POST", "/v1/passkeys/register/finish"): "finishes the create() ceremony of a new passkey (authenticator)",
    ("POST", "/v1/me/recovery/begin"): "starts a WebAuthn get() ceremony for a passkey assertion (authenticator); "
    "an agent replaces the recovery code with its signed request instead",
    ("POST", "/v1/me/step-confirmations/{confirmation_id}/confirm"): "the person's confirmation of an agent's step "
    "with a fresh passkey assertion (authenticator): no agent confirms a step of the person (ADR-1750 gap G1)",
    (
        "POST",
        "/v1/workgroups/{wg}/release-approvals",
    ): "gives a release approval of DFXswiss/agent (ADR-1821): a WebAuthn "
    "get() of the person's own passkey in the browser; no agent, local or hosted, signs or approves",
    ("POST", "/v1/vnc/{request}/passes"): "gives a pass to the screen of a sandbox to the helper of the web's "
    "button (ADR-106 section 3a): only the signed-in browser asks for it; an agent asks for the screen itself "
    "(section 3b)",
}


ORCHESTRATOR_EXCEPTIONS: Mapping[tuple[str, str], str] = {
    ("POST", "/v1/me/agents"): "confirms a further agent of the account: the account's security stays with the person",
    ("DELETE", "/v1/me/agents"): "revokes the agents of the account: the account's security stays with the person",
    ("DELETE", "/v1/me/agents/{agent_id}"): "revokes an agent of the account: the account's security stays with the "
    "person",
    ("DELETE", "/v1/passkeys/{credential_id}"): "removes a passkey of the account: the account's security stays with "
    "the person",
    ("POST", "/v1/me/approval-passkeys/register/begin"): "adds an approval key of the release of production: "
    "a WebAuthn ceremony of the person's authenticator",
    ("POST", "/v1/me/approval-passkeys/register/finish"): "finishes adding an approval key of the release of "
    "production (the person's authenticator)",
    ("DELETE", "/v1/me/approval-passkeys/{credential_id}"): "removes an approval key of the release of production: the "
    "person's approvals stay with the person",
    ("POST", "/v1/workgroups/{wg}/deploy-targets"): "registers the keys of a production deploy device and the reader "
    "key made in the person's browser (ADR-849 section 4): who may approve production stays with the person",
    ("POST", "/v1/deploy-targets/{id}/signatures"): "stores an approval of a production deploy (ADR-849 section 3): "
    "sessions and automation never sign, the person's approvals stay with the person",
    ("PUT", "/v1/me/bundles/{slot}"): "replaces a sealed key bundle of the account (its recovery): the account's "
    "security stays with the person",
    ("POST", "/v1/me/credentials/rotate"): "rotates the account's credential key: the account's security stays with "
    "the person",
    ("PUT", "/v1/vault/items/{id}/confirmations/{operation}"): "the owner's confirmation of a held message or mail: an "
    "approval of the person",
    ("PUT", "/v1/vault/items/{id}/vm/sessions/{session}"): "the owner's confirmation of a session that uses the item "
    "(ADR-904 decision 9): an approval of the person",
    ("PUT", "/v1/vault/items/{id}/vm"): "releases the item into the VMs and sets whether the owner confirms each "
    "session: switching the person's approval off is the person's",
    ("PUT", "/v1/vault/items/{id}/send"): "sets whether the owner confirms each message sent with the item: switching "
    "the person's approval off is the person's",
    ("PUT", "/v1/mailboxes/{id}/write"): "releases sending from the mailbox and sets whether the owner confirms each "
    "mail: switching the person's approval off is the person's",
    ("POST", "/v1/sessions/{session}/orchestrator"): "makes a session a main orchestrator: the person's passkey "
    "approval (ADR-082 section 6.4)",
    ("POST", "/v1/orgs/{org}/person-acts"): "acts on GitHub as the person past the platform's conditions (ADR-3819): "
    "the person confirms exactly this act and their browser signs it, or an agent with full access signs it itself "
    "(`SELF_SIGNED`)",
    ("POST", "/v1/agent-pairings/{pairing_id}/orchestrator-handover"): "hands a session's orchestrator the user's "
    "identity: the person's passkey approval (ADR-082 section 6.4)",
}
"""The writes an agent paired to a platform session may not call, beyond `EXCEPTIONS` (ADR-1528 section 3): each one
needs the person's passkey or authenticator, guards the account's security, or is an approval of the person. They hold
for the hosted orchestrator and for a main orchestrator made from a session alike (`session_paired`), so the agent
tool's generic `api` in a session reaches none of them. Everything else its user may call, such an agent calls for the
user; the handlers check the user's rights as for every agent. The writes of the person's laptop bridge are no entry:
their handler already refuses every agent paired to a session (`agent_hub.hostbridge.service.require_personal`, `403
forbidden` `personal_agent_only`, ADR-904 section 4)."""


SELF_SIGNED: Mapping[tuple[str, str], str] = {
    ("POST", "/v1/orgs/{org}/person-acts"): "request",
}
"""The steps of `ORCHESTRATOR_EXCEPTIONS` an agent with full access takes with its own signature (ADR-4749, group C),
each with the body field that holds what the agent signed. A request that brings it needs no confirmation of the person
(`self_signed`); one without it keeps the confirmation. The gate decides nothing else: the handler asks
`agents.fullaccess` in the transaction of the act, and whoever carries the act out checks the signature."""


def orchestrator_agent(principal: Principal) -> bool:
    """Whether `principal` is the hosted orchestrator's agent: an agent the resolver marked `orchestrator`
    (`agent_hub.agents.keys.resolve_agent`). A route that treats that agent as its user rather than as a session asks
    this (`agent_hub.modes.choice.session_agent`)."""
    return principal.kind == "agent" and principal.attributes.get("orchestrator") is True


def session_paired(principal: Principal) -> bool:
    """Whether `principal` is an agent paired to a platform session (the resolver's `in_session`, or the hosted
    orchestrator's mark): the gate (`agent_hub.http.pipeline.check_auth`) refuses it `ORCHESTRATOR_EXCEPTIONS`."""
    return orchestrator_agent(principal) or (
        principal.kind == "agent" and principal.attributes.get("in_session") is True
    )


def steps_confirmable(principal: Principal) -> bool:
    """Whether the person's step confirmation (ADR-1750 gap G1, `agent_hub.stepconfirm`) applies to `principal`: an
    agent of the user - a local agent paired to no session, or the hosted orchestrator's agent. An agent paired to a
    session that is not the hosted orchestrator (a main orchestrator made from a session, E-72) acts as a session and
    keeps the refusal of `ORCHESTRATOR_EXCEPTIONS`."""
    return orchestrator_agent(principal) or (principal.kind == "agent" and not session_paired(principal))


def self_signed(principal: Principal, method: str, path: str | None, body: bytes) -> bool:
    """Whether the request is a step of `SELF_SIGNED` whose body brings the agent's own signed request, by an active
    agent of the user that is no session's (`steps_confirmable`). A body the handler reads otherwise gains nothing: it
    refuses an agent's request that holds neither its own signed one nor the person's confirmation."""
    field = SELF_SIGNED.get((method, path or ""))
    if field is None or principal.attributes.get("state") != ACTIVE or not steps_confirmable(principal):
        return False
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return isinstance(parsed, dict) and isinstance(parsed.get(field), dict)


def needs_confirmation(method: str, path: str, auth: str) -> bool:
    """Whether `method path` (path template) is a step of the person that the gate decides with the person's step
    confirmation while the feature `step_confirmation` is on: a route of `ORCHESTRATOR_EXCEPTIONS`, for a local agent
    and the hosted orchestrator alike (the connection origin never decides it, ADR-1750 section 1)."""
    return auth != "agent" and (method, path) in ORCHESTRATOR_EXCEPTIONS


def orchestration_allowed(method: str, path: str, auth: str) -> bool:
    """Whether an agent paired to a session may call `method path`: every route but `ORCHESTRATOR_EXCEPTIONS`
    (ADR-1528); the agent's own routes (class `agent`) always."""
    return auth == "agent" or (method, path) not in ORCHESTRATOR_EXCEPTIONS


def agent_allowed(
    method: str, path: str, auth: str, state: object, *, in_session: bool = False, confirmed_steps: bool = False
) -> bool:
    """Whether an agent in `state` may call the route `method path` (path template as declared) of the
    authentication class `auth`; an agent paired to a session (`in_session`) only the routes of
    `orchestration_allowed`, unless the person's step confirmation decides its steps (`confirmed_steps`: the feature
    `step_confirmation` is on and `steps_confirmable` holds; the gate then admits the route only with the person's
    confirmation of the request, `agent_hub.stepconfirm.gate`) or the agent signed the step itself (`self_signed`). A
    `HEAD` is decided as the `GET` of the same route."""
    method = "GET" if method == "HEAD" else method
    if (method, path) in CONFIRMED_ROUTES:
        return state in (CONFIRMED, ACTIVE)
    if state != ACTIVE or (method, path) in EXCEPTIONS:
        return False
    if in_session and not confirmed_steps and not orchestration_allowed(method, path, auth):
        return False
    return auth in BROWSER_ADMITTED
