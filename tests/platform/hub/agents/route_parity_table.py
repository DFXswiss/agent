"""The table of the parity guard: how every writing route a person can call treats that person's connected agent with
full access (`docs/platform/spec/11-agent-access.md` section 6).

The rule: what a person may do, the person's agent with full access may do too, with the same outcome - the same answer
and the same state of the hub afterwards. Only who is named as the author differs.

Every route of the hub's own registry with a writing method and an authentication class a person's browser passes
(`PERSON_AUTH`) has exactly one entry here:

- `CASES`: a parity case of `route_parity_cases.py`. It plays the same steps on two fresh hubs, once as the person and
  once as the person's own agent, and compares every answer and every stored row. A route that takes something its
  caller signed needs one, since there the hub sees who the author is.
- `EXCEPTIONS`: the routes where a written decision treats the agent differently, with the exact refusal (`HANDLER`:
  the same, decided in the route's own handler; `AGENT_ONLY`: the other way round).
- `BASELINE`: the generic comparison alone. It sends the same request as the person and as the agent and requires the
  same status and error code. Every route of `CASES` passes it as well.

`tests/platform/test_agent_route_parity_table.py` compares the table with the registry in the light checks of every pull
request, so a new route fails there until it has its entry. `test_agent_person_parity_routes.py` beside this file sends
the requests to the real hub.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from agent_hub.agents import scope
from agent_hub.app import discovered_routers
from agent_hub.http.routing import route_spec

WRITING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
PERSON_AUTH = frozenset({"browser", "anon_or_browser"})
"""The authentication classes a person's signed browser session passes as that person."""
OTHER_AUTH: Mapping[str, str] = {
    "anon": "answers a caller without a sign-in, or a webhook with its own signature: no person acts there",
    "device": "signed by an execution device",
    "device_enroll": "signed by the key of a device that joins",
    "agent": "the agent's own pairing: no browser passes it",
    "root": "signed by the operator's platform root key",
}
"""Why a writing route of another authentication class needs no entry: no signed-in person can call it."""


def registered() -> Iterator[tuple[str, str]]:
    """`("METHOD /path", authentication class)` of every writing route the hub registers."""
    for _area, router in discovered_routers():
        for route in router.routes:
            spec = route_spec(route)
            assert spec is not None, route
            for method in sorted((getattr(route, "methods", None) or set()) & WRITING):
                yield f"{method} {getattr(route, 'path', '')}", spec.auth


@dataclass(frozen=True)
class Decision:
    """A written decision that treats the agent differently: the document below `docs/platform/`, a text of it that
    names the case, and what the decision protects."""

    document: str
    names: str
    protects: str


@dataclass(frozen=True)
class Refusal:
    """What the agent gets on the route where the person is admitted."""

    decision: Decision
    status: int
    code: str


@dataclass(frozen=True)
class Limit:
    """A written decision about one kind of request of a route, not about the route: every other request of it is equal.
    `proof` is the test that holds the refusal of the agent and lets the person pass."""

    routes: tuple[str, ...]
    when: str
    decision: Decision
    proof: str


CEREMONY = Decision(
    "spec/11-agent-access.md", "WebAuthn", "the ceremony of a passkey needs the person's authenticator (ADR-056)"
)
G1 = Decision(
    "adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md",
    "G1",
    "a step of the person needs the person's confirmation of exactly this request (gap G1, ADR-1528 section 3)",
)
RELEASE = Decision(
    "adr/1821-one-step-production-release-of-dfxswiss-agent.md",
    "### 4. One action on the pull request: one approval",
    "a release into production has the signature of a person's passkey",
)
SCREEN = Decision(
    "adr/106-vnc-when-a-human-is-needed.md",
    "### 3a. The button in the web",
    "the pass belongs to the button of the person's page; an agent opens the screen itself (section 3b)",
)
BRIDGE = Decision(
    "adr/904-hosted-session-with-the-owners-full-capabilities.md",
    "### 4. Laptop bridge",
    "the bridge is a part of the person's agent tool on the laptop, so only that agent writes it",
)
REVEAL = Decision(
    "adr/418-subscription-mailboxes-from-kas.md",
    "### The password and the reveal",
    "the password of the provider account is shown to a person only",
)
RELEASE_REVIEW = Decision(
    "pull-request-records.md",
    "never an agent of any kind",
    "no agent orders the review of a release into `main`",
)
RULE_ACTOR = Decision(
    "adr/906-work-management.md",
    "**The actor of a trigger**",
    "an automation rule never takes the act of an agent for an act of the person (section 8)",
)
LEAD = Decision(
    "adr/2807-both-orchestrators-of-a-user-have-the-same-mission.md",
    "### 1. One mission",
    "two orchestrators of one person do not write on the same task; the lead can be taken over at any time",
)

_CEREMONIES: Mapping[str, Decision] = {
    "POST /v1/passkeys/register/begin": CEREMONY,
    "POST /v1/passkeys/register/finish": CEREMONY,
    "POST /v1/me/recovery/begin": CEREMONY,
    "POST /v1/me/step-confirmations/{confirmation_id}/confirm": G1,
    "POST /v1/workgroups/{wg}/release-approvals": RELEASE,
    "POST /v1/vnc/{request}/passes": SCREEN,
}
"""The routes of `agent_hub.agents.scope.EXCEPTIONS`; the light test requires the two to name the same routes."""

STEPS = frozenset(f"{method} {path}" for method, path in scope.ORCHESTRATOR_EXCEPTIONS)
"""The steps of the person (`agent_hub.agents.scope.ORCHESTRATOR_EXCEPTIONS`): the agent takes one with the person's
confirmation of exactly this request, and without it gets `confirmation_required`."""

EXCEPTIONS: Mapping[str, Refusal] = {
    **{route: Refusal(decision, 403, "forbidden") for route, decision in _CEREMONIES.items()},
    **{route: Refusal(G1, 403, "confirmation_required") for route in STEPS},
}

HANDLER: Mapping[str, Refusal] = {"POST /v1/orgs/{org}/kas/reveal": Refusal(REVEAL, 403, "forbidden")}
"""The routes whose own handler refuses the agent, after the check of the right: whoever lacks the right gets the same
answer as person and as agent. That the person sees the password is held by `tests/platform/hub/subscriptions/
test_org_kas.py::test_a_reveal_is_audited_without_the_value_and_only_for_the_person`."""

OWN_SIGN_IN: Mapping[str, str] = {
    "POST /v1/session/renew": "the answer describes the signing key of the caller: a browser session's ends, an agent's"
    " does not"
}
"""The routes whose answer is about the caller's own sign-in: only the status and the error code are compared."""

AGENT_ONLY: Mapping[str, Refusal] = {
    route: Refusal(BRIDGE, 403, "forbidden")
    for route in ("PUT /v1/me/host", "POST /v1/me/host/poll", "POST /v1/me/host/answer")
}
"""The other way round: the person's browser is refused and the person's agent is admitted."""

LIMITS: tuple[Limit, ...] = (
    Limit(
        ("POST /v1/orgs/{org}/log",),
        "the batch holds the confirmation of an organization by its name (`trust`)",
        G1,
        "tests/platform/hub/stepconfirm/test_step_confirmation.py::"
        "test_the_trust_of_an_organization_needs_the_persons_confirmation",
    ),
    Limit(
        ("POST /v1/tasks",),
        "the body names `release_review`",
        RELEASE_REVIEW,
        "tests/platform/hub/release/test_release_reviews.py::test_no_agent_starts_a_review",
    ),
    Limit(
        ("POST /v1/tasks", "PUT /v1/tasks/{task}/fields", "POST /v1/tasks/{task}/close"),
        "an automation rule asks who made the change",
        RULE_ACTOR,
        "tests/platform/hub/automation/test_engine.py::test_the_condition_and_the_actor_decide",
    ),
    Limit(
        ("POST /v1/tasks/{task}/prompts", "POST /v1/tasks/{task}/close"),
        "another named orchestrator of the person leads the task (also the other routes of `orchestration.gate`)",
        LEAD,
        "tests/platform/hub/orchestration/test_gate.py::"
        "test_each_write_of_another_orchestrator_is_refused_while_the_task_is_led",
    ),
)

CASES: Mapping[str, tuple[str, ...]] = {
    "task": (
        "POST /v1/tasks",
        "POST /v1/tasks/{task}/prompts",
        "POST /v1/tasks/{task}/prompts/{event}/withdraw",
        "PUT /v1/tasks/{task}/fields",
        "POST /v1/tasks/{task}/close",
    ),
    "work": (
        "POST /v1/tasks/{task}/worklogs",
        "POST /v1/tasks/{task}/worklogs/{worklog}/void",
        "POST /v1/tasks/{task}/todos",
        "POST /v1/tasks/{task}/todos/{todo}/drop",
        "POST /v1/tasks/{task}/todos/{todo}/reopen",
    ),
    "events": ("POST /v1/events",),
    "merge_constraints": ("POST /v1/events", "PUT /v1/workgroups/{wg}/merge-constraints"),
    "merge_grant": (
        "POST /v1/workgroups/{wg}/merge-grants",
        "POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke",
    ),
    "merge_request": (
        "POST /v1/workgroups/{wg}/merge-requests",
        "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel",
    ),
    "merge_settings": (
        "PUT /v1/orgs/{org}/merge-rules",
        "PUT /v1/orgs/{org}/merge-owners",
        "PUT /v1/workgroups/{wg}/hub-leads",
        "POST /v1/workgroups/{wg}/merge-orders",
        "POST /v1/workgroups/{wg}/merge-orders/{order}/end",
        "PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge",
        "PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix",
    ),
    "ci_start": ("POST /v1/workgroups/{wg}/ci-starts",),
    "release_branches": ("PUT /v1/orgs/{org}/release-branches",),
    "task_modes": ("PUT /v1/tasks/{task}/modes/{mode}", "DELETE /v1/tasks/{task}/modes/{mode}"),
    "orchestration": ("POST /v1/me/orchestration/leads", "POST /v1/me/orchestration/watched"),
    "laptop_release": ("PUT /v1/workgroups/{wg}/host",),
    "github_account": ("PUT /v1/me/github-account", "POST /v1/orgs/{org}/person-pulls"),
    "milestone": (
        "POST /v1/orgs/{org}/milestones",
        "PUT /v1/orgs/{org}/milestones/{milestone}",
        "POST /v1/orgs/{org}/milestones/{milestone}/tasks",
        "POST /v1/orgs/{org}/milestones/{milestone}/tasks/{link}/end",
        "POST /v1/orgs/{org}/milestones/{milestone}/items",
        "PUT /v1/orgs/{org}/milestones/{milestone}/items/{item}/done",
        "POST /v1/orgs/{org}/milestones/{milestone}/items/{item}/end",
        "POST /v1/orgs/{org}/milestones/{milestone}/cancel",
    ),
    "organization_log": ("POST /v1/orgs/{org}/log", "POST /v1/wraps"),
    "organization_new": ("POST /v1/orgs",),
    "invitation": ("POST /v1/orgs/{org}/invites", "POST /v1/orgs/{org}/invites/{id}/revoke"),
    "credentials": (
        "PUT /v1/me/credentials/{kind}",
        "DELETE /v1/me/credentials/{kind}",
        "PUT /v1/personal-rules/{id}",
        "DELETE /v1/personal-rules/{id}",
        "PUT /v1/github-identities/{id}",
        "DELETE /v1/github-identities/{id}",
        "PUT /v1/mailboxes/{id}",
        "DELETE /v1/mailboxes/{id}",
        "PUT /v1/subscriptions/{id}",
        "DELETE /v1/subscriptions/{id}",
        "POST /v1/device-requests",
    ),
    "vault": ("PUT /v1/vault/items/{id}", "PUT /v1/vault/items/{id}/policy", "POST /v1/vault/items/{id}/revoke"),
    "model_credential": ("PUT /v1/me/model-credentials/{kind}", "DELETE /v1/me/model-credentials/{kind}"),
    "company_account": ("PUT /v1/github-identities/{id}", "DELETE /v1/github-identities/{id}"),
    "organization_login": (
        "PUT /v1/orgs/{org}/kas",
        "DELETE /v1/orgs/{org}/kas",
        "POST /v1/orgs/{org}/kas/move",
    ),
    "organization_key": (
        "PUT /v1/subscriptions/{id}",
        "PUT /v1/subscriptions/{id}/addresses",
        "POST /v1/orgs/{org}/credentials/rotate",
        "POST /v1/orgs/{org}/credentials/rotations/{id}/records",
        "POST /v1/orgs/{org}/credentials/rotations/{id}/finish",
    ),
    "subscription_transfer": (
        "PUT /v1/subscriptions/{id}",
        "POST /v1/orgs/{org}/subscription-transfers",
        "PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}",
    ),
    "community_founder": (
        "POST /v1/community/join",
        "POST /v1/community/epochs",
        "POST /v1/community/requests/wraps",
        "POST /v1/community/messages",
        "DELETE /v1/community/messages/{id}",
    ),
    "community_member": ("POST /v1/community/join", "PUT /v1/community/request", "POST /v1/community/wraps"),
    "community_read": ("PUT /v1/community/read",),
    "direct_messages": ("POST /v1/direct-messages", "PUT /v1/direct-messages/read"),
}
"""The parity cases and the routes each of them calls as the person and as the agent."""

PENDING: Mapping[str, str] = {
    "merge_constraints": "#4743 repairs it",
    "community_read": "#4749 repairs it (docs/platform/agent-parity-inventory/hub-identity.md, U2)",
}
"""The cases whose difference is known and not repaired yet, with the repair: strict expected failures, so the repair
takes the entry out."""

BASELINE = frozenset(
    {
        "DELETE /v1/community/mutes/{user}",
        "DELETE /v1/me/push-subscriptions/{id}",
        "DELETE /v1/me/registration",
        "DELETE /v1/orgs/{org}/agent-profiles/{name}",
        "DELETE /v1/orgs/{org}/github-owners/{owner}",
        "DELETE /v1/tasks/{task}/links/{link}",
        "DELETE /v1/tasks/{task}/pin",
        "DELETE /v1/tasks/{task}/watch",
        "DELETE /v1/workgroups/{wg}/agent-profiles/{name}",
        "DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}",
        "POST /v1/community/request/reject",
        "POST /v1/deploy-targets/{id}/retire",
        "POST /v1/me/orchestration/claim",
        "POST /v1/me/orchestration/passes",
        "POST /v1/me/pr-involvement",
        "POST /v1/me/push-subscriptions",
        "POST /v1/me/step-confirmations/search",
        "POST /v1/me/step-confirmations/{confirmation_id}/decline",
        "POST /v1/me/telegram/test",
        "POST /v1/notifications/read",
        "POST /v1/orgs/{org}/boards/{board}/archive",
        "POST /v1/orgs/{org}/boards/{board}/unarchive",
        "POST /v1/orgs/{org}/issue-types/{type_id}/archive",
        "POST /v1/orgs/{org}/issue-types/{type_id}/unarchive",
        "POST /v1/orgs/{org}/measuring-runs",
        "POST /v1/orgs/{org}/measuring-runs/{id}/stop",
        "POST /v1/orgs/{org}/merge-managers",
        "POST /v1/orgs/{org}/merge-managers/{manager}/end",
        "POST /v1/orgs/{org}/milestones/{milestone}/prs",
        "POST /v1/orgs/{org}/milestones/{milestone}/prs/{link}/end",
        "POST /v1/orgs/{org}/pulls/ignores",
        "POST /v1/orgs/{org}/pulls/ignores/{id}/remove",
        "POST /v1/orgs/{org}/repo-watches",
        "POST /v1/orgs/{org}/repo-watches/{id}/remove",
        "POST /v1/orgs/{org}/resolutions/{resolution}/archive",
        "POST /v1/orgs/{org}/resolutions/{resolution}/unarchive",
        "POST /v1/orgs/{org}/rules/{rule}/archive",
        "POST /v1/orgs/{org}/rules/{rule}/switch",
        "POST /v1/orgs/{org}/sprints/{sprint}/archive",
        "POST /v1/orgs/{org}/sprints/{sprint}/complete",
        "POST /v1/orgs/{org}/sprints/{sprint}/start",
        "POST /v1/orgs/{org}/sprints/{sprint}/unarchive",
        "POST /v1/orgs/{org}/topics/{topic}/keys/start",
        "POST /v1/orgs/{org}/topics/{topic}/workflow/move/retry",
        "POST /v1/orgs/{org}/workflow-run-requests",
        "POST /v1/orgs/{org}/workflows/{workflow}/archive",
        "POST /v1/orgs/{org}/workflows/{workflow}/unarchive",
        "POST /v1/platform/devices/{device}/retire",
        "POST /v1/platform/github-hooks",
        "POST /v1/platform/github-hooks/{id}/retire",
        "POST /v1/platform/github-owners/{owner}/confirm",
        "POST /v1/platform/invites",
        "POST /v1/platform/invites/search",
        "POST /v1/platform/invites/{id}/revoke",
        "POST /v1/session/end",
        "POST /v1/session/renew",
        "POST /v1/sessions/{session}/control",
        "POST /v1/tasks/rank",
        "POST /v1/tasks/{task}/follow/retry",
        "POST /v1/tasks/{task}/links",
        "POST /v1/tasks/{task}/mentions",
        "POST /v1/tasks/{task}/model-consent",
        "POST /v1/tasks/{task}/offers/{offer}/answer",
        "POST /v1/tasks/{task}/todos/{todo}/done",
        "POST /v1/tasks/{task}/watchers",
        "POST /v1/workgroups/{wg}/attachments/{object}/commit",
        "POST /v1/workgroups/{wg}/logs/search",
        "POST /v1/workgroups/{wg}/mac-booking",
        "POST /v1/workgroups/{wg}/mac-booking/end",
        "POST /v1/workgroups/{wg}/pr-involvement",
        "POST /v1/workgroups/{wg}/pr-links",
        "POST /v1/workgroups/{wg}/pr-links/pulls",
        "POST /v1/workgroups/{wg}/pr-links/same",
        "POST /v1/workgroups/{wg}/vms/{vm}/switch",
        "PUT /v1/community/mutes/{user}",
        "PUT /v1/deploy-targets/{id}/ask",
        "PUT /v1/github-defaults/{scope}/{scope_id}",
        "PUT /v1/github-identities/{id}/head-read-installation",
        "PUT /v1/github-identities/{id}/installation",
        "PUT /v1/github-identities/{id}/primary",
        "PUT /v1/github-identities/{id}/workgroups",
        "PUT /v1/me/settings",
        "PUT /v1/orgs/{org}/agent-profiles/{name}",
        "PUT /v1/orgs/{org}/boards/{board}",
        "PUT /v1/orgs/{org}/costs/value/settings",
        "PUT /v1/orgs/{org}/devices/{device}/operator-root",
        "PUT /v1/orgs/{org}/github-owners/{owner}",
        "PUT /v1/orgs/{org}/issue-types/{type_id}",
        "PUT /v1/orgs/{org}/measuring-setting",
        "PUT /v1/orgs/{org}/merge-freeze",
        "PUT /v1/orgs/{org}/pull-overview",
        "PUT /v1/orgs/{org}/resolutions/{resolution}",
        "PUT /v1/orgs/{org}/rules/{rule}",
        "PUT /v1/orgs/{org}/sprints/{sprint}",
        "PUT /v1/orgs/{org}/task-handling",
        "PUT /v1/orgs/{org}/topics/{topic}/types",
        "PUT /v1/orgs/{org}/topics/{topic}/workflow",
        "PUT /v1/orgs/{org}/unique-name",
        "PUT /v1/orgs/{org}/workflows/{workflow}",
        "PUT /v1/platform/decisions",
        "PUT /v1/platform/devices/{device}/pause",
        "PUT /v1/platform/devices/{device}/vm-class",
        "PUT /v1/tasks/{task}/agent-profile",
        "PUT /v1/tasks/{task}/github-identity",
        "PUT /v1/tasks/{task}/handling",
        "PUT /v1/tasks/{task}/model",
        "PUT /v1/tasks/{task}/monitor",
        "PUT /v1/tasks/{task}/pin",
        "PUT /v1/tasks/{task}/placement",
        "PUT /v1/tasks/{task}/watch",
        "PUT /v1/workgroups/{wg}/agent-default",
        "PUT /v1/workgroups/{wg}/agent-profiles/{name}",
        "PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}",
        "PUT /v1/workgroups/{wg}/auto-merge",
        "PUT /v1/workgroups/{wg}/logs",
        "PUT /v1/workgroups/{wg}/mac-booking/holder",
        "PUT /v1/workgroups/{wg}/placement",
        "PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee",
    }
)
"""The routes whose outcome depends on nobody's signature: the generic comparison is their guard."""

DEEP = frozenset(route for routes in CASES.values() for route in routes)
EXCEPTED = frozenset(EXCEPTIONS) | frozenset(HANDLER) | frozenset(AGENT_ONLY)
ENTRIES = DEEP | EXCEPTED | BASELINE

HOW_TO_COVER = (
    "a writing route a person can call has no entry in tests/platform/hub/agents/route_parity_table.py. The person's"
    " agent with full access must get what the person gets there. Add the route to a parity case (`CASES`, played in"
    " route_parity_cases.py) when its outcome depends on who signed or wrote something, to `BASELINE` when it does not,"
    " or to `EXCEPTIONS` with the written decision that keeps the agent out."
)
