"""The table of the parity guard: every writing route a person can call, and how the guard compares that person with the
person's agent with full access (KONZEPT E-107, ADR-4749).

The rule has no exception, so the table has no entry that allows one: what a person may do, the person's agent with full
access - the locally connected one and the hosted orchestrator - may do too, with the same outcome. Only who is named as
the author differs. Every route of the hub's own registry with a writing method and an authentication class a person's
browser passes (`PERSON_AUTH`) has exactly one of two entries:

- `CASES`: a parity case of `route_parity_cases.py` or `route_parity_kept.py`. The person and each of the person's
  agents play the same steps on a fresh hub of their own, and every answer and every stored row is compared. A route
  that takes something its caller signed needs one, since there the hub sees who the author is.
- `BASELINE`: the generic comparison alone: the same request as the person and as the agent has the same answer, and the
  hub keeps the same rows after it, but for the few routes `test_agent_person_parity_routes.ANSWER_ONLY` and `LAST`
  name. Every route of `CASES` passes it as well, but for the rows of a kept step.

`KEPT` is the one list of what the hub still keeps for the person (ADR-4749 section 4): a defect, not a permission. Its
cases and routes are strict expected failures, so the pull request that opens a step has to take its row out.

`tests/platform/test_agent_route_parity_table.py` compares the table with the registry in the light checks of every pull
request, so a new route fails there until it has its entry. `test_agent_person_parity_routes.py` beside this file sends
the requests to the real hub.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

from agent_hub.app import discovered_routers
from agent_hub.http.routing import route_spec

Role = Literal["admin", "writer"]
"""The person who acts: the organization's admin, or the writer of its workgroup."""
Agent = Literal["local", "hosted"]
"""The two agents with full access: the one the person connected, and the person's hosted orchestrator."""
AGENTS: tuple[Agent, ...] = ("local", "hosted")
ROLES: tuple[Role, ...] = ("admin", "writer")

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


OWN_SIGN_IN: Mapping[str, str] = {
    "POST /v1/session/renew": "the answer describes the signing key of the caller: a browser session's ends, an agent's"
    " does not"
}
"""The routes whose answer is about the caller's own sign-in: only the status and the error code are compared."""

LAPTOP = frozenset({"PUT /v1/me/host", "POST /v1/me/host/poll", "POST /v1/me/host/answer"})
"""The routes the person's program on the laptop calls: no browser serves them, so the person acts there through the
agent the person connected, and the hosted orchestrator is compared with that one."""

CLAIM = "POST /v1/me/orchestration/claim"
NAMED_CLAIM = f"{CLAIM} by an orchestrator"
"""The claim on the passes belongs to one of the person's orchestrators, so a browser holds none. A connected agent is
one of them only when its session gives its name (`agent_hub.orchestration.holder`), the hosted orchestrator always. So
the connected agent sends the request twice: without a name it is compared with the person, and with one (`NAMED_CLAIM`)
it is what the hosted orchestrator is compared with."""

Refusal = tuple[int, str]
"""The status and the error code of a refusal."""
FORBIDDEN: Refusal = (403, "forbidden")
UNCONFIRMED: Refusal = (403, "confirmation_required")
CONFLICT: Refusal = (409, "conflict")


@dataclass(frozen=True)
class Kept:
    """A step the hub still keeps for the person: a row of ADR-4749 section 4 (`step`, for example `A1`), or a repair
    another pull request holds (`#<number>`).

    `case` plays the target behaviour and `routes` are its routes that treat the agents `agents` differently. `whole`:
    the persons for whom even the plain request of the generic comparison is answered differently (none: only some
    requests of the route are kept). `why` says what the hub does today.

    `refused` is the answer, status and error code, the agent gets in the case where the person succeeds, and `at` names
    the routes that give it, one entry per request and in the order of the case (empty: every route of `routes`, once).
    The case is an expected failure for exactly these differences: another status, code or step, or one more or less,
    fails."""

    step: str
    case: str
    routes: tuple[str, ...]
    why: str
    refused: Refusal
    agents: tuple[Agent, ...] = AGENTS
    whole: tuple[Role, ...] = ROLES
    at: tuple[str, ...] = ()

    @property
    def differences(self) -> tuple[tuple[str, int, str], ...]:
        """`(route, status, error code)` of every request of the case the agent is refused, in order."""
        return tuple((route, *self.refused) for route in self.at or self.routes)

    @property
    def reason(self) -> str:
        """The reason of the expected failure, with the group of ADR-4749 section 4."""
        place = f"#{self.step[1:]} repairs it" if self.step.startswith("#") else f"group {self.step[0]}, {self.step}"
        return f"{place}: {self.why}"


GATE = "every agent is refused at the gate"
CONFIRM = "refused until the person confirms exactly this request"

KEPT: tuple[Kept, ...] = (
    # A: agents, sign-in and keys
    Kept("A1", "agent_connect", ("POST /v1/me/agents",), CONFIRM, UNCONFIRMED),
    Kept("A2", "agent_revoke", ("DELETE /v1/me/agents/{agent_id}", "DELETE /v1/me/agents"), CONFIRM, UNCONFIRMED),
    Kept(
        "A3",
        "orchestrator_make",
        (
            "POST /v1/sessions/{session}/orchestrator",
            "POST /v1/agent-pairings/{pairing_id}/orchestrator-handover",
        ),
        CONFIRM,
        UNCONFIRMED,
        at=("POST /v1/sessions/{session}/orchestrator",),  # no device registers the agent nobody asked for
    ),
    Kept(
        "A4",
        "passkey_add",
        ("POST /v1/passkeys/register/begin", "POST /v1/passkeys/register/finish"),
        GATE,
        FORBIDDEN,
        at=("POST /v1/passkeys/register/begin",),  # without the options there is nothing to finish
    ),
    Kept("A5", "passkey_remove", ("DELETE /v1/passkeys/{credential_id}",), CONFIRM, UNCONFIRMED),
    Kept("A6", "recovery_begin", ("POST /v1/me/recovery/begin",), GATE, FORBIDDEN),
    Kept("A7", "bundle_replace", ("PUT /v1/me/bundles/{slot}",), CONFIRM, UNCONFIRMED),
    Kept("A7", "credentials_rotate", ("POST /v1/me/credentials/rotate",), CONFIRM, UNCONFIRMED),
    Kept(
        "A8",
        "admin_appoint",
        ("POST /v1/orgs/{org}/log",),
        "an entry that makes an admin",
        UNCONFIRMED,
        ("hosted",),
        (),
    ),
    Kept(
        "A8",
        "admin_invite",
        ("POST /v1/orgs/{org}/invites",),
        "an invitation of an admin",
        UNCONFIRMED,
        ("hosted",),
        (),
    ),
    Kept(
        "A9",
        "organization_trust",
        ("POST /v1/orgs/{org}/log",),
        f"a `trust` entry is {CONFIRM}",
        UNCONFIRMED,
        whole=(),
    ),
    Kept("A10", "step_confirm", ("POST /v1/me/step-confirmations/{confirmation_id}/confirm",), GATE, FORBIDDEN),
    Kept("A11", "message_confirm", ("PUT /v1/vault/items/{id}/confirmations/{operation}",), CONFIRM, UNCONFIRMED),
    Kept("A11", "session_confirm", ("PUT /v1/vault/items/{id}/vm/sessions/{session}",), CONFIRM, UNCONFIRMED),
    Kept(
        "A12",
        "confirmation_settings",
        ("PUT /v1/vault/items/{id}/vm", "PUT /v1/vault/items/{id}/send", "PUT /v1/mailboxes/{id}/write"),
        CONFIRM,
        UNCONFIRMED,
    ),
    # B: the approval of production
    Kept("B1", "release_approve", ("POST /v1/workgroups/{wg}/release-approvals",), GATE, FORBIDDEN),
    Kept(
        "B2",
        "approval_passkey",
        (
            "POST /v1/me/approval-passkeys/register/begin",
            "POST /v1/me/approval-passkeys/register/finish",
            "DELETE /v1/me/approval-passkeys/{credential_id}",
        ),
        CONFIRM,
        UNCONFIRMED,
        at=("POST /v1/me/approval-passkeys/register/begin",),  # without the options there is no key to add or remove
    ),
    Kept("B3", "deploy_target", ("POST /v1/workgroups/{wg}/deploy-targets",), CONFIRM, UNCONFIRMED),
    Kept("B4", "deploy_sign", ("POST /v1/deploy-targets/{id}/signatures",), CONFIRM, UNCONFIRMED),
    Kept("B5", "release_approve", ("POST /v1/tasks",), "the canary needs the approval of B1", FORBIDDEN, whole=()),
    # C: acts on GitHub with the person's own account
    Kept("C1", "person_act", ("POST /v1/orgs/{org}/person-acts",), CONFIRM, UNCONFIRMED),
    # D: screens, bridges, secrets and what acts between two agents
    Kept("D1", "screen_pass", ("POST /v1/vnc/{request}/passes",), GATE, FORBIDDEN),
    Kept("D3", "screen_open", ("POST /v1/device-requests",), "`vnc.open` is refused", FORBIDDEN, ("hosted",), ()),
    Kept(
        "D4",
        "laptop_bridge",
        tuple(sorted(LAPTOP)),
        "`personal_agent_only`",
        FORBIDDEN,
        ("hosted",),
        at=("PUT /v1/me/host",),  # a bridge that is not switched on has nothing to poll or to answer
    ),
    Kept(
        "D4",
        "laptop_release",
        ("PUT /v1/workgroups/{wg}/host",),
        "`personal_agent_only`",
        FORBIDDEN,
        ("hosted",),
        at=("PUT /v1/workgroups/{wg}/host",) * 2,  # released, and taken back
    ),
    Kept(
        "D5",
        "organization_login_shown",
        ("POST /v1/orgs/{org}/kas/reveal",),
        "every agent is refused with `human_only`",
        FORBIDDEN,
        whole=("admin",),
    ),
    Kept(
        "D6",
        "organization_login",
        ("PUT /v1/orgs/{org}/kas", "DELETE /v1/orgs/{org}/kas", "POST /v1/orgs/{org}/kas/move"),
        "refused with `human_only`",
        FORBIDDEN,
        ("hosted",),
        ("admin",),
    ),
    Kept(
        "D6",
        "organization_key_with_login",
        ("POST /v1/orgs/{org}/credentials/rotate",),
        "the rotation is refused while the organization's login is stored",
        FORBIDDEN,
        ("hosted",),
        (),
    ),
    Kept(
        "D13",
        "led_task",
        ("PUT /v1/tasks/{task}/fields", "POST /v1/tasks/{task}/prompts", "POST /v1/tasks/{task}/close"),
        "`led_by_other`, also at the other routes of `orchestration.gate.GUARDED`",
        CONFLICT,
        ("hosted",),
        (),
    ),
)
"""Everything the hub still keeps for the person: the one list of the expected failures (module docstring)."""

RECOVERY = Kept(
    "A6",
    "test_the_recovery_code_brings_back_an_agent_as_it_brings_back_the_person",
    ("POST /v1/recovery/finish",),
    "a new agent is refused on an account with a passkey",
    FORBIDDEN,
)
"""The one kept step of a route without a sign-in: whoever recovers the account has no key yet, so no case can send it
as the person and as the agent. `case` is the test of `test_agent_person_parity_routes.py` that plays it."""

ELSEWHERE: Mapping[str, str] = {
    "B6": "repaired with this guard: the case `release_review`",
    "B7": "a limit of a text alone, which ADR-4749 lifts",
    "C2": "commands the tool does not offer; the hub's route is C1",
    "C3": "an operation a device registers, no writing route of a person; the person's own act is C1 and C2",
    "C4": "an operation a device registers, no writing route of a person; the person's own act is C1 and C2",
    "D2": "a read, no writing route: tests/platform/hub/stream/test_vnc_tunnel.py",
    "D7": "the tool alone",
    "D8": "the tool alone",
    "D9": "the reach of a support person's agent, no single writing route",
    "D10": "opened at the runner (ADR-5431): tests/platform/runner/login/test_sandbox_units.py",
    "D11": "opened at the runner (ADR-5431): tests/platform/runner/profiling/test_requests.py",
    "D12": "the runner alone",
    "D14": "repaired with this guard: the case `automation_actor`",
    "D15": "the tool alone",
}
"""The rows of ADR-4749 section 4 no writing route of the hub shows as a kept step, and why."""

NOT_FOR_SESSIONS = frozenset(
    {
        "DELETE /v1/me/agents",
        "DELETE /v1/me/agents/{agent_id}",
        "DELETE /v1/me/approval-passkeys/{credential_id}",
        "DELETE /v1/passkeys/{credential_id}",
        "POST /v1/agent-pairings/{pairing_id}/orchestrator-handover",
        "POST /v1/deploy-targets/{id}/signatures",
        "POST /v1/me/agents",
        "POST /v1/me/approval-passkeys/register/begin",
        "POST /v1/me/approval-passkeys/register/finish",
        "POST /v1/me/credentials/rotate",
        "POST /v1/me/host/answer",
        "POST /v1/me/host/poll",
        "POST /v1/me/recovery/begin",
        "POST /v1/me/step-confirmations/{confirmation_id}/confirm",
        "POST /v1/orgs/{org}/kas/move",
        "POST /v1/orgs/{org}/kas/reveal",
        "POST /v1/orgs/{org}/person-acts",
        "POST /v1/passkeys/register/begin",
        "POST /v1/passkeys/register/finish",
        "POST /v1/sessions/{session}/orchestrator",
        "POST /v1/vnc/{request}/passes",
        "POST /v1/workgroups/{wg}/deploy-targets",
        "POST /v1/workgroups/{wg}/release-approvals",
        "PUT /v1/mailboxes/{id}/write",
        "PUT /v1/me/bundles/{slot}",
        "PUT /v1/me/host",
        "PUT /v1/orgs/{org}/kas",
        "PUT /v1/vault/items/{id}/confirmations/{operation}",
        "PUT /v1/vault/items/{id}/send",
        "PUT /v1/vault/items/{id}/vm",
        "PUT /v1/vault/items/{id}/vm/sessions/{session}",
        "PUT /v1/workgroups/{wg}/host",
        "DELETE /v1/orgs/{org}/kas",
    }
)
"""The routes the agent of an ordinary session never passes (rule E-72). Opening a step of `KEPT` for the agent with
full access takes nothing out of this list."""

OWN_ACCOUNT = frozenset(
    {
        "DELETE /v1/community/mutes/{user}",
        "DELETE /v1/me/agents",
        "DELETE /v1/me/credentials/{kind}",
        "DELETE /v1/me/model-credentials/{kind}",
        "DELETE /v1/me/push-subscriptions/{id}",
        "DELETE /v1/me/registration",
        "POST /v1/community/join",
        "POST /v1/me/orchestration/claim",
        "POST /v1/me/orchestration/passes",
        "POST /v1/me/orchestration/watched",  # ending a watch of the own list; a task of another person is not found
        "POST /v1/me/pr-involvement",
        "POST /v1/me/push-subscriptions",
        "POST /v1/me/host/poll",
        "POST /v1/me/recovery/begin",
        "POST /v1/me/step-confirmations/search",
        "POST /v1/me/telegram/test",
        "POST /v1/notifications/read",
        "POST /v1/session/end",
        "POST /v1/session/renew",
        "PUT /v1/community/mutes/{user}",
        "PUT /v1/community/read",
        "PUT /v1/me/github-account",
        "PUT /v1/me/host",
        "PUT /v1/me/settings",
    }
)
"""The routes that act on the account of whoever calls them and name nothing of another person: another user's agent
passes them for that user, never for the person."""

CASES: Mapping[str, tuple[str, ...]] = {
    "admin_appoint": ("POST /v1/orgs/{org}/log",),
    "admin_invite": ("POST /v1/orgs/{org}/invites",),
    "agent_connect": ("POST /v1/me/agents",),
    "agent_revoke": ("DELETE /v1/me/agents/{agent_id}", "DELETE /v1/me/agents"),
    "approval_passkey": (
        "POST /v1/me/approval-passkeys/register/begin",
        "POST /v1/me/approval-passkeys/register/finish",
        "DELETE /v1/me/approval-passkeys/{credential_id}",
    ),
    "automation_actor": ("POST /v1/tasks", "PUT /v1/tasks/{task}/fields", "POST /v1/tasks/{task}/close"),
    "bundle_replace": ("PUT /v1/me/bundles/{slot}",),
    "confirmation_settings": (
        "PUT /v1/vault/items/{id}/vm",
        "PUT /v1/vault/items/{id}/send",
        "PUT /v1/mailboxes/{id}/write",
    ),
    "credentials_rotate": ("POST /v1/me/credentials/rotate",),
    "deploy_sign": ("POST /v1/deploy-targets/{id}/signatures",),
    "deploy_target": ("POST /v1/workgroups/{wg}/deploy-targets",),
    "laptop_bridge": ("PUT /v1/me/host", "POST /v1/me/host/poll", "POST /v1/me/host/answer"),
    "led_task": ("PUT /v1/tasks/{task}/fields", "POST /v1/tasks/{task}/prompts", "POST /v1/tasks/{task}/close"),
    "message_confirm": ("PUT /v1/vault/items/{id}/confirmations/{operation}",),
    "orchestrator_make": (
        "POST /v1/sessions/{session}/orchestrator",
        "POST /v1/agent-pairings/{pairing_id}/orchestrator-handover",
    ),
    "organization_key_with_login": ("POST /v1/orgs/{org}/credentials/rotate",),
    "organization_login_shown": ("POST /v1/orgs/{org}/kas/reveal",),
    "organization_trust": ("POST /v1/orgs/{org}/log",),
    "passkey_add": ("POST /v1/passkeys/register/begin", "POST /v1/passkeys/register/finish"),
    "passkey_remove": ("DELETE /v1/passkeys/{credential_id}",),
    "person_act": ("POST /v1/orgs/{org}/person-acts",),
    "recovery_begin": ("POST /v1/me/recovery/begin",),
    "release_approve": ("POST /v1/workgroups/{wg}/release-approvals", "POST /v1/tasks"),
    "release_canary": ("POST /v1/tasks",),
    "release_review": ("POST /v1/tasks",),
    "rules_release": ("POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release",),
    "screen_open": ("POST /v1/device-requests",),
    "screen_pass": ("POST /v1/vnc/{request}/passes",),
    "session_confirm": ("PUT /v1/vault/items/{id}/vm/sessions/{session}",),
    "step_confirm": ("POST /v1/me/step-confirmations/{confirmation_id}/confirm",),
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
    "merge_release": (
        "PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release",
        "PUT /v1/tasks/{task}/merge-release",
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
    "operations_source": ("POST /v1/platform/ops-sources", "POST /v1/platform/ops-sources/{id}/retire"),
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
    "community_read": ("PUT /v1/community/read", "DELETE /v1/community/messages/{id}"),
    "direct_messages": ("POST /v1/direct-messages", "PUT /v1/direct-messages/read"),
}
"""The parity cases and the routes each of them calls as the person and as each agent."""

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
        "POST /v1/platform/operations/search",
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
        "POST /v1/workgroups/{wg}/coordinator-figures",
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
        "PUT /v1/orgs/{org}/repair-owner",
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

REFUSALS: Mapping[str, tuple[str, ...]] = {
    "only an operator of the platform passes": (
        "POST /v1/platform/devices/{device}/retire",
        "POST /v1/platform/github-hooks",
        "POST /v1/platform/github-hooks/{id}/retire",
        "POST /v1/platform/github-owners/{owner}/confirm",
        "POST /v1/platform/invites",
        "POST /v1/platform/invites/search",
        "POST /v1/platform/invites/{id}/revoke",
        "POST /v1/platform/operations/search",
        "PUT /v1/platform/decisions",
        "PUT /v1/platform/devices/{device}/pause",
        "PUT /v1/platform/devices/{device}/vm-class",
        "PUT /v1/tasks/{task}/placement",
    ),
    "only a moderator of the community passes": (
        "DELETE /v1/community/mutes/{user}",
        "PUT /v1/community/mutes/{user}",
    ),
    "nobody binds a workgroup to a device": ("PUT /v1/workgroups/{wg}/placement",),
    "the person has no hosted orchestrator, or names none as the holder": (
        "POST /v1/me/orchestration/claim",
        "POST /v1/me/orchestration/passes",
        "POST /v1/me/telegram/test",
    ),
    "the request goes on after a page the list never gave": (
        "POST /v1/me/step-confirmations/search",
        "POST /v1/workgroups/{wg}/logs/search",
    ),
    "the request names another version, epoch or size than the hub holds": (
        "POST /v1/orgs/{org}/rules/{rule}/switch",
        "POST /v1/workgroups/{wg}/attachments/{object}/commit",
        "POST /v1/workgroups/{wg}/pr-involvement",
        "POST /v1/workgroups/{wg}/pr-links",
        "PUT /v1/orgs/{org}/workflows/{workflow}",
    ),
    "the state of the scene does not allow the step": (
        "DELETE /v1/me/registration",  # the registration is finished
        "PUT /v1/tasks/{task}/agent-profile",  # its devices announce no profiles
        "PUT /v1/tasks/{task}/handling",  # its session runs
        "PUT /v1/tasks/{task}/monitor",  # its mode is off
    ),
    "the request names something the scene does not have": (
        "DELETE /v1/me/push-subscriptions/{id}",
        "DELETE /v1/tasks/{task}/links/{link}",
        "DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}",
        "POST /v1/community/request/reject",
        "POST /v1/deploy-targets/{id}/retire",
        "POST /v1/me/step-confirmations/{confirmation_id}/decline",
        "POST /v1/orgs/{org}/boards/{board}/archive",
        "POST /v1/orgs/{org}/boards/{board}/unarchive",
        "POST /v1/orgs/{org}/measuring-runs",
        "POST /v1/orgs/{org}/measuring-runs/{id}/stop",
        "POST /v1/orgs/{org}/merge-managers/{manager}/end",
        "POST /v1/orgs/{org}/milestones/{milestone}/prs",
        "POST /v1/orgs/{org}/milestones/{milestone}/prs/{link}/end",
        "POST /v1/orgs/{org}/pulls/ignores",
        "POST /v1/orgs/{org}/pulls/ignores/{id}/remove",
        "POST /v1/orgs/{org}/repo-watches/{id}/remove",
        "POST /v1/orgs/{org}/sprints/{sprint}/archive",
        "POST /v1/orgs/{org}/sprints/{sprint}/complete",
        "POST /v1/orgs/{org}/sprints/{sprint}/start",
        "POST /v1/orgs/{org}/sprints/{sprint}/unarchive",
        "POST /v1/orgs/{org}/topics/{topic}/keys/start",
        "POST /v1/orgs/{org}/topics/{topic}/workflow/move/retry",
        "POST /v1/orgs/{org}/workflow-run-requests",
        "POST /v1/orgs/{org}/workflows/{workflow}/archive",
        "POST /v1/orgs/{org}/workflows/{workflow}/unarchive",
        "POST /v1/tasks/rank",
        "POST /v1/tasks/{task}/follow/retry",
        "POST /v1/tasks/{task}/links",
        "POST /v1/tasks/{task}/mentions",
        "POST /v1/tasks/{task}/offers/{offer}/answer",
        "POST /v1/tasks/{task}/todos/{todo}/done",
        "POST /v1/workgroups/{wg}/coordinator-figures",
        "POST /v1/workgroups/{wg}/mac-booking",
        "POST /v1/workgroups/{wg}/mac-booking/end",
        "POST /v1/workgroups/{wg}/vms/{vm}/switch",
        "PUT /v1/deploy-targets/{id}/ask",
        "PUT /v1/github-defaults/{scope}/{scope_id}",
        "PUT /v1/github-identities/{id}/head-read-installation",
        "PUT /v1/github-identities/{id}/installation",
        "PUT /v1/github-identities/{id}/primary",
        "PUT /v1/github-identities/{id}/workgroups",
        "PUT /v1/orgs/{org}/boards/{board}",
        "PUT /v1/orgs/{org}/costs/value/settings",
        "PUT /v1/orgs/{org}/repair-owner",
        "PUT /v1/orgs/{org}/sprints/{sprint}",
        "PUT /v1/orgs/{org}/topics/{topic}/types",
        "PUT /v1/orgs/{org}/topics/{topic}/workflow",
        "PUT /v1/tasks/{task}/github-identity",
        "PUT /v1/workgroups/{wg}/auto-merge",
        "PUT /v1/workgroups/{wg}/mac-booking/holder",
        "PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee",
    ),
}
"""The routes of `BASELINE` whose request of the generic comparison the person is refused as well, by the reason: there
the guard shows only that the agent is refused like the person. On every other route of `BASELINE` the organization's
admin or the writer succeeds, and the comparison is one of successes; a route that changes sides fails until it is
listed right (`test_agent_person_parity_routes.py`)."""

DEEP = frozenset(route for routes in CASES.values() for route in routes)
ENTRIES = DEEP | BASELINE


def kept_case(case: str, agent: Agent) -> tuple[Kept, ...]:
    """The rows of `KEPT` that make the case an expected failure for this agent."""
    return tuple(row for row in KEPT if row.case == case and agent in row.agents)


def kept_route(route: str, by: Role, agent: Agent) -> tuple[Kept, ...]:
    """The rows of `KEPT` that make the generic comparison of the route an expected failure for this person's agent."""
    return tuple(row for row in KEPT if route in row.routes and by in row.whole and agent in row.agents)


HOW_TO_COVER = (
    "a writing route a person can call has no entry in tests/platform/hub/agents/route_parity_table.py. The person's"
    " agent with full access must get what the person gets there; there is no exception (KONZEPT E-107). Add the route"
    " to `CASES`, with a case in route_parity_cases.py, when its outcome depends on who signed or wrote something, else"
    " to `BASELINE`."
)
