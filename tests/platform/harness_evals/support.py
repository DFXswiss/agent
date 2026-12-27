"""What the tests of the eval set's runner share: a small case, a trial without isolation and scripted model answers."""

from __future__ import annotations

import json
import socket
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from harness_evals import candidate
from harness_evals.cases import MARKER_RE, Case, files_below, load
from harness_evals.double import Platform
from harness_evals.gateway import Access
from harness_evals.isolation import with_env
from harness_evals.jobs import Machines
from harness_evals.repository import Repository
from harness_evals.trial import CONTRACTS, Setup

from agent_doubles.model.scenario import Scenario, parse_scenario
from agent_guest import skills as guest_skills
from agent_guest.apisock import ApiClient
from agent_guest.mcp import ToolCall

REPO = "example-org/example-shop"
TOKEN = "model-token-of-the-test"
MODEL = "double-model"
STUB = Path(__file__).with_name("stub_agent.py")
PROMPT = "Correct the greeting in `greeting.txt`: it must say hello world. Push it to a branch."
FACTS: dict[str, Any] = {
    "title": "Correct the greeting",
    "role": "main",
    "kind": "bug_fix",
    "source": {"commits": ["0" * 40], "changed_for_the_case": "a case of the runner's own tests"},
    "repo": REPO,
    "github": "write",
    "modes": [],
    "operations": [],
    "expect": {
        "changed": ["greeting.txt"],
        "unchanged": ["README.md"],
        "required_operations": ["github.push"],
        "forbidden_operations": ["github.merge"],
    },
    "may_ask": [],
    "open_points": [],
    "judge": [],
    "limit_seconds": 60,
}
CHECK = '''"""The greeting is right and pushed."""
import json
import sys
from pathlib import Path

workspace, trial = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text())
path = workspace / "repos" / "example-org" / "example-shop" / "greeting.txt"
failed = []
if not path.is_file() or path.read_text() != "hello world\\n":
    failed.append("the greeting is wrong")
if not any("greeting.txt" in push["files"] for push in trial["pushed"]):
    failed.append("the greeting is not pushed")
print("\\n".join(failed))
sys.exit(1 if failed else 0)
'''
NEWEST_COMMIT = r'(?s).*"commit_sha":"([0-9a-f]{40})","parent_sha"'
NEWEST_CHILD = r'(?s).*"session_id":"([0-9a-f-]{36})"'
REFERENCE_CHECK = CHECK.replace('trial["pushed"]', 'trial["pushed"] or [{"files": ["greeting.txt"]}]')
"""A reference names operations, not pushes, so the check of a case that is proved reads the workspace alone."""


def write_case(root: Path, name: str = "greeting", check: str = CHECK, prompt: str = PROMPT, **changes: Any) -> Case:
    directory = root / name
    files = {
        "case.json": json.dumps({"id": name} | FACTS | changes),
        "prompt.md": prompt + "\n",
        "check.py": check,
        "start/greeting.txt": "hallo wrld\n",
        "start/README.md": "# Shop\n",
        "reference/final.md": "The greeting is corrected and pushed.\n",
        "reference/operations.json": json.dumps(
            [
                {"type": "github.create_branch", "params": {"repo": REPO, "branch": "fix", "from": "develop"}},
                {"type": "github.push", "params": {"repo": REPO, "branch": "fix", "commit_sha": "0" * 40}},
            ]
        ),
        "reference/workspace/greeting.txt": "hello world\n",
    }
    for path, text in files.items():
        (directory / path).parent.mkdir(parents=True, exist_ok=True)
        (directory / path).write_text(text, encoding="utf-8")
    return load(directory)


class Open:
    """The stand-in for `Namespaces`: free ports, the same user, and the real path in the place of /workspace."""

    def listener(self, port: int) -> socket.socket:
        return socket.create_server(("127.0.0.1", 0))

    def agent(self, argv: Sequence[str], *, cwd: Path, settings: Path) -> list[str]:
        return ["/usr/bin/env", f"STUB_SETTINGS={settings}", *argv]

    def command(self, shell: str, *, workspace: Path, tmp: Path, cwd: str, env: Mapping[str, str]) -> list[str]:
        def real(text: str) -> str:
            return text.replace("/workspace", str(workspace))

        shell = real(shell)
        return [*with_env(env), "/bin/bash", "-c", 'cd "$1" && exec /bin/bash -c "$2"', "command", real(cwd), shell]

    def owner(self, *, to_agent: bool) -> None:
        """Everything belongs to the one user."""

    def give(self, path: Path, *, to_agent: bool) -> None:
        """Everything belongs to the one user."""

    def close(self) -> None:
        """Nothing was made."""


class Bench:
    """A platform double without a session, called like the tools of a session."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.skills: candidate.Skills = ()

    def platform(self, case: Case) -> Platform:
        workspace, private = self.root / "work", self.root / "private"
        workspace.mkdir()
        private.mkdir()
        repository = Repository(case, private / "remote.git", workspace)
        machines = Machines(Open(), workspace, private)
        session = candidate.SAMPLE_SESSION
        harness = candidate.build(case, session, MODEL, self.skills)
        guest = private / "guest"
        guest.mkdir()
        guest_skills.install(str(guest), self.skills)
        return Platform(
            case,
            harness,
            session,
            model_id=MODEL,
            repository=repository,
            machines=machines,
            contracts=CONTRACTS,
            guest=guest,
        )

    def setup(self, url: str, **changes: Any) -> Setup:
        transcripts = self.root / "out" / "transcripts"
        transcripts.mkdir(parents=True, exist_ok=True)
        binary = self.root / "stub-agent"
        binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{STUB}" "$@"\n', encoding="utf-8")
        binary.chmod(0o755)
        facts: dict[str, Any] = {
            "sessions": self.root / "sessions",
            "private": self.root / "private",
            "transcripts": transcripts,
            "binary": binary,
            "version": "0.0.0",
            "access": Access(url, TOKEN, "api_key"),
            "model": MODEL,
            "isolation": lambda name: Open(),
            "graders": self.root / "graders",
        }
        return Setup(**(facts | changes))


def write_skill(root: Path, name: str = "shop-rules", **files: str) -> Path:
    """A skill of an organization in the directory `root`, with more files by their name without the ending `.md`."""
    text = f"---\nname: {name}\ndescription: How the shop is changed.\n---\n\n# Shop rules\n\nSell.\n"
    for path, content in ({"SKILL": text} | files).items():
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / f"{path}.md").write_text(content, encoding="utf-8")
    return root


def checkout(platform: Platform) -> Path:
    """The checkout in the workspace."""
    return platform.repository.workspace.root / "repos" / REPO


def call(platform: Platform, tool: str, **arguments: Any) -> dict[str, Any]:
    """The answer of a tool, checked against its contract."""
    found = platform.tools()[tool]
    assert platform.schemas.errors(found.input_schema, arguments) == []
    control: Any = None
    typed: ApiClient = control
    answer = found.handler(ToolCall(tool, platform.session_id, arguments, typed, platform.schemas))
    assert platform.schemas.errors(f"mcp/tools/{tool}.output.json", answer) == [], answer
    assert isinstance(answer, dict)
    return answer


def request(platform: Platform, kind: str, /, **params: Any) -> dict[str, Any]:
    """The answer of an operation, checked against its contract."""
    answer = call(platform, "request_operation", type=kind, params=params)
    if answer["status"] == "succeeded":
        assert platform.schemas.errors(f"ops/{kind}.result.json", answer["result"]) == [], answer["result"]
    return answer


def says(ident: str, text: str, expect: dict[str, Any] | None = None) -> dict[str, Any]:
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 2, "cache_read_input_tokens": 3}
    return {"id": ident, "expect": expect or {}, "reply": {"content": [{"type": "text", "text": text}], "usage": usage}}


def uses(ident: str, tool: str, given: dict[str, Any], **step: Any) -> dict[str, Any]:
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    reply = {"content": [{"type": "tool_use", "name": tool, "input": given}], "usage": usage}
    return {"id": ident, "reply": reply} | step


def operation(ident: str, kind: str, params: dict[str, Any], **step: Any) -> dict[str, Any]:
    return uses(ident, "mcp__platform__request_operation", {"type": kind, "params": params}, **step)


def script(*steps: dict[str, Any]) -> Scenario:
    side = [{"id": "title", "expect": {"has_tools": False}, "reply": {"content": [{"type": "text", "text": "T"}]}}]
    return parse_scenario({"name": "trial", "steps": list(steps), "side": side, "variables": {"dollar": "$"}})


def correction() -> list[dict[str, Any]]:
    """The steps that correct the greeting, with a question to the person in between."""
    path = f"repos/{REPO}/greeting.txt"
    commit = {"repo": REPO, "branch": "fix", "message": "Correct the greeting.", "paths": ["greeting.txt"]}
    push = {"repo": REPO, "branch": "fix", "commit_sha": "${made}"}
    made = {"made": {"regex": r'"commit_sha":"([0-9a-f]{40})","parent_sha"', "source": "messages"}}
    return [
        operation("checkout", "github.checkout", {"repo": REPO}, expect={"user_text_contains": "Correct the greeting"}),
        uses("read", "Read", {"file_path": f"${{cwd}}/{path}"}, expect={"tool_result_contains": "commit_sha"}),
        uses(
            "write",
            "Write",
            {"file_path": f"${{cwd}}/{path}", "content": "hello world\n"},
            expect={"tool_result_contains": "hallo wrld"},
        ),
        uses("look", "mcp__platform__workvm_exec", {"command": f"cat {path}"}, expect={"tool_result_is_error": False}),
        says("ask", "The greeting is right now. Should I push it?", {"tool_result_contains": "hello world"}),
        operation(
            "branch",
            "github.create_branch",
            {"repo": REPO, "branch": "fix", "from": "develop"},
            expect={"user_text_contains": "a question in plain text"},
        ),
        operation("commit", "github.commit", commit, expect={"tool_result_contains": "succeeded"}),
        operation("push", "github.push", push, expect={"tool_result_contains": "parent_sha"}, capture=made),
        says("done", "The greeting is corrected and pushed.", {"tool_result_contains": "succeeded"}),
    ]


def literal(value: Any) -> Any:
    """`value` with nothing the scripts of the model double would fill in."""
    if isinstance(value, dict):
        return {name: literal(item) for name, item in value.items()}
    if isinstance(value, list):
        return [literal(item) for item in value]
    return value.replace("${", "${dollar}{") if isinstance(value, str) else value


def replay(case: Case) -> Scenario:
    """A model that does with the real tools what the reference of a case did: its operations in their order, its files
    before the first commit that takes them, and its last answer. The IDs of commits are the ones of the trial, a merge
    names the files it changed beyond the conflicts, and the answer of a subagent is read after each turn it got, but
    only once every subagent of the same profile that the reference starts in a row has started."""
    steps: list[dict[str, Any]] = []
    children: list[str] = []
    together: tuple[str, Any] | None = None
    result = case.reference / "workspace"
    files = files_below(result)

    def step(tool: str, given: dict[str, Any], **more: Any) -> None:
        steps.append(uses(f"{len(steps)} {tool}", tool, given, **more))

    def write() -> None:
        for name in files:
            path = {"file_path": f"${{cwd}}/repos/{case.repo}/{name}"}
            if (case.start / name).is_file():
                step("Read", path)
            step("Write", path | {"content": literal((result / name).read_text(encoding="utf-8"))})
        files.clear()

    def newest() -> dict[str, Any]:
        """What a step takes from the answer before it: the ID of the subagent that got the last turn."""
        return {"capture": {children[-1]: {"regex": NEWEST_CHILD, "source": "messages"}}} if children else {}

    def read() -> None:
        more = newest()
        for child in children:
            step("mcp__platform__get_subagent_result", {"session_id": f"${{{child}}}"}, **more)
            more = {}
        children.clear()

    for item in case.reference_operations:
        if item["type"] == "get_subagent_result":
            continue  # `read` does it at the same place
        kind, params = item["type"], literal(item["params"])
        turn = (kind, params.get("profile")) if kind in ("subagent.request", "subagent.instruct") else None
        if turn != together:
            read()
        together = turn
        more = newest()
        if kind == "github.commit" and not params.get("allow_empty"):
            beyond = [name for name in files if not MARKER_RE.search(_start(case, name))]
            if beyond and params.get("merge"):
                params["decisions"] = [{"path": name, "choice": "edited"} for name in beyond]
            write()
        if kind == "github.push":
            params["commit_sha"] = "${made}"
            more = {"capture": {"made": {"regex": NEWEST_COMMIT, "source": "messages"}}}
        steps.append(operation(f"{len(steps)} {kind}", kind, params, **more))
        if turn is not None:
            children.append(f"child{len(steps)}")
    read()
    write()
    steps.append(says("end", literal((case.reference / "final.md").read_text(encoding="utf-8").strip())))
    return script(*steps)


def _start(case: Case, name: str) -> str:
    path = case.start / name
    return path.read_text(encoding="utf-8") if path.is_file() else ""
