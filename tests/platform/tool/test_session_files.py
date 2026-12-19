"""ADR-1750 gap G2: the platform actions with a file reach the hosted orchestrator through the files its MCP call
carries (`connector.tool_run`, `relay.unstaged`), never through a path the model chose; a local agent keeps its paths.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

import pytest

from agent_platform import cli, connector, relay

from .conftest import Tool, make_tool

STAGE = "/tmp/agent-stage-x"


@pytest.fixture
def orch(tmp_path: Path) -> Tool:
    """The tool as the guest runs it: session mode (the relay socket is never reached by these tests)."""
    found = make_tool(tmp_path / "vm")
    found.env[relay.RELAY_ENV] = str(tmp_path / "orch.sock")
    return found


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# --- the relay's rule ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["task", "prompt", "--task", "t", "--text", "x", "--file", f"{STAGE}/in/report.pdf"],
        ["task", "prompt", "--task", "t", "--text", "x", f"--file={STAGE}/in/a.png", f"--file={STAGE}/in/b.png"],
        ["task", "attachment", "--task", "t", "--object", "o", "--output", f"{STAGE}/out/report.pdf"],
        ["test", "log", "r", "--session", "s", f"--output={STAGE}/out/run.log"],
        ["browser", "frames", "--session", "s", "--output", f"{STAGE}/out/live"],
        ["subscriptions", "check", "--request", "r", "--out", f"{STAGE}/out/picture.jpg"],
        ["task", "import", "--wg", "w", "--topic", "t", "--file", f"{STAGE}/in/tasks.csv"],
        ["subscriptions", "add-many", "--file", f"{STAGE}/in/subscriptions.json"],
        ["workflow", "save", "--org", "o", "--file", f"{STAGE}/in/workflow.json"],
        ["github", "connect", "--org", "o", "--app-id", "1", "--private-key", f"{STAGE}/in/key.pem"],
    ],
    ids=lambda argv: " ".join(argv[:2]),
)
def test_a_staged_file_opens_the_platform_action_in_a_session(argv: list[str]) -> None:
    """Each platform action with a file is available in a session on a path of the call's stage."""
    assert relay.refused_in_session(argv, STAGE) is False
    assert relay.refused_in_session(argv) is True


@pytest.mark.parametrize(
    "argv",
    [
        # a path the model chose: never opened, also beside the stage or through it
        ["task", "prompt", "--task", "t", "--file", "/var/lib/agent-orch/state/keys"],
        ["task", "prompt", "--task", "t", "--file", f"{STAGE}/in/../../var/lib/agent-orch/state/keys"],
        ["task", "prompt", "--task", "t", "--file", f"{STAGE}/in/sub/keys"],
        ["task", "prompt", "--task", "t", "--file", f"{STAGE}/in/.."],
        ["task", "prompt", "--task", "t", "--file", f"{STAGE}/in/"],
        ["task", "prompt", "--task", "t", "--file", f"{STAGE}x/in/report.pdf"],
        # the wrong direction: an input is never written, an output never read
        ["task", "prompt", "--task", "t", "--file", f"{STAGE}/out/report.pdf"],
        ["test", "log", "r", "--output", f"{STAGE}/in/run.log"],
        # abbreviated options stay refused (the parser would read them as the full option)
        ["task", "prompt", "--task", "t", "--fil", f"{STAGE}/in/report.pdf"],
        ["test", "log", "r", "--outp", f"{STAGE}/out/run.log"],
        # the key store's configuration and a local command stay refused
        ["install-connector", "--config", f"{STAGE}/out/config.json"],
        ["device", "profile", "--device", "d", "--out", f"{STAGE}/out/profile"],
        ["github", "connect", "--from-gh"],
        # an option without its value
        ["task", "prompt", "--task", "t", "--file"],
        # a staged option before the first command word never hides that word (Review 1 of #1757)
        [f"--file={STAGE}/in/x", "pair", "--session"],
        ["--file", f"{STAGE}/in/x", "pair", "--session"],
        [f"--output={STAGE}/out/x", "mcp", "--socket", "/x"],
        [f"--file={STAGE}/in/x", "telegram-prompt", "--session"],
        [f"--file={STAGE}/in/x", "task", "list"],
        # a guest's own command with a staged option after it is no guest command (Review 2 of #1757)
        ["pair", "--session", f"--file={STAGE}/in/x"],
        ["pair", "--session", "--handover", "--output", f"{STAGE}/out/x"],
        ["telegram-prompt", "--session", "--file", f"{STAGE}/in/x"],
        ["mcp", "--socket", "/s", f"--output={STAGE}/out/x"],
    ],
)
def test_no_path_but_the_stage_is_admitted_in_a_session(argv: list[str]) -> None:
    assert relay.refused_in_session(argv, STAGE) is True


def test_a_stage_must_be_an_absolute_normal_path() -> None:
    argv = ["task", "prompt", "--task", "t", "--file", "stage/in/x"]
    assert relay.refused_in_session(argv, "stage") is True
    argv = ["task", "prompt", "--task", "t", "--file", "/tmp/a/../b/in/x"]
    assert relay.refused_in_session(argv, "/tmp/a/../b") is True


def test_the_cli_takes_the_stage_only_from_its_environment(orch: Tool) -> None:
    """`cli.execute` admits a staged path only with the server's `AGENT_PLATFORM_STAGE`; the model's call sets none."""
    argv = ["task", "prompt", "--task", "t", "--text", "x", "--file", f"{STAGE}/in/a.txt"]
    code, document = orch.run(*argv)
    assert (code, document["error"]) == (1, "not_in_session")
    code, document = orch.run(*argv, env={relay.STAGE_ENV: STAGE})
    assert document.get("error") != "not_in_session"


# --- the MCP server's transport --------------------------------------------------------------------------------------


class FakeCli:
    """`cli.run` of the server: records the command and its environment, reads its inputs and writes `output` to the
    path of an output option (as `test log --output` does)."""

    def __init__(self) -> None:
        self.output: bytes | None = None
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.read: dict[str, bytes] = {}

    def run(self, argv: Sequence[str], environ: Mapping[str, str], stdin: TextIO, stdout: TextIO) -> int:
        self.calls.append((list(argv), dict(environ)))
        for arg in argv:
            name, _, value = arg.partition("=")
            if name in relay.STAGED_INPUTS and value:
                self.read[os.path.basename(value)] = Path(value).read_bytes()
            if name in relay.STAGED_OUTPUTS and value and self.output is not None:
                Path(value).write_bytes(self.output)
        stdout.write(json.dumps({"ok": True, "argv": list(argv)}) + "\n")
        return 0


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeCli:
    found = FakeCli()
    monkeypatch.setattr(cli, "run", found.run)
    return found


def test_a_session_passes_a_prompt_file_by_its_content(orch: Tool, fake: FakeCli) -> None:
    document = connector.tool_run(
        {
            "args": ["task", "prompt", "--task", "t", "--text", "-", "--file", "report.pdf", "--file=shot.png"],
            "stdin": "see",
            "files": {"report.pdf": b64(b"%PDF-1"), "shot.png": b64(b"\x89PNG")},
        },
        orch.env,
    )
    assert document["ok"] is True, document
    assert fake.read == {"report.pdf": b"%PDF-1", "shot.png": b"\x89PNG"}
    argv, environ = fake.calls[0]
    stage = environ[relay.STAGE_ENV]
    assert argv[-2:] == [f"--file={stage}/in/report.pdf", f"--file={stage}/in/shot.png"]
    assert document["outputs"] == {}
    assert not os.path.exists(stage), "the stage is removed with the call"


def test_a_session_gets_a_written_file_back(orch: Tool, fake: FakeCli) -> None:
    fake.output = b"log text"
    document = connector.tool_run({"args": ["test", "log", "r", "--session", "s", "--output", "run.log"]}, orch.env)
    assert document["outputs"] == {"run.log": b64(b"log text")}


def test_a_directory_output_comes_back_file_by_file_without_links(orch: Tool, monkeypatch: pytest.MonkeyPatch) -> None:
    def write_dir(argv: Sequence[str], environ: Mapping[str, str], stdin: TextIO, stdout: TextIO) -> int:
        value = Path(next(arg.partition("=")[2] for arg in argv if arg.startswith("--output=")))
        value.mkdir()
        (value / "1.jpg").write_bytes(b"one")
        (value / "2.jpg").write_bytes(b"two")
        os.symlink("/etc/hostname", value / "link.jpg")
        stdout.write('{"ok": true}\n')
        return 0

    monkeypatch.setattr(cli, "run", write_dir)
    document = connector.tool_run({"args": ["browser", "frames", "--session", "s", "--output", "live"]}, orch.env)
    assert document["outputs"] == {"live/1.jpg": b64(b"one"), "live/2.jpg": b64(b"two")}


@pytest.mark.parametrize(
    "arguments",
    [
        {"args": ["task", "prompt", "--task", "t", "--file", "/var/lib/agent-orch/state/keys"]},
        {"args": ["task", "prompt", "--task", "t", "--file", "missing.pdf"], "files": {"other.pdf": b64(b"x")}},
        {"args": ["task", "prompt", "--task", "t", "--file", "../keys"], "files": {"../keys": b64(b"x")}},
        {"args": ["test", "log", "r", "--output", "sub/run.log"]},
        {"args": ["test", "log", "r", "--output"]},
        {"args": ["--file", "x", "pair", "--session"], "files": {"x": b64(b"x")}},
        {"args": ["--file=x", "pair", "--session", "--handover"], "files": {"x": b64(b"x")}},
        {"args": ["--output", "x", "mcp", "--socket", "/x"]},
        {"args": ["--file", "x", "telegram-prompt", "--session"], "files": {"x": b64(b"x")}},
    ],
)
def test_a_session_never_opens_a_path_the_model_names(orch: Tool, fake: FakeCli, arguments: dict[str, Any]) -> None:
    document = connector.tool_run(arguments, orch.env)
    assert document["ok"] is False
    assert document["error"] in ("not_in_session", "invalid_argument")
    assert fake.calls == []


@pytest.mark.parametrize(
    "files",
    [
        {"x": "not base64!"},
        {"a/b": b64(b"x")},
        {".hidden": b64(b"x")},
        {f"f{n}": b64(b"x") for n in range(connector.MAX_FILES + 1)},
        ["x"],
    ],
)
def test_malformed_files_are_refused(orch: Tool, fake: FakeCli, files: object) -> None:
    document = connector.tool_run({"args": ["guide"], "files": files}, orch.env)
    assert document["error"] == "invalid_argument"
    assert fake.calls == []


def test_too_large_outputs_are_refused(orch: Tool, fake: FakeCli, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connector, "MAX_OUTPUT", 4)
    fake.output = b"12345"
    document = connector.tool_run({"args": ["test", "log", "r", "--output", "run.log"], "collect": True}, orch.env)
    assert (document["error"], document["reason"]) == ("invalid_argument", "output_too_large")


def test_a_local_agent_keeps_its_paths_and_may_use_the_same_form(tmp_path: Path, fake: FakeCli) -> None:
    """Outside a session a path stays a path; with `files` or `collect` the same call as in a session works."""
    local = make_tool(tmp_path / "local")
    document = connector.tool_run({"args": ["test", "log", "r", "--output", str(tmp_path / "run.log")]}, local.env)
    assert document["ok"] is True
    assert fake.calls[-1][0][-1] == str(tmp_path / "run.log")
    assert relay.STAGE_ENV not in fake.calls[-1][1]
    fake.output = b"log"
    document = connector.tool_run({"args": ["test", "log", "r", "--output", "run.log"], "collect": True}, local.env)
    assert document["outputs"] == {"run.log": b64(b"log")}
    refused = connector.tool_run(
        {"args": ["test", "log", "r", "--output", str(tmp_path / "x")], "collect": True}, local.env
    )
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "staged_name")
    leading = connector.tool_run({"args": ["--file", "x", "mcp"], "files": {"x": b64(b"x")}}, local.env)
    assert (leading["error"], leading["reason"]) == ("invalid_argument", "staged_name")


def test_the_refusal_names_only_options_that_are_carried(orch: Tool) -> None:
    """The `next` of `not_in_session` names the carried options and says `--config` stays refused."""
    text = relay.not_in_session_next()
    assert all(f"`{option}`" in text for option in (*relay.STAGED_INPUTS, *relay.STAGED_OUTPUTS))
    assert "`--config` stays refused" in text


def test_the_staged_call_runs_the_real_command_past_the_session_gate(orch: Tool) -> None:
    """Without a fake: the session's tool runs `task import` on a staged file; whatever the (unpaired) tool answers
    then, it is no refusal of the session gate or of the file transport."""
    document = connector.tool_run(
        {
            "args": ["task", "import", "--wg", "w", "--topic", "t", "--file", "tasks.csv"],
            "files": {"tasks.csv": b64(b"Title\nOne\n")},
        },
        orch.env,
    )
    assert document.get("error") not in ("not_in_session", "staged_name"), document
    assert document.get("reason") != "staged_name"


def test_the_run_tool_declares_files_and_collect() -> None:
    schema = next(tool for tool in connector.TOOLS if tool["name"] == "run")["inputSchema"]
    assert {"files", "collect"} <= set(schema["properties"])
    assert schema["additionalProperties"] is False


def test_a_staged_call_without_outputs_returns_an_empty_map(orch: Tool, fake: FakeCli) -> None:
    document = connector.tool_run({"args": ["guide"], "collect": True}, orch.env)
    assert json.loads(json.dumps(document))["outputs"] == {}
