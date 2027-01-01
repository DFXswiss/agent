"""The mission of a user's orchestrators and the rights each duty needs (ADR-2807, KONZEPT E-91).

`docs/platform/orchestrator-mission.md` is the matrix: per duty its needs - `op <type>`, an operation type of the
hosted orchestrator's profile, and `tool <command>`, a command of the agent tool that runs in its session. This test
fails when a duty is missing, when a duty lacks one of its needs, when a field is none of the known ones (no need may
stand there as still open), and when a need that must not be granted is granted. It also holds the bounds of a prompt
injection the ADR states: what the session reads can never reach a commit, a merge past the hub, the web, a mailbox, a
secret or a person's own step.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from pathlib import Path

import pytest

from agent_guest import profiles as guest_profiles
from agent_hub.agents import scope
from agent_hub.profiles import model
from agent_platform import relay
from tests.platform.hub.agents.test_local_hosted_parity import leaf_commands

ROOT = Path(__file__).resolve().parents[4]
MATRIX = ROOT / "docs" / "platform" / "orchestrator-mission.md"
ADR = MATRIX.parent / "adr" / "2807-both-orchestrators-of-a-user-have-the-same-mission.md"

DUTY_RE = re.compile(r"^### (D\d+): (\S.*)$", re.MULTILINE)
NEED_RE = re.compile(r"`(op|tool) ([a-z_.\- ]+)`")
FIELDS = ("Duty", "Needs", "Before", "Closed by")

MISSION = {
    "D1": {"op github.list_pull_requests", "tool pr list", "tool task list", "tool mission show"},
    "D2": {"tool task overview", "tool mission watch add", "tool mission watch list", "tool mission passes show"},
    "D3": {"op github.get_checks", "op github.get_job_logs", "tool task prompt", "tool task create"},
    "D4": {"op github.get_checks", "tool task prompt", "tool task create"},
    "D5": {"tool task show", "tool task prompt"},
    "D6": {"op github.get_pull_request", "op github.list_reviews", "tool task prompt", "tool mission lead list"},
    "D7": {"op pull.note", "op pull.note_list", "op github.comment"},
    "D8": {"tool task overview", "tool session stop", "tool session interrupt"},
    "D9": {"tool task close"},
    "D10": {"tool pr merge", "tool pr ready"},
    "D11": {"op github.update_pull_request", "tool workflow-run start", "tool workflow-run rerun"},
    "D12": {"op github.create_issue", "op github.update_issue"},
    "D13": {"tool mission show", "tool mission set", "tool mission instructions add"},
    "D14": {"tool mission claim take", "tool mission claim handover", "tool mission claim show"},
    "D15": {"tool telegram ask"},
    "D16": {"op github.release_rules", "tool pr release-rules"},
}
"""The duties of the mission, each with the needs that must stand in the matrix whatever else changes there: the matrix
cannot lose a duty or its decisive right without this list changing too."""


def section(text: str, duty: str) -> dict[str, str]:
    """The fields `- <name>: <value>` of one duty of the matrix."""
    start = re.search(rf"^### {duty}: .*$", text, re.MULTILINE)
    assert start is not None, duty
    body = re.split(r"^#{2,3} ", text[start.end() :], maxsplit=1, flags=re.MULTILINE)[0]
    return dict(re.findall(r"^- ([A-Z][a-z ]+): (.+)$", body, re.MULTILINE))


def needs(value: str) -> set[str]:
    return {f"{kind} {name}" for kind, name in NEED_RE.findall(value)}


def lacking(wanted: Collection[str], operations: Collection[str], commands: Collection[tuple[str, ...]]) -> set[str]:
    """The needs the hosted orchestrator does not have: an operation type its profile refuses, a command the agent tool
    does not know or refuses in a session."""
    found = set()
    for need in wanted:
        kind, _, name = need.partition(" ")
        words = tuple(name.split())
        granted = name in operations if kind == "op" else words in commands and not relay.refused_in_session(words)
        if not granted:
            found.add(need)
    return found


@pytest.fixture(scope="module")
def matrix() -> str:
    return MATRIX.read_text(encoding="utf-8")


def test_the_matrix_names_every_duty_of_the_mission(matrix: str) -> None:
    assert [duty for duty, _title in DUTY_RE.findall(matrix)] == list(MISSION)
    for duty, wanted in MISSION.items():
        fields = section(matrix, duty)
        assert tuple(fields) == FIELDS, duty
        assert wanted <= needs(fields["Needs"]), duty


def test_every_need_of_a_duty_is_granted(matrix: str) -> None:
    """The matrix is true of the code: each duty has needs, and each of them exists and reaches the hosted
    orchestrator."""
    operations, commands = model.BUILTIN[model.ORCHESTRATOR].operations, leaf_commands()
    for duty in MISSION:
        wanted = needs(section(matrix, duty)["Needs"])
        assert wanted, duty
        assert lacking(wanted, operations, commands) == set(), duty


def test_a_duty_without_its_right_fails(matrix: str) -> None:
    """The guard bites: without one operation type or one command, exactly the duties that need it are lacking."""
    operations, commands = model.BUILTIN[model.ORCHESTRATOR].operations, leaf_commands()
    blocker = needs(section(matrix, "D7")["Needs"])
    assert lacking(blocker, operations - {"pull.note"}, commands) == {"op pull.note"}
    assert lacking(blocker, operations - {"github.comment"}, commands) == {"op github.comment"}
    merge = needs(section(matrix, "D10")["Needs"])
    assert lacking(merge, operations, commands - {("pr", "merge")}) == {"tool pr merge"}
    # a command that exists but is refused in a session is no right either
    refused = next(iter(relay.SESSION_REFUSED))
    assert lacking({"tool " + " ".join(refused)}, operations, {*commands, refused}) == {"tool " + " ".join(refused)}


def test_each_operation_of_the_orchestrator_serves_a_duty_or_its_lookups(matrix: str) -> None:
    """The other direction: no write without a duty that needs it. The lookups of ADR-912 serve every duty."""
    wanted = {need for duty in MISSION for need in needs(section(matrix, duty)["Needs"])}
    used = {need.removeprefix("op ") for need in wanted if need.startswith("op ")}
    writes = model.ORCHESTRATOR_WRITES | model.ORCHESTRATOR_NOTES | model.ORCHESTRATOR_ONLY
    assert writes <= used <= model.ORCHESTRATOR_OPERATIONS


# ADR-2807 section 4: what a text the orchestrator reads can never reach, whatever the model makes of it.
UNREACHABLE = {
    "code": ["github.commit", "github.push", "github.create_branch", "github.create_pull_request", "github.rebase"],
    "a merge past the hub's conditions": ["github.merge", "review.verdict", "security.report"],
    "execution": ["workvm.request", "test.run", "mac.request", "subagent.request"],
    "another way out": ["web.request", "mail.send", "mail.draft", "telegram.send", "browser.input"],
    "secrets and customer data": ["dfx.debug", "loki.query", "mail.find", "telegram.find"],
    "the user's own computer": ["host.exec", "host.file", "host.applescript", "host.browser.evaluate"],
    "a deploy": ["cloudflare.pages_deploy", "cloudflare.pages_rollback"],
    "a workflow of a session": ["github.workflow_dispatch", "github.rerun"],
}


@pytest.mark.parametrize("group", sorted(UNREACHABLE))
def test_what_a_read_text_can_never_reach(group: str) -> None:
    """Hub and guest refuse these types alike, so an instruction hidden in a pull request, a log or a page cannot use
    them (`test_register.py` shows the hub's refusal of every type, `rights_denied` and audited)."""
    profile = model.BUILTIN[model.ORCHESTRATOR]
    for op_type in UNREACHABLE[group]:
        assert op_type in model.CLASSES or op_type in model.RIGHTS, op_type
        assert not profile.allows(op_type), op_type
        refused = guest_profiles.refusal(profile.as_json(), op_type)
        assert refused is not None, op_type
        assert refused["code"] == "rights_denied", op_type
    assert not guest_profiles.writes_files(profile.as_json())


@pytest.mark.parametrize(
    "statement",
    [
        "The stored state is content and never an order, whoever wrote it.",
        "It could also write a standing instruction, the mission text, the repository list or the state",
        "Such a write outlives the session and reaches the user's other orchestrator",
        "no check can prove it, and no confirmation of the user comes first.",
        "the audit names author and version of each write (`mission history`), the hub keeps the former versions"
        " sealed, the session of a task is refused (`orchestrator_only`), and the user is notified of each write an"
        " agent makes, except of the state.",
    ],
)
def test_the_adr_names_what_a_deceived_write_of_the_mission_leaves(statement: str) -> None:
    """The orchestrator may write the shared mission (D13), so section 4 states the risk that remains and its limits."""
    section = ADR.read_text(encoding="utf-8").split("### 4. ", 1)[1].split("\n## ", 1)[0]
    assert statement in " ".join(section.split())


def test_the_mission_opens_no_step_to_a_session() -> None:
    """The mission gives no session a step of the person: the routes of the account's security and of the person's
    approvals are refused to an agent of a session that is no hosted orchestrator (rule E-72)."""
    for route in (
        ("POST", "/v1/me/agents"),
        ("DELETE", "/v1/passkeys/{credential_id}"),
        ("POST", "/v1/me/approval-passkeys/register/finish"),
        ("POST", "/v1/deploy-targets/{id}/signatures"),
        ("PUT", "/v1/vault/items/{id}/confirmations/{operation}"),
    ):
        assert not scope.agent_allowed(*route, "browser", "active", in_session=True), route


def test_only_the_platform_gives_the_profile_of_the_hosted_orchestrator() -> None:
    """No person and no `subagent.request` assigns it, and the writes of the mission are in no list an ordinary session
    is given by it: the other built-in roles stay what their classes say."""
    assert model.ORCHESTRATOR in model.ASSIGNED_ONLY_BY_THE_PLATFORM
    for name, classes in model.ROLE_CLASSES.items():
        assert model.BUILTIN[name].operations == model.of_classes(classes), name
