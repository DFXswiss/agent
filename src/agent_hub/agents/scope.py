"""What an agent may call: everything its user may (11-agent-access.md section 6, ADR-056 section 4).

Decision of the owner (2026-11-23): an AI agent that connects with its own key may do everything a person who
connects with a passkey may do. The request pipeline therefore admits an `active` agent on **every** route a browser
session of its user is admitted to (authentication classes `browser`, `anon_or_browser` and `anon`, and requests
that match no route, which get the same `404` as a browser's), with the same rights and without any filter on
body or query; the user's own rights apply in every handler, so an agent is never more and never less than its user,
apart from the exceptions below. Equality is the default: a browser route added later is open to agents without any
change here.

The only exceptions are the WebAuthn ceremonies themselves, which cannot be performed without an authenticator; each
entry of `EXCEPTIONS` names its reason. The confirmation of a main orchestrator (`POST /v1/me/agents`) is admitted
too, and its handler decides: for an account with a passkey its essence is the person's passkey approval (concept
idea 34), so an agent gets `403 forbidden` there; the agent of an account without a passkey (an account of an agent
alone, rule E-27, KOR-62) confirms a further orchestrator itself (ADR-432: next to the user's other agents, none is
replaced). The client end of a VNC tunnel
(`GET /v1/vnc/{request}`) is admitted as well, and its handler (`agent_hub.vnc.routes`) closes it for an agent with
its own identity: only the user's own identity takes over a screen (ADR-106 section 1, E-39). Where the web client
needs a passkey gesture (adding a passkey), the agent tool opens the page in the user's browser. A `confirmed` agent
(paired, not yet claimed) may only claim and fetch the handover of a remote pairing (`CONFIRMED_ROUTES`, ADR-067);
agents also have their own routes (authentication class `agent`). `tests/platform/hub/agents/test_scope.py` checks
every registered route against this rule.

The one narrower agent is the agent of a session whose task has the built-in profile `orchestrator`, which only the
hosted orchestrator's task gets, at its creation (ADR-320 section 3, the owner's decision of 2026-12-01: "der
Orchestrator darf nichts selbst erledigen. er darf ausschliesslich tasks erfassen und andere sessions managen."): its
writes are limited to `ORCHESTRATION_WRITES`. The resolver marks it by the profile snapshot of the agent's own task
(`agent_hub.agents.keys.resolve_agent`), which never changes (`hosted.locked`), so the limit stays with the agent for
its whole life.
"""

from __future__ import annotations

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
}


ORCHESTRATION_WRITES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/v1/tasks"),
        ("POST", "/v1/tasks/{task}/prompts"),
        ("POST", "/v1/tasks/{task}/prompts/{event}/withdraw"),
        ("POST", "/v1/tasks/{task}/close"),
        ("POST", "/v1/sessions/{session}/control"),
        ("PUT", "/v1/tasks/{task}/modes/{mode}"),
        ("DELETE", "/v1/tasks/{task}/modes/{mode}"),
        ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
        ("POST", "/v1/workgroups/{wg}/attachments/{object}/commit"),
        ("PUT", "/v1/tasks/{task}/monitor"),
    }
)
"""The only writes of the hosted orchestrator's agent (ADR-320 section 3, the owner's decision of 2026-12-01: it
captures tasks and manages other sessions, nothing else): create a task with its title and fields, prompt a task (an
instruction, an answer, an approval, the resume or the new start of its session), withdraw its own waiting prompt,
close a task, stop or interrupt a session, and the working modes of a task (a field of the task it captures, E-49: what
its person does in the web). The mode routes then judge as for every session agent (ADR-098 section 3): off is open,
on only for a mode the agent's own task passes on (`way: inherited`), anything else is `403 mode_needs_instruction`.
Since ADR-908 (the owner's decision of D-835-2, option F1, and the owner's refinement of 2026-12-10: a picture sent
over Telegram becomes an attachment of the task the orchestrator creates for it) the two writes of a prompt's
attachments are admitted as well - upload a sealed chunk and commit the object (ADR-109 §3, `task:write` of the
workgroup, checked by their handlers as for the user): a prompt it may write may name files, and its tool attaches only
the files the user sent it (a Telegram file) or that a prompt it can read carries (`--attach`), never a file of its VM
(`agent_platform.relay.PATH_OPTIONS` refuses `--file` in session mode). The objects count toward the organisation's
attachment bytes like every other upload.
Pausing and resuming a monitor (`PUT /v1/tasks/{task}/monitor`, ADR-940 section 7) is an orchestration write like
stopping a session; the route checks the user's `wg:write` as for every agent. The gate admits the route; the route
admits only `paused` from the hosted orchestrator's agent (`orchestrator_agent`): the interval and the bounds of the
same route are a setting of persons (ADR-940 section 6), so any of them is `403 forbidden` with the reason
`paused_only` (`agent_hub.monitor.routes.admitted`).
Its reads (`GET`) stay open: reading a task's state and messages needs the logs, keys and rows of its user; the client
end of a VNC tunnel is closed by its handler to every agent with its own identity (`agent_hub.vnc.routes`). The
agent's own routes (class `agent`) stay open as for every agent."""


def orchestrator_agent(principal: Principal) -> bool:
    """Whether `principal` is the hosted orchestrator's agent: an agent the resolver marked `orchestrator`
    (`agent_hub.agents.keys.resolve_agent`). The gate (`agent_hub.http.pipeline.check_auth`) and a route that narrows
    its body for that agent ask the same."""
    return principal.kind == "agent" and principal.attributes.get("orchestrator") is True


def orchestration_allowed(method: str, path: str, auth: str) -> bool:
    """Whether the hosted orchestrator's agent may call `method path` (module docstring of `ORCHESTRATION_WRITES`)."""
    return method == "GET" or auth == "agent" or (method, path) in ORCHESTRATION_WRITES


def agent_allowed(method: str, path: str, auth: str, state: object, *, orchestrator: bool = False) -> bool:
    """Whether an agent in `state` may call the route `method path` (path template as declared) of the
    authentication class `auth`; the agent of a hosted orchestrator (`orchestrator`) only the routes of
    `orchestration_allowed`. A `HEAD` is decided as the `GET` of the same route."""
    method = "GET" if method == "HEAD" else method
    if (method, path) in CONFIRMED_ROUTES:
        return state in (CONFIRMED, ACTIVE)
    if state != ACTIVE or (method, path) in EXCEPTIONS:
        return False
    if orchestrator and not orchestration_allowed(method, path, auth):
        return False
    return auth in BROWSER_ADMITTED
