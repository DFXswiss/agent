"""The parity of a user's local agents and the user's hosted orchestrator (KONZEPT E-91, ADR-1750; gap G6).

For the same user, every platform action is available to a locally connected agent and to the hosted orchestrator
alike. This guard reads the places where the built code treats the two differently (for the handlers a net of
`ORIGIN_PREDICATE`, not a proof) and fails on each difference
that is neither an open gap of ADR-1750 section 4 (`GAPS`) nor a function of the local computer or of the hosted
orchestrator's own sandbox, which ADR-1750 section 2 leaves out of scope (`OUT_OF_SCOPE`):

- the hub's gate: every registered route, decided for an active agent paired to no session and for one paired to a
  session (`agents.scope.agent_allowed`);
- the handlers: every call of a predicate on the connection origin in `src/agent_hub` (`ORIGIN_BRANCHES`);
- the agent tool: every entry of the session's deny-list, of its options of the local computer and of its path
  options (`agent_platform.relay`), and the MCP server's own refusals;
- the platform operations (gap G3): every operation type is either one the hosted orchestrator's profile allows, the
  same agent tool command for both sides (`TOOL_EQUIVALENT`, which must exist and run in a session), or an operation of
  a session's own work that no local agent has as a platform action (`SESSION_WORK`).

A new route, handler branch, command, option or operation type that differs between the two sides fails here until
the change offers it to both sides or names its gap. A gap closed by a change is removed from `GAPS` in that change:
the guard also fails on an entry that no longer differs, so the list only shrinks.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import pytest

from agent_hub import features
from agent_hub.agents import scope
from agent_hub.auth.keys import Principal
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.http.pipeline import check_auth, step_gated
from agent_hub.http.routing import RouteSpec
from agent_hub.profiles import model
from agent_platform import cli, connector, relay
from tests.platform.hub.agents.test_scope import routes
from tests.platform.hub.conftest import HubHarness

ROOT = Path(__file__).resolve().parents[4]
G1 = "G1"
"""ADR-1750 gap G1: a step of the account's security or a person's approval that a local agent takes with its signed
request and the hosted orchestrator is refused. Closed only by one requirement for both sides (ADR-1750 section 3)."""
G9 = "G9"
"""ADR-1750 gap G9: operating a sandbox browser, which needs a live connection to the hub that the relay of a session
does not carry (ADR-5285)."""

STEP_ON = Switches(features.LOCAL, frozenset({features.STEP_CONFIRMATION}))
"""A hub with the feature `step_confirmation` on (ADR-1750 gap G1 closed behind the switch): a local agent and the
hosted orchestrator take the steps of the person alike, each with the person's confirmation of the request."""
STEP_OFF = Switches("stg")
"""A hub with every feature off: the built behaviour before G1, which the switch keeps exactly."""

GAPS: dict[tuple[str, str], str] = {
    ("POST", "/v1/me/agents"): G1,
    ("DELETE", "/v1/me/agents"): G1,
    ("DELETE", "/v1/me/agents/{agent_id}"): G1,
    ("DELETE", "/v1/passkeys/{credential_id}"): G1,
    ("POST", "/v1/me/approval-passkeys/register/begin"): G1,
    ("POST", "/v1/me/approval-passkeys/register/finish"): G1,
    ("DELETE", "/v1/me/approval-passkeys/{credential_id}"): G1,
    ("POST", "/v1/workgroups/{wg}/deploy-targets"): G1,
    ("POST", "/v1/deploy-targets/{id}/signatures"): G1,
    ("PUT", "/v1/me/bundles/{slot}"): G1,
    ("POST", "/v1/me/credentials/rotate"): G1,
    ("PUT", "/v1/vault/items/{id}/confirmations/{operation}"): G1,
    ("PUT", "/v1/vault/items/{id}/vm/sessions/{session}"): G1,
    ("PUT", "/v1/vault/items/{id}/vm"): G1,
    ("PUT", "/v1/vault/items/{id}/send"): G1,
    ("PUT", "/v1/mailboxes/{id}/write"): G1,
    ("POST", "/v1/sessions/{session}/orchestrator"): G1,
    ("POST", "/v1/orgs/{org}/person-acts"): G1,
    ("POST", "/v1/agent-pairings/{pairing_id}/orchestrator-handover"): G1,
}
"""The routes the gate admits for a local agent and refuses the hosted orchestrator while the feature
`step_confirmation` is off: exactly the gap G1 as it was built, written out here (never read from
`agents.scope.ORCHESTRATOR_EXCEPTIONS`), so a new refusal of one side fails until its change names its gap, and a
closed one fails until it is removed."""
GAPS_BY_SWITCH: dict[str, dict[tuple[str, str], str]] = {"off": GAPS, "on": {}}
"""The one-sided routes of the gate per state of the switch `step_confirmation`: none while it is on (the person's step
confirmation decides these routes for both sides alike), the built gap G1 while it is off."""

TOOL_GAPS: dict[tuple[str, ...], str] = {
    ("recovery", "new"): G1,
    ("credentials", "show-kas"): G1,
    ("credentials", "reveal-kas"): G1,
    ("credentials", "move-kas"): G1,
    ("credentials", "delete-kas"): G1,
    **{("browser", name): G9 for name in relay.OPERATE_COMMANDS},
}
"""The commands of `relay.SESSION_REFUSED` that are platform actions of the open gap G1. The other commands of G1
(passkey remove, agents confirm and revoke, credentials rotate, vault confirm, decide, send and vm, mailbox write) run
in a session since G1 was closed behind the switch: their hub route decides, as for a local agent. `recovery new` draws
a new code each run and shows it on the agent's terminal, so the person's confirmation of one exact request cannot
bind it and the person would never see the code. `vnc` is no entry: in a session the tool is the viewer of the screen
itself, and the hub decides the request for the hosted orchestrator with full access (ADR-5546).
The organization's KAS login never reaches a session (ADR-418 as amended on 2026-12-23, the owner's order): `credentials
show-kas` and `delete-kas` read or remove it, `reveal-kas` shows its password to the person only and `move-kas` opens
the person's own KAS record with the person's own key; the hub refuses its routes to an agent paired to a session
(`agent_hub.credentials.orgkas.admit`). Two commands are refused there only in part, in the command itself like
`agents revoke` of this agent (`relay.ORG_KAS_IN_SESSION`): `credentials set-kas` while both switches `org_kas` and
`org_subscriptions` are on, and `subscriptions org-rotate` of an organization that holds its KAS login.
The commands that operate a browser are the gap G9: they need a live connection, which a session's relay does not carry
(ADR-5285); the hub itself refuses the hosted orchestrator nothing there."""

OUT_OF_SCOPE: dict[tuple[str, ...], str] = {
    ("pair",): "pairing an agent of this computer (ADR-1750 section 2)",
    ("register",): "registering this computer's agent (ADR-1750 section 2)",
    ("recover",): "taking the account to this computer (ADR-1750 section 2)",
    ("passkey", "add"): "a WebAuthn ceremony of the person's authenticator in the person's browser; no agent adds one",
    ("host", "confirm"): "a confirmation on the person's own laptop (ADR-1750 section 2)",
    ("host", "allow"): "an allowance on the person's own laptop (ADR-1750 section 2)",
    ("host", "revoke"): "an allowance on the person's own laptop (ADR-1750 section 2)",
    ("claude",): "the Claude Code login and service of this computer (ADR-1750 section 2)",
    ("program", "login"): "a program login of this computer (ADR-1750 section 2)",
    ("vault", "telegram"): "a Telegram sign-in with this computer's terminal (ADR-1750 section 2)",
    ("window",): "terminal windows of this computer (ADR-1750 section 2)",
    ("mcp",): "serving the tool on this computer (ADR-1750 section 2)",
    ("install-connector",): "a chat program's configuration on this computer (ADR-1750 section 2)",
    ("community", "serve"): "a long-running service on this computer (ADR-1750 section 2)",
    ("rules", "sync"): "this computer's Claude Code configuration (ADR-1750 section 2)",
    ("mailbox", "signin"): "a listener and a browser on this computer (ADR-1750 section 2)",
    ("device", "add"): "making this computer a device (ADR-1750 section 2)",
    ("device", "remove"): "unpairing this computer's device (ADR-1750 section 2)",
    ("device", "profile"): "profile files in a directory of this computer (ADR-1750 section 2)",
    ("telegram-prompt",): "the guest's own command; no agent of either side runs it",
}
"""The commands of `relay.SESSION_REFUSED` that are no platform action (ADR-1750 section 2)."""

LOCAL_OPTION_CLASSES: dict[tuple[str, ...], dict[str, str]] = {
    ("github", "connect"): {"--from-gh": "local", "--private-key": "local"},
    ("vnc",): {"--trace": "local"},
    ("subscriptions", "add"): {"--vnc": G1},
    ("subscriptions", "login"): {"--vnc": G1},
    ("subscriptions", "check"): {"--click": G1},
    ("subscriptions", "mailbox"): {"--from-kas": G1},
}
"""Each option of `relay.LOCAL_OPTIONS`: `local` (this computer's `gh` login or a key file of this computer; the
platform action itself, connecting with a token on stdin, stays with both) or an open gap. `org catch-up --trust` runs
in a session since G1 was closed behind the switch: the hub decides the trust entry with the person's confirmation for
both sides (`agent_hub.orgs.routes.post_log`). The subscription options stay: `--vnc` opens the viewer on the
person's computer (the screen itself reaches a session with `vnc --login <request> --output <file>`, ADR-5546), and the
tool refuses `--click` and `--from-kas` to every agent without the user's own identity. `vnc --trace` writes the
diagnosis of a person's viewer to a path of this computer."""

PATH_OPTION_REASON = "a path of this computer; the platform actions with a file reach both sides (ADR-1750 gap G2)"

ORIGIN_PREDICATE = re.compile(
    r"\b(session_paired|orchestrator_agent|session_agent|session_of_agent|full_access|require_personal)\("
    r"|attributes\.get\(\"(in_session|orchestrator)\"\)"
    r"|hub\.agent\b[^\"\n]*\bsession_id\b|\bsession_id\b[^\"\n]*hub\.agent\b"
)
"""A call of a predicate on the connection origin, or an SQL line that reads the session of an agent (`hub.agent`'s
`session_id`, the mark of an agent paired to a session). A net, not a proof: an SQL text that names the table and the
column on different lines escapes it, and the review finds that."""
ORIGIN_BRANCHES: dict[str, tuple[int, str]] = {
    "agents/scope.py": (7, "the definitions of the predicates"),
    "agents/hosted.py": (
        2,
        "the hosted orchestrator's own record (ADR-763) and whether its session serves its tools (`connected`, the"
        " delivery of a monitor notice, ADR-940 section 7), no admission of an action",
    ),
    "agents/orchestrator.py": (
        17,
        "out of scope: pairing, handing over and taking over a session's agent (ADR-1750 section 2; the takeover by the"
        " next main session of the task and the deletion of a withdrawn one on its device, ADR-940 section 7)",
    ),
    "agents/store.py": (
        2,
        "out of scope: the claim of a pairing (ADR-1750 section 2); and the definition of `full_access`, which like"
        " `person_of` and `person_ids` (ADR-4749) reads the session of an agent over several lines, which this net does"
        " not count: a session rule (E-72), a local agent and the hosted orchestrator are their user alike",
    ),
    "agents/routes.py": (
        1,
        "a session rule (E-72): the agent of a session does not read whether a session can be made an orchestrator; the"
        " hosted orchestrator is its user, like a local agent (ADR-4749)",
    ),
    "capacity/marks.py": (1, "a session's capacity mark, no admission of an action of the user"),
    "monitorops/notices.py": (1, "the delivery of a monitor notice to the hosted orchestrator's chat, no admission"),
    "sessions/starts.py": (2, "names the session a task's creating agent runs in; attribution, no admission"),
    "orgs/access.py": (
        1,
        "the read-only members view names how each agent was paired (`agent_kind`: hosted, remote or local, #1811);"
        " attribution, no admission",
    ),
    "http/pipeline.py": (1, "the gate of `GAPS`"),
    "orgs/routes.py": (
        2,
        "the trust entry (`org catch-up --trust`): with the switch on the person's confirmation for both sides, off G1;"
        " an entry that makes an admin (`admin_gate`, ADR-1528 section 3): the hosted orchestrator with the person's"
        " confirmation, another session's agent not (E-72)",
    ),
    "hostbridge/routes.py": (
        3,
        "open work, ADR-4749 D4 (ADR-904 section 4): taking and answering the bridge's requests admits the agent on "
        "the person's computer today; the switch and the release admit the hosted orchestrator (ADR-5429)",
    ),
    "hostbridge/service.py": (3, "out of scope: the definition of the laptop bridge's check"),
    "modes/choice.py": (8, "a session rule (E-72): the hosted orchestrator is its user, like a local agent"),
    "orchestration/delivery.py": (1, "the delivery of a pass to the hosted orchestrator's session, no admission"),
    "orchestration/holder.py": (
        2,
        "who a caller is among its user's orchestrators: a local agent by the name its session declares, the hosted "
        "orchestrator by its key; both hold a claim and a lead alike",
    ),
    "orchestration/routes.py": (1, "a session rule (E-72): the hosted orchestrator is its user, like a local agent"),
    "orchestration/store.py": (1, "a handover names an agent paired to no session, or the hosted orchestrator"),
    "modes/routes.py": (1, "a session rule (E-72): the hosted orchestrator is its user, like a local agent"),
    "redrepair/routes.py": (
        1,
        "a session rule (E-72): a session never decides who owns the tasks that repair a red branch (ADR-4983); the "
        "hosted orchestrator is its user, like a local agent",
    ),
    "automerge/routes.py": (
        7,
        "a session rule (E-72): the hosted orchestrator is its user, like a local agent; the last four are the merge "
        "rules, which a session reads and never changes (ADR-1153, amendment of 2026-12-26), the owners whose pull "
        "requests the hub merges (`merge-owners`), and the release of one pull request and of one task to merge after "
        "Review 1 (amendment of 2026-12-30), which a session never changes",
    ),
    "autofix/routes.py": (1, "a session rule (E-72): the hosted orchestrator is its user, like a local agent"),
    "merging/routes.py": (7, "a session rule (E-72): the hosted orchestrator is its user, like a local agent"),
    "workflowruns/routes.py": (
        2,
        "a session rule (E-72): a session has its own narrower operations (ADR-1259) and never changes the release "
        "branches that hold its own re-runs; the hosted orchestrator is its user, like a local agent",
    ),
    "redrepair/routes.py": (
        1,
        "a session rule (E-72): a session never decides on whose accounts the repairs of a red branch run "
        "(`PUT /v1/orgs/{org}/repair-owner`, ADR-4983); the hosted orchestrator is its user, like a local agent",
    ),
    "cistart/routes.py": (
        1,
        "a session rule (E-72): a session never starts heavy checks, only a person's own action does; the hosted "
        "orchestrator is its user, like a local agent",
    ),
    "mergepolicy/constraints.py": (
        1,
        "a session rule (E-72): who wrote a settings event (`OWN_AGENT`, ADR-1316 D-7) - a local agent and the hosted "
        "orchestrator count as their user, so the user and each of them publish the merge constraints of what any of "
        "them saved; the agent of a session does not, as a session never publishes them",
    ),
    "mergepolicy/routes.py": (
        1,
        "a session rule (E-72): a session never publishes the merge constraints (ADR-1316 D-7); the hosted "
        "orchestrator is its user, like a local agent",
    ),
    "coordinator/routes.py": (
        1,
        "a session rule (E-72): a session reads whether the hub leads the workgroup's pull requests and never changes "
        "it; the hosted orchestrator is its user, like a local agent",
    ),
    "personacts/routes.py": (
        5,
        "a session rule (E-72): no session acts on GitHub as a person, has the hub read a pull request for an act, "
        "names the person's GitHub account (ADR-3726, ADR-3819) or releases a rules pull request (ADR-4767); the "
        "hosted orchestrator is its user, like a local agent, and its release names its session; the act itself is a "
        "step of the person (`GAPS`)",
    ),
    "release/routes.py": (
        1,
        "a session rule (E-72): a session never approves a release (ADR-1821); the gate refuses every agent alike "
        "(`agents.scope.EXCEPTIONS`)",
    ),
    "credentials/routes.py": (
        7,
        "the organization's KAS login never reaches a session (ADR-418 as amended on 2026-12-23, the owner's order): "
        "every route of `/v1/orgs/{org}/kas` refuses an agent paired to a session (`human_only`), the audit of a shown "
        "password every agent alike, a local one and the hosted orchestrator; the tool's commands are G1 (`TOOL_GAPS`);"
        " and a session rule (E-72): the shared mission of the user's orchestrators is refused to an agent that acts "
        "as a session (`orchestrator_only`); the hosted orchestrator is its user, like a local agent",
    ),
    "subscriptions/routes.py": (
        4,
        "the organization's KAS login never reaches a session (ADR-418 as amended on 2026-12-23): the list of the "
        "organization's subscriptions leaves it out for an agent paired to a session, and its rotation - at once or in "
        "parts, its records and its finish (ADR-1882) - is refused to such an agent while the organization holds it "
        "(`human_only`); G1 (`TOOL_GAPS`, `subscriptions org-rotate`)",
    ),
    "vnc/routes.py": (
        2,
        "a session rule (E-72): an agent that acts as a session asks for no screen and holds no client end; the hosted "
        "orchestrator asks for one and holds it with full access, decided in the act's transaction (ADR-5546), like a "
        "local agent (ADR-106 section 3b)",
    ),
    "tasks/service.py": (
        2,
        "a session rule (E-72): an agent that acts as a session never creates the canary of a production rollout "
        "(`mode_needs_instruction`, #2545) and starts no review of the release page (ADR-4749); the hosted "
        "orchestrator is its user, like a local agent",
    ),
}
"""Every file of `src/agent_hub` that branches on the connection origin, with its number of such calls and the reason
the branch is no parity defect. A session rule tells an agent acting as a session (an orchestrator made from a
session, E-72) from its user; it treats the hosted orchestrator and a local agent alike."""

TOOL_EQUIVALENT: dict[str, list[str]] = {
    "ci.rerun": ["task", "ci-rerun", "--task", "t", "--run", "r"],
    "github.list_identities": ["github", "accounts"],
    "github.request_connection": ["github", "connect", "--token", "-"],
    "milestone.link_pr": ["milestone", "link-pr", "--milestone", "m", "--pr", "o/r#1"],
    "milestone.link_task": ["milestone", "link-task", "--milestone", "m", "--task", "t"],
    "milestone.list": ["milestone", "list", "--org", "o"],
    "milestone.show": ["milestone", "show", "--milestone", "m"],
    "monitor.result": ["monitor", "show", "--task", "t"],
    "person.request": ["task", "capture", "--wg", "w", "--title", "t", "--assignee", "p"],
    "subagent.instruct": ["task", "prompt", "--task", "t", "--text", "x"],
    "subagent.request": ["task", "create", "--wg", "w", "--text", "x"],
    "subagent.stop": ["session", "stop", "--session", "s"],
    "task.complete": ["task", "close", "--task", "t"],
    "task.mode": ["task", "mode", "on", "--task", "t", "--mode", "auto_merge"],
    "task.set_title": ["task", "edit", "--task", "t", "--title", "x"],
    "task.todo_add": ["todo", "add", "--task", "t", "--text", "x"],
    "task.todo_done": ["todo", "done", "--task", "t", "--todo", "d", "--pr", "o/r#1", "--head", "0" * 40],
    "task.todo_drop": ["todo", "drop", "--task", "t", "--todo", "d"],
    "task.todo_list": ["todo", "list", "--task", "t"],
}
"""Operation types the hosted orchestrator's profile refuses whose platform action a local agent reaches through an
agent tool command: the hosted orchestrator runs the same command (gap G3, no difference)."""

SESSION_WORK = frozenset(
    {
        "cloudflare.pages_deploy",
        "cloudflare.pages_rollback",
        "dfx.debug",
        "github.bundle",
        "github.commit",
        "github.create_branch",
        "github.create_pull_request",
        "github.merge",
        "github.merge_base",
        "github.push",
        "github.rebase",
        "github.rerun",
        "github.workflow_dispatch",
        "host.applescript",
        "host.browser.click",
        "host.browser.evaluate",
        "host.browser.navigate",
        "host.browser.screenshot",
        "host.browser.snapshot",
        "host.browser.type",
        "host.exec",
        "host.file",
        "human.approval",
        "human.question",
        "loki.query",
        "mac.release",
        "mac.request",
        "mail.draft",
        "mail.find",
        "mail.label",
        "mail.send",
        "monitor.configure",
        "monitor.mute",
        "monitor.set_check",
        "review.verdict",
        "security.report",
        "task.capture",
        "telegram.find",
        "telegram.send",
        "test.run",
        "web.request",
        "workvm.release",
        "workvm.request",
        "browser.input",
    }
)
"""Operation types (and rights) of a session's own work that no local agent has as a platform action: no Agent API
route or agent tool command of a local agent does them (gap G3 inventory of 2026-12-19). Neither side has them as an
agent of its user; a task session does them under its task's profile."""


def leaf_commands() -> set[tuple[str, ...]]:
    found: set[tuple[str, ...]] = set()

    def walk(current: Any, path: tuple[str, ...]) -> None:
        children = [a.choices for a in current._actions if getattr(a, "choices", None) and isinstance(a.choices, dict)]
        if not children:
            found.add(path)
            return
        for name, child in children[0].items():
            walk(child, (*path, name))

    walk(cli.build_parser(), ())
    return found


# --- the hub's gate --------------------------------------------------------------------------------------------------


def agent(**marks: bool) -> Principal:
    """An active agent as the resolver marks it: a local one (no marks), the hosted orchestrator (`orchestrator` and
    `in_session`) or an agent of a session that is no hosted orchestrator (`in_session`, E-72)."""
    return Principal(
        kind="agent",
        key_id="agent." + "0" * 32,
        principal_id=uuid.uuid4(),
        actor_kind="user",
        attributes={"agent_id": uuid.uuid4(), "state": scope.ACTIVE, **marks},
    )


LOCAL = agent()
HOSTED = agent(orchestrator=True, in_session=True)
SESSION = agent(in_session=True)


def passes(switches: Switches, spec: RouteSpec, who: Principal, method: str, path: str) -> bool:
    """Whether the gate lets `who` reach the route (`pipeline.check_auth` as `_authenticate` calls it); a route the
    step confirmation decides (`step_gated`) then needs the person's confirmation of the request, alike for every agent
    it applies to."""
    try:
        check_auth(
            spec,
            who,
            signed=True,
            method=method,
            path=path,
            confirmed_steps=step_gated(switches, spec, who, method, path),
        )
    except HubError:
        return False
    return True


@pytest.mark.parametrize("state", ["off", "on"])
def test_the_gate_differs_between_the_two_sides_only_by_the_open_gaps(hub: HubHarness, state: str) -> None:
    switches = STEP_ON if state == "on" else STEP_OFF
    differing = {
        (method, path)
        for method, path, spec in routes(hub)
        if passes(switches, spec, LOCAL, method, path) != passes(switches, spec, HOSTED, method, path)
    }
    expected = GAPS_BY_SWITCH[state]
    assert differing == set(expected), "a route differs for the two sides without a gap of ADR-1750, or a gap closed"
    assert all(scope.ORCHESTRATOR_EXCEPTIONS[key] for key in differing)
    # the plain predicate without the step confirmation is the gate with the switch off
    plain = {
        (method, path)
        for method, path, spec in routes(hub)
        if scope.agent_allowed(method, path, spec.auth, scope.ACTIVE)
        != scope.agent_allowed(method, path, spec.auth, scope.ACTIVE, in_session=True)
    }
    assert plain == set(GAPS)


@pytest.mark.parametrize("state", ["off", "on"])
def test_the_hosted_orchestrator_is_never_admitted_where_a_local_agent_is_not(hub: HubHarness, state: str) -> None:
    """Parity in the other direction: no route admits the session's agent and refuses a local one."""
    switches = STEP_ON if state == "on" else STEP_OFF
    for method, path, spec in routes(hub):
        if passes(switches, spec, HOSTED, method, path):
            assert passes(switches, spec, LOCAL, method, path), (method, path)


def test_with_the_switch_on_the_step_confirmation_decides_the_same_routes_for_both_sides(hub: HubHarness) -> None:
    """The person's confirmation is one requirement for both sides: it decides exactly the steps of
    `ORCHESTRATOR_EXCEPTIONS` for a local agent and the hosted orchestrator alike, none while the switch is off, and an
    agent of a session that is no hosted orchestrator keeps the refusal (E-72, no parity case of ADR-1750)."""
    gated_local, gated_hosted, refused_session = set(), set(), set()
    for method, path, spec in routes(hub):
        if step_gated(STEP_ON, spec, LOCAL, method, path):
            gated_local.add((method, path))
        if step_gated(STEP_ON, spec, HOSTED, method, path):
            gated_hosted.add((method, path))
        assert not step_gated(STEP_OFF, spec, LOCAL, method, path)
        assert not step_gated(STEP_ON, spec, SESSION, method, path)
        if passes(STEP_ON, spec, LOCAL, method, path) and not passes(STEP_ON, spec, SESSION, method, path):
            refused_session.add((method, path))
    assert gated_local == gated_hosted == set(GAPS)
    assert refused_session == set(GAPS)


# --- the handlers ----------------------------------------------------------------------------------------------------


def test_every_handler_branch_on_the_connection_origin_is_classified() -> None:
    base = ROOT / "src" / "agent_hub"
    found: dict[str, int] = {}
    for path in sorted(base.rglob("*.py")):
        count = len(ORIGIN_PREDICATE.findall(path.read_text(encoding="utf-8")))
        if count:
            found[path.relative_to(base).as_posix()] = count
    assert found == {name: count for name, (count, _reason) in ORIGIN_BRANCHES.items()}, (
        "a handler branches on the connection origin: offer its action to both sides, or classify it with its reason"
    )


# --- the agent tool --------------------------------------------------------------------------------------------------


def test_every_command_refused_in_a_session_is_a_gap_or_out_of_scope() -> None:
    refused = set(relay.SESSION_REFUSED)
    assert refused == set(TOOL_GAPS) | set(OUT_OF_SCOPE)
    assert not set(TOOL_GAPS) & set(OUT_OF_SCOPE)
    assert all(reason for reason in OUT_OF_SCOPE.values())


def test_every_local_option_is_a_gap_or_this_computers() -> None:
    assert {words: set(options) for words, options in relay.LOCAL_OPTIONS.items()} == {
        words: set(classes) for words, classes in LOCAL_OPTION_CLASSES.items()
    }
    assert {value for classes in LOCAL_OPTION_CLASSES.values() for value in classes.values()} <= {"local", G1}


def test_the_path_options_are_this_computers_only() -> None:
    """The path options name paths of the tool's own account (its keys among them); `PATH_OPTION_REASON`."""
    assert set(relay.PATH_OPTIONS) == {"--output", "--config", "--file"}
    assert PATH_OPTION_REASON


def test_the_mcp_server_offers_both_sides_the_same_tools() -> None:
    """One `TOOLS` list for a local MCP client and the session's server; its own refusals hold for both."""
    names = [tool["name"] for tool in connector.TOOLS]
    assert names == ["search", "run", "set_task_mode", "send_direct_message"]
    assert all(words[0] in {"mcp", "install-connector", "claude", "telegram-prompt"} for words in connector.REFUSED)


# --- the platform operations (gap G3) --------------------------------------------------------------------------------


def test_every_operation_type_is_classified_for_both_sides() -> None:
    every = set(model.CLASSES) | set(model.RIGHTS)
    allowed = set(model.ORCHESTRATOR_OPERATIONS)
    classified = allowed | set(TOOL_EQUIVALENT) | set(SESSION_WORK)
    assert every == classified, "classify every operation type for ADR-1750 (gap G3)"
    assert not allowed & set(TOOL_EQUIVALENT)
    assert not allowed & SESSION_WORK
    assert not set(TOOL_EQUIVALENT) & SESSION_WORK


def test_each_tool_equivalent_exists_and_runs_in_a_session() -> None:
    commands = leaf_commands()
    for op_type, argv in TOOL_EQUIVALENT.items():
        words = tuple(relay.command_words(argv))
        assert any(words[: len(command)] == command for command in commands), op_type
        assert relay.refused_in_session(argv) is False, op_type
