"""U-RUN-workvm journal: handler `workvm.call` (13-work-vm.md section 3; contracts/changes/KOR-29.md).

`parse` is checked rule by rule against the closed argument rules (and the rule key sets against
`contracts/mcp/objects.json`); `Calls` answers through a fake guest client with `answer_pending` (failures injected)
and a fake `WorkVms`; the handler gets a fake journal that resolves the session.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.errors import RunnerError
from agent_runner.guestlink.client import JournalRecord
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.mac.manager import NO_STOCK
from agent_runner.sessions.journal import JournalRecordInvalid
from agent_runner.sessions.moving import MOVING
from agent_runner.sessions.records import LocalSession
from agent_runner.vm.records import VmRow
from agent_runner.workvm import journal, runfiles
from agent_runner.workvm.browser_rules import BROWSER_RULES
from agent_runner.workvm.journal import Calls
from agent_runner.workvm.manager import NOT_ENABLED, CallFailed, WorkVms

ROOT = Path(__file__).resolve().parents[4]
PENDING = "0192f3a4-5b6c-7d8e-9f01-23456789abcd"
JOB = "j-0123456789ab"
SESSION_A = "0192f3a4-0000-7000-8000-00000000000a"
TASK = "0192f3a4-0000-7000-8000-0000000000aa"
SESSION_B = "0192f3a4-0000-7000-8000-00000000000b"
Json = dict[str, Any]


def pending(n: int) -> str:
    return f"0192f3a4-5b6c-7d8e-9f01-{n:012x}"


def session(session_id: str = SESSION_A) -> LocalSession:
    return cast(LocalSession, SimpleNamespace(id=session_id, task_id=TASK, parent_id=None, depth=0))


VM = cast(VmRow, SimpleNamespace(id="vm-0a1b2c3d"))


# -- contracts ---------------------------------------------------------------------------------------------------


def resolve(definition: Json, base: Path) -> Json:
    ref = definition.get("$ref")
    if ref is None:
        return definition
    file, _, pointer = str(ref).partition("#")
    path = (base.parent / file).resolve() if file else base
    document = json.loads(path.read_text(encoding="utf-8"))
    target = document
    for part in pointer.strip("/").split("/"):
        target = target[part]
    return resolve(target, path)


def workvm_tools() -> dict[str, Path]:
    """The tools of `contracts/mcp/INDEX.json` answered through `workvm.call`, with their input schema files."""
    contracts = ROOT / "contracts"
    index = json.loads((contracts / "mcp" / "INDEX.json").read_text(encoding="utf-8"))
    return {entry["tool"]: contracts / entry["input"] for entry in index["tools"] if entry.get("via") == journal.KIND}


def test_rules_match_the_contracts() -> None:
    tools = workvm_tools()
    assert "workvm_browse" in tools
    assert "browser_navigate" in tools
    assert set(tools) == set(journal.TOOL_RULES) == set(journal.RULES) | set(BROWSER_RULES)
    path = ROOT / "contracts" / "mcp" / "objects.json"
    defs = json.loads(path.read_text(encoding="utf-8"))["$defs"]
    assert {name.removeprefix("input_") for name in defs if name.startswith("input_workvm_")} == set(journal.RULES)
    assert {name.removeprefix("input_") for name in defs if name.startswith("input_browser_")} == set(BROWSER_RULES)
    for tool, (fields, required) in journal.TOOL_RULES.items():
        schema = resolve(json.loads(tools[tool].read_text(encoding="utf-8")), tools[tool])
        assert schema == resolve(defs[f"input_{tool}"], path), tool
        assert schema["additionalProperties"] is False, tool
        assert set(schema.get("properties", {})) == set(fields), tool
        assert set(schema.get("required", [])) == required, tool


# -- parse -------------------------------------------------------------------------------------------------------


def body(tool: str, arguments: object, **changes: object) -> Json:
    value: Json = {"pending_id": PENDING, "tool": tool, "arguments": arguments}
    value.update(changes)
    return value


ENV_64 = [{"name": f"V{i}", "value": "x"} for i in range(64)]

ACCEPTED: list[tuple[str, Json]] = [
    ("workvm_exec", {"command": "x"}),
    ("workvm_exec", {"command": "a" * 65536}),
    (
        "workvm_exec",
        {
            "command": "make",
            "cwd": "/",
            "env": ENV_64,
            "stdin": "",
            "timeout_seconds": 1,
            "wait_seconds": 0,
            "sync": "to_vm",
        },
    ),
    (
        "workvm_exec",
        {
            "command": "make",
            "cwd": "/" + "a" * 4095,
            "env": [{"name": "_a" + "B" * 126, "value": "v" * 32768}],
            "stdin": "s" * 1048576,
            "timeout_seconds": 604800,
            "wait_seconds": 30,
            "sync": "none",
        },
    ),
    ("workvm_exec", {"command": "x", "env": []}),
    ("workvm_output", {"job_id": JOB}),
    ("workvm_output", {"job_id": JOB, "offset": 0, "limit": 1, "wait_seconds": 0}),
    ("workvm_output", {"job_id": JOB, "offset": journal.MAX_SAFE, "limit": 32768, "wait_seconds": 30}),
    ("workvm_kill", {"job_id": JOB}),
    *[("workvm_kill", {"job_id": JOB, "signal": signal}) for signal in ("TERM", "INT", "HUP", "KILL")],
    ("workvm_status", {}),
    ("workvm_status", {"target": "mac"}),
    ("workvm_exec", {"command": "xcodebuild -version", "target": "mac"}),
    ("workvm_output", {"job_id": JOB, "target": "vm"}),
    ("workvm_kill", {"job_id": JOB, "target": "mac"}),
    ("workvm_sync", {"direction": "from_vm", "path": "build", "target": "mac"}),
    ("workvm_sync", {"direction": "to_vm"}),
    ("workvm_sync", {"direction": "from_vm", "path": "src/a b.py"}),
    ("workvm_sync", {"direction": "from_vm", "path": "a" * 4096}),
    ("workvm_sync", {"direction": "from_run", "path": "out", "run_id": "tr-0123456789ab"}),
    ("workvm_browse", {"url": "https://example.com/"}),
    ("workvm_browse", {"url": "http://a"}),
    ("workvm_browse", {"url": "https://example.com/" + "a" * (4096 - 20)}),
    *[("workvm_browse", {"url": "https://example.com/", "action": action}) for action in ("read", "screenshot")],
    (
        "workvm_browse",
        {
            "url": "https://example.com/form?q=1#x",
            "action": "fill",
            "selector": "s" * 1024,
            "text": "t" * 65536,
            "wait_ms": 30000,
            "path": "shots/a b.png",
        },
    ),
    (
        "workvm_browse",
        {"url": "https://example.com/", "action": "click", "selector": "#ok", "text": "", "wait_ms": 0},
    ),
    ("workvm_browse", {"url": "https://example.com/", "path": "a" * 4096}),
]


URL = "https://example.com/"
ACCEPTED += [
    ("browser_navigate", {"url": URL, "wait_until": "networkidle", "snapshot": False}),
    ("browser_navigate", {"history": "reload"}),
    ("browser_navigate", {"query": "q" * 512}),
    ("browser_snapshot", {}),
    ("browser_click", {"target": "e12", "double": True, "button": "right"}),
    ("browser_click", {"x": 0, "y": 799}),
    ("browser_click", {"x": 1279, "y": 0, "snapshot": True}),
    ("browser_hover", {"target": "s" * 1024}),
    ("browser_type", {"target": "e1", "text": "", "submit": True, "clear": False}),
    ("browser_select", {"target": "e1", "values": ["v" * 1024] * 64}),
    ("browser_press", {"key": "Control+A"}),
    ("browser_scroll", {}),
    ("browser_scroll", {"target": "e1", "dy": -100000}),
    ("browser_wait", {"text": "a", "timeout_ms": 20000}),
    ("browser_wait", {"gone": "a"}),
    ("browser_wait", {"url": "/done"}),
    ("browser_wait", {"ms": 0}),
    ("browser_evaluate", {"expression": "document.title"}),
    ("browser_upload", {"target": "e1", "paths": ["a"] * 16}),
    ("browser_dialog", {"action": "dismiss", "text": ""}),
    ("browser_tabs", {"action": "new", "url": URL, "index": 63}),
    ("browser_download", {"target": "e1", "path": "out/a.pdf"}),
    ("browser_download", {"url": URL}),
    ("browser_screenshot", {}),
    ("browser_screenshot", {"path": "a.png", "full_page": True, "snapshot": False}),
]


@pytest.mark.parametrize(("tool", "arguments"), ACCEPTED)
def test_parse_accepts_valid_calls(tool: str, arguments: Json) -> None:
    assert journal.parse(body(tool, arguments)) == (PENDING, tool, arguments)


REFUSED_ARGUMENTS: list[tuple[str, Json]] = [
    ("workvm_exec", {"command": "x", "target": "macbook"}),
    ("workvm_status", {"target": None}),
    ("workvm_browse", {"url": "https://example.com/", "target": "mac"}),
    (
        "workvm_exec",
        {},
    ),
    ("workvm_exec", {"command": ""}),
    ("workvm_exec", {"command": "a" * 65537}),
    ("workvm_exec", {"command": 5}),
    ("workvm_exec", {"command": "x", "unknown": 1}),
    ("workvm_exec", {"command": "x", "cwd": "relative"}),
    ("workvm_exec", {"command": "x", "cwd": "/a\nb"}),
    ("workvm_exec", {"command": "x", "cwd": "/a\x7f"}),
    ("workvm_exec", {"command": "x", "cwd": "/" + "a" * 4096}),
    ("workvm_exec", {"command": "x", "cwd": 5}),
    ("workvm_exec", {"command": "x", "env": {"A": "1"}}),
    ("workvm_exec", {"command": "x", "env": [*ENV_64, {"name": "X", "value": ""}]}),
    ("workvm_exec", {"command": "x", "env": ["A=1"]}),
    ("workvm_exec", {"command": "x", "env": [{"name": "A"}]}),
    ("workvm_exec", {"command": "x", "env": [{"name": "A", "value": "1", "extra": 1}]}),
    ("workvm_exec", {"command": "x", "env": [{"name": 1, "value": "1"}]}),
    ("workvm_exec", {"command": "x", "env": [{"name": "1A", "value": "1"}]}),
    ("workvm_exec", {"command": "x", "env": [{"name": "A-B", "value": "1"}]}),
    ("workvm_exec", {"command": "x", "env": [{"name": "A" * 129, "value": "1"}]}),
    ("workvm_exec", {"command": "x", "env": [{"name": "A", "value": "v" * 32769}]}),
    ("workvm_exec", {"command": "x", "env": [{"name": "A", "value": 1}]}),
    ("workvm_exec", {"command": "x", "stdin": "s" * 1048577}),
    ("workvm_exec", {"command": "x", "stdin": None}),
    ("workvm_exec", {"command": "x", "timeout_seconds": 0}),
    ("workvm_exec", {"command": "x", "timeout_seconds": 604801}),
    ("workvm_exec", {"command": "x", "timeout_seconds": True}),
    ("workvm_exec", {"command": "x", "timeout_seconds": 1.0}),
    ("workvm_exec", {"command": "x", "wait_seconds": -1}),
    ("workvm_exec", {"command": "x", "wait_seconds": 31}),
    ("workvm_exec", {"command": "x", "sync": "from_vm"}),
    ("workvm_exec", {"command": "x", "sync": ["to_vm"]}),
    ("workvm_output", {}),
    ("workvm_output", {"job_id": "j-0123"}),
    ("workvm_output", {"job_id": 5}),
    ("workvm_output", {"job_id": JOB, "offset": -1}),
    ("workvm_output", {"job_id": JOB, "offset": journal.MAX_SAFE + 1}),
    ("workvm_output", {"job_id": JOB, "limit": 0}),
    ("workvm_output", {"job_id": JOB, "limit": 32769}),
    ("workvm_output", {"job_id": JOB, "wait_seconds": 31}),
    ("workvm_output", {"job_id": JOB, "signal": "TERM"}),
    ("workvm_kill", {}),
    ("workvm_kill", {"job_id": "J-0123456789AB"}),
    ("workvm_kill", {"job_id": None}),
    ("workvm_kill", {"job_id": JOB, "signal": "USR1"}),
    ("workvm_kill", {"job_id": JOB, "signal": "term"}),
    ("workvm_status", {"verbose": True}),
    ("workvm_sync", {}),
    ("workvm_sync", {"path": "a"}),
    ("workvm_sync", {"direction": "none"}),
    ("workvm_sync", {"direction": "to_vm", "path": ""}),
    ("workvm_sync", {"direction": "to_vm", "path": "/abs"}),
    ("workvm_sync", {"direction": "to_vm", "path": "a\x01b"}),
    ("workvm_sync", {"direction": "to_vm", "path": "a" * 4097}),
    ("workvm_sync", {"direction": "to_vm", "path": 5}),
    ("workvm_sync", {"direction": "from_run", "path": "out", "run_id": "j-0123456789ab"}),
    ("workvm_sync", {"direction": "from_run", "path": "out", "run_id": 5}),
    (
        "workvm_browse",
        {},
    ),
    ("workvm_browse", {"action": "read"}),
    ("workvm_browse", {"url": 5}),
    ("workvm_browse", {"url": "ftp://example.com/"}),
    ("workvm_browse", {"url": "https://"}),
    ("workvm_browse", {"url": "https://exa mple.com/"}),
    ("workvm_browse", {"url": "https://example.com/\x7f"}),
    ("workvm_browse", {"url": "https://example.com/\n"}),
    ("workvm_browse", {"url": "HTTPS://example.com/"}),
    ("workvm_browse", {"url": "https://example.com/" + "a" * (4097 - 20)}),
    ("workvm_browse", {"url": "https://example.com/", "action": "submit"}),
    ("workvm_browse", {"url": "https://example.com/", "action": None}),
    ("workvm_browse", {"url": "https://example.com/", "selector": ""}),
    ("workvm_browse", {"url": "https://example.com/", "selector": "s" * 1025}),
    ("workvm_browse", {"url": "https://example.com/", "selector": 1}),
    ("workvm_browse", {"url": "https://example.com/", "text": "t" * 65537}),
    ("workvm_browse", {"url": "https://example.com/", "text": ["t"]}),
    ("workvm_browse", {"url": "https://example.com/", "wait_ms": -1}),
    ("workvm_browse", {"url": "https://example.com/", "wait_ms": 30001}),
    ("workvm_browse", {"url": "https://example.com/", "wait_ms": False}),
    ("workvm_browse", {"url": "https://example.com/", "wait_ms": 1.5}),
    ("workvm_browse", {"url": "https://example.com/", "path": ""}),
    ("workvm_browse", {"url": "https://example.com/", "path": "/abs"}),
    ("workvm_browse", {"url": "https://example.com/", "path": "a" * 4097}),
    ("workvm_browse", {"url": "https://example.com/", "direction": "to_vm"}),
]


REFUSED_ARGUMENTS += [
    ("browser_navigate", {}),
    ("browser_navigate", {"url": URL, "history": "back"}),
    ("browser_navigate", {"url": URL, "query": "q"}),
    ("browser_navigate", {"url": "ftp://a"}),
    ("browser_navigate", {"history": "up"}),
    ("browser_navigate", {"query": ""}),
    ("browser_navigate", {"query": "q" * 513}),
    ("browser_navigate", {"url": URL, "wait_until": "idle"}),
    ("browser_navigate", {"url": URL, "snapshot": 1}),
    ("browser_snapshot", {"snapshot": False}),
    ("browser_click", {}),
    ("browser_click", {"target": "e1", "x": 1, "y": 1}),
    ("browser_click", {"x": 1}),
    ("browser_click", {"y": 1}),
    ("browser_click", {"x": 1280, "y": 0}),
    ("browser_click", {"x": 0, "y": 800}),
    ("browser_click", {"target": ""}),
    ("browser_click", {"target": "e1", "button": "back"}),
    ("browser_hover", {}),
    ("browser_type", {"target": "e1"}),
    ("browser_type", {"target": "e1", "text": "t" * 65537}),
    ("browser_select", {"target": "e1", "values": []}),
    ("browser_select", {"target": "e1", "values": ["v"] * 65}),
    ("browser_select", {"target": "e1", "values": ["v" * 1025]}),
    ("browser_select", {"target": "e1", "values": "v"}),
    ("browser_press", {"key": ""}),
    ("browser_press", {"key": "k" * 65}),
    ("browser_scroll", {"dy": 100001}),
    ("browser_wait", {}),
    ("browser_wait", {"timeout_ms": 5}),
    ("browser_wait", {"ms": 20001}),
    ("browser_wait", {"text": ""}),
    ("browser_wait", {"url": "u" * 4097}),
    ("browser_evaluate", {"expression": ""}),
    ("browser_upload", {"target": "e1", "paths": []}),
    ("browser_upload", {"target": "e1", "paths": ["a"] * 17}),
    ("browser_upload", {"target": "e1", "paths": ["/abs"]}),
    ("browser_dialog", {"action": "ok"}),
    ("browser_dialog", {"action": "accept", "text": "t" * 4097}),
    ("browser_tabs", {"action": "close", "index": 64}),
    ("browser_tabs", {"action": "move"}),
    ("browser_download", {}),
    ("browser_download", {"target": "e1", "url": URL}),
    ("browser_download", {"url": URL, "path": "/abs"}),
    ("browser_screenshot", {"full_page": "yes"}),
]


@pytest.mark.parametrize(("tool", "arguments"), REFUSED_ARGUMENTS)
def test_parse_refuses_invalid_arguments(tool: str, arguments: Json) -> None:
    with pytest.raises(JournalRecordInvalid) as caught:
        journal.parse(body(tool, arguments))
    assert caught.value.kind == journal.KIND


@pytest.mark.parametrize(
    "record",
    [
        {"pending_id": PENDING, "tool": "workvm_status"},
        body("workvm_status", {}, extra=1),
        body("workvm_status", {}, pending_id=5),
        body("workvm_status", {}, pending_id=PENDING.upper()),
        body("workvm_status", {}, pending_id="not-a-uuid"),
        {"pending_id": PENDING, "tool": 5, "arguments": {}},
        {"pending_id": PENDING, "tool": "workvm_reboot", "arguments": {}},
        body("workvm_status", []),
        body("workvm_status", None),
        body("workvm_exec", {"command": "a\x00b"}),
        body("workvm_exec", {"command": "a\udc80"}),
    ],
)
def test_parse_refuses_invalid_bodies(record: Json) -> None:
    with pytest.raises(JournalRecordInvalid):
        journal.parse(record)


# -- Calls -------------------------------------------------------------------------------------------------------


@dataclass
class FakeClient:
    env: FakeEnv

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def answer_pending(self, pending_id: str, answer: Mapping[str, Any]) -> None:
        self.env.attempts.append((pending_id, dict(answer)))
        if self.env.answer_errors:
            raise self.env.answer_errors.pop(0)
        self.env.answers.append((pending_id, dict(answer)))


@dataclass
class FakeEnv:
    context: Any = field(default_factory=SimpleNamespace)
    answers: list[tuple[str, Json]] = field(default_factory=list)
    attempts: list[tuple[str, Json]] = field(default_factory=list)
    answer_errors: list[BaseException] = field(default_factory=list)
    client_errors: list[BaseException] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    vms: list[Any] = field(default_factory=list)

    async def client(self, vm: Any) -> FakeClient:
        self.vms.append(vm)
        if self.client_errors:
            raise self.client_errors.pop(0)
        return FakeClient(self)

    def log(self, line: str) -> None:
        self.lines.append(line)

    def wall(self) -> float:
        return 1_000.0


@dataclass
class FakeWorkVms:
    outcome: Callable[[str, Mapping[str, Any]], Awaitable[Json]] | None = None
    calls: list[tuple[Any, str, str, Json]] = field(default_factory=list)

    async def call(self, env: Any, session: LocalSession, tool: str, arguments: Mapping[str, Any]) -> Json:
        self.calls.append((env, session.id, tool, dict(arguments)))
        if self.outcome is None:
            return {"tool": tool}
        return await self.outcome(tool, arguments)


def calls_with(workvms: FakeWorkVms | None, browsers: FakeWorkVms | None = None) -> Calls:
    return Calls(cast(WorkVms, workvms), cast(Any, browsers))


@pytest.fixture(autouse=True)
def no_browsers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(journal, "browsers_for", lambda context: None)
    monkeypatch.setattr(journal, "macs_for", lambda context: None)


def test_a_call_with_target_mac_goes_to_the_dedicated_mac_without_the_target() -> None:
    env, workvms, macs = FakeEnv(), FakeWorkVms(), FakeWorkVms()
    calls = Calls(cast(WorkVms, workvms), None, cast(Any, macs))
    answer = answer_of(calls, env, "workvm_kill", {"job_id": JOB, "target": "mac"})
    assert answer == {"status": "ok", "result": {"tool": "workvm_kill"}}
    assert (workvms.calls, macs.calls) == ([], [(env, SESSION_A, "workvm_kill", {"job_id": JOB})])


def test_a_call_with_target_vm_goes_to_the_work_vm_without_the_target() -> None:
    env, workvms, macs = FakeEnv(), FakeWorkVms(), FakeWorkVms()
    answer_of(Calls(cast(WorkVms, workvms), None, cast(Any, macs)), env, "workvm_status", {"target": "vm"})
    assert (workvms.calls, macs.calls) == ([(env, SESSION_A, "workvm_status", {})], [])


@pytest.mark.parametrize("target", [{}, {"target": "vm"}, {"target": "mac"}])
def test_the_files_of_a_test_run_ask_no_machine(monkeypatch: pytest.MonkeyPatch, target: Json) -> None:
    """`from_run` and a `run_id` with another direction go to `runfiles`, whatever `target` says (ADR-4574)."""
    asked: list[Any] = []

    async def bring(deps: Any, files: Any, env: Any, local: Any, arguments: Json) -> Json:
        asked.append((deps, files, env, local.id, arguments))
        if arguments["direction"] == "to_vm":
            raise CallFailed("params_invalid", "No.")
        return {"direction": "from_run"}

    monkeypatch.setattr(runfiles, "bring", bring)
    macs, workvms = FakeWorkVms(), SimpleNamespace(deps="deps")

    def dispatcher() -> Calls:  # one per call: `answer_of` names the same pending call each time, taken only once
        return Calls(cast(WorkVms, workvms), None, cast(Any, macs), lambda: cast(Any, "kept"))

    given = {"direction": "from_run", "path": "out", "run_id": "tr-0123456789ab"}
    assert answer_of(dispatcher(), FakeEnv(), "workvm_sync", {**given, **target}) == {
        "status": "ok",
        "result": {"direction": "from_run"},
    }
    answer = answer_of(dispatcher(), FakeEnv(), "workvm_sync", {**given, **target, "direction": "to_vm"})
    assert answer["error"]["error"] == "params_invalid"
    assert [item[1] for item in asked] == ["kept", "kept"]
    assert asked[0][0] == "deps"
    assert asked[0][4] == given
    assert macs.calls == []


def test_the_files_of_a_test_run_without_a_store_of_them_are_unavailable() -> None:
    given = {"direction": "from_run", "path": "out", "run_id": "tr-0123456789ab"}
    for calls in (calls_with(FakeWorkVms()), Calls(cast(WorkVms, FakeWorkVms()), files=lambda: None), Calls(None)):
        assert answer_of(calls, FakeEnv(), "workvm_sync", given) == {
            "status": "error",
            "error": {"error": "unavailable", "message": NOT_ENABLED},
        }


def test_target_mac_without_dedicated_macs_and_its_failures() -> None:
    env = FakeEnv()
    assert answer_of(calls_with(FakeWorkVms()), env, "workvm_status", {"target": "mac"}) == {
        "status": "error",
        "error": {"error": "unavailable", "message": NO_STOCK},
    }

    async def fail(tool: str, arguments: Mapping[str, Any]) -> Json:
        raise CallFailed("not_found", "No dedicated Mac.")

    async def crash(tool: str, arguments: Mapping[str, Any]) -> Json:
        raise KeyError("secret-value")

    env = FakeEnv()
    failing = Calls(None, None, cast(Any, FakeWorkVms(fail)))
    assert answer_of(failing, env, "workvm_status", {"target": "mac"}) == {
        "status": "error",
        "error": {"error": "not_found", "message": "No dedicated Mac."},
    }
    env = FakeEnv()
    crashing = Calls(None, None, cast(Any, FakeWorkVms(crash)))
    assert answer_of(crashing, env, "workvm_status", {"target": "mac"}) == {
        "status": "error",
        "error": {"error": "unavailable", "message": "The call on the dedicated Mac failed. Try again."},
    }
    assert len(env.lines) == 1
    assert env.lines[0].startswith(
        f"runner.mac call_failed tool=workvm_status session_id={SESSION_A} error=KeyError at="
    )
    assert "secret-value" not in env.lines[0]


def test_a_browser_tool_goes_to_the_browsers() -> None:
    env, workvms, browsers = FakeEnv(), FakeWorkVms(), FakeWorkVms()
    answer = answer_of(calls_with(workvms, browsers), env, "browser_snapshot", {})
    assert answer == {"status": "ok", "result": {"tool": "browser_snapshot"}}
    assert (workvms.calls, browsers.calls) == ([], [(env, SESSION_A, "browser_snapshot", {})])
    env = FakeEnv()
    assert answer_of(calls_with(workvms), env, "browser_snapshot", {}) == {
        "status": "error",
        "error": {"error": "unavailable", "message": NOT_ENABLED},
    }


def test_a_browser_tool_keeps_its_element_target() -> None:
    env, workvms, browsers, macs = FakeEnv(), FakeWorkVms(), FakeWorkVms(), FakeWorkVms()
    calls = Calls(cast(WorkVms, workvms), cast(Any, browsers), cast(Any, macs))
    answer = answer_of(calls, env, "browser_click", {"target": "e12", "double": True})
    assert answer == {"status": "ok", "result": {"tool": "browser_click"}}
    assert browsers.calls == [(env, SESSION_A, "browser_click", {"target": "e12", "double": True})]
    env = FakeEnv()
    calls = Calls(cast(WorkVms, workvms), cast(Any, browsers), cast(Any, macs))
    answer_of(calls, env, "browser_type", {"target": "mac", "text": "x"})
    assert browsers.calls[-1] == (env, SESSION_A, "browser_type", {"target": "mac", "text": "x"})
    assert (workvms.calls, macs.calls) == ([], [])


def test_machine_names_the_work_vm_target_only() -> None:
    assert journal.machine("workvm_exec", {"command": "x", "target": "mac"}) == "mac"
    assert journal.machine("workvm_status", {"target": "vm"}) == "vm"
    assert journal.machine("workvm_status", {}) is None
    assert journal.machine("browser_click", {"target": "mac"}) is None
    assert journal.machine("browser_select", {"target": "e3", "values": ["a"]}) is None


async def settle(calls: Calls) -> None:
    while calls.tasks:
        await asyncio.gather(*list(calls.tasks))


def answer_of(calls: Calls, env: FakeEnv, tool: str = "workvm_status", arguments: Json | None = None) -> Json:
    async def run() -> None:
        task = calls.spawn(env, VM, session(), pending_id=PENDING, tool=tool, arguments=arguments or {})
        assert task is not None
        await settle(calls)

    asyncio.run(run())
    assert len(env.answers) == 1
    pending_id, answer = env.answers[0]
    assert pending_id == PENDING
    return answer


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    original = asyncio.sleep

    async def fast(delay: float, result: Any = None) -> Any:
        if delay:
            recorded.append(delay)
        return await original(0, result)

    monkeypatch.setattr(asyncio, "sleep", fast)
    return recorded


def test_without_workvms_every_call_is_unavailable() -> None:
    env = FakeEnv()
    assert answer_of(calls_with(None), env) == {
        "status": "error",
        "error": {
            "error": "unavailable",
            "message": NOT_ENABLED,
        },
    }
    assert env.vms == [VM]


def test_a_result_is_answered_ok() -> None:
    env, workvms = FakeEnv(), FakeWorkVms()
    calls = calls_with(workvms)
    assert answer_of(calls, env, "workvm_kill", {"job_id": JOB}) == {"status": "ok", "result": {"tool": "workvm_kill"}}
    assert workvms.calls == [(env, SESSION_A, "workvm_kill", {"job_id": JOB})]
    assert calls.running == {SESSION_A: 0}
    assert calls.tasks == set()


def test_call_failed_becomes_a_tool_error() -> None:
    async def fail(tool: str, arguments: Mapping[str, Any]) -> Json:
        raise CallFailed("not_found", "No work VM.")

    env = FakeEnv()
    assert answer_of(calls_with(FakeWorkVms(fail)), env) == {
        "status": "error",
        "error": {"error": "not_found", "message": "No work VM."},
    }
    assert env.lines == []


def test_an_unexpected_failure_is_unavailable_and_logged() -> None:
    async def crash(tool: str, arguments: Mapping[str, Any]) -> Json:
        raise KeyError("secret-value")

    env = FakeEnv()
    assert answer_of(calls_with(FakeWorkVms(crash)), env) == {
        "status": "error",
        "error": {"error": "unavailable", "message": "The work VM call failed. Try again."},
    }
    assert len(env.lines) == 1
    assert env.lines[0].startswith(
        f"runner.workvm call_failed tool=workvm_status session_id={SESSION_A} error=KeyError at="
    )
    assert "test_journal.py:" in env.lines[0]  # the place of the failure (`failplace.describe`)
    assert "secret-value" not in env.lines[0]


def test_a_refused_thread_is_named_in_the_failed_call() -> None:
    """2026-12-02: at the system's limit of threads every work VM call failed (`can't start new thread` in the child
    watcher of `asyncio.create_subprocess_exec`) and the log said only `error=RuntimeError`."""

    async def refused(tool: str, arguments: Mapping[str, Any]) -> Json:
        raise RuntimeError("can't start new thread")

    env = FakeEnv()
    assert answer_of(calls_with(FakeWorkVms(refused)), env)["error"]["error"] == "unavailable"
    assert env.lines[0].startswith(
        f"runner.workvm call_failed tool=workvm_status session_id={SESSION_A} error=RuntimeError"
        " reason=threads_exhausted at="
    )
    env = FakeEnv()
    on_mac = Calls(None, None, cast(Any, FakeWorkVms(refused)))
    assert answer_of(on_mac, env, "workvm_status", {"target": "mac"})["error"]["error"] == "unavailable"
    assert " error=RuntimeError reason=threads_exhausted at=" in env.lines[0]


def test_the_answer_is_retried_on_guest_errors(sleeps: list[float]) -> None:
    env = FakeEnv(
        answer_errors=[GuestError("guest_unreachable", "answer_pending")],
        client_errors=[RunnerError("vm_token_invalid")],
    )
    answer_of(calls_with(FakeWorkVms()), env)
    assert len(env.attempts) == 2
    assert env.lines == [
        f"runner.workvm answer_failed pending_id={PENDING} attempt=1 error=vm_token_invalid",
        f"runner.workvm answer_failed pending_id={PENDING} attempt=2 error=guest_unreachable",
    ]
    assert sleeps == [0.2, 0.4]


def test_the_answer_is_given_up_after_three_attempts(sleeps: list[float]) -> None:
    env = FakeEnv(answer_errors=[GuestError("guest_failed", "answer_pending") for _ in range(4)])
    calls = calls_with(FakeWorkVms())

    async def run() -> None:
        calls.spawn(env, VM, session(), pending_id=PENDING, tool="workvm_status", arguments={})
        await settle(calls)

    asyncio.run(run())
    assert env.answers == []
    assert len(env.attempts) == journal.ANSWER_ATTEMPTS == 3
    assert [line.split()[3] for line in env.lines] == ["attempt=1", "attempt=2", "attempt=3"]
    assert sleeps == [0.2, 0.4, pytest.approx(0.6)]


def test_a_late_answer_is_logged_once_and_never_sent_again(sleeps: list[float]) -> None:
    """2026-12-15: the guest had given up on the call (its pending call expired, `404 not_found`); the runner asked
    it three times more and logged each refusal as a failure."""
    env = FakeEnv(answer_errors=[GuestRefused("pending", 404, "not_found")])
    calls = calls_with(FakeWorkVms())

    async def run() -> None:
        calls.spawn(env, VM, session(), pending_id=PENDING, tool="workvm_exec", arguments={"command": "x"})
        await settle(calls)

    asyncio.run(run())
    assert (len(env.attempts), env.answers, sleeps) == (1, [], [])
    [line] = env.lines
    assert line.startswith(f"runner.workvm answer_late pending_id={PENDING} tool=workvm_exec seconds=")


def test_an_answer_already_given_ends_the_delivery(sleeps: list[float]) -> None:
    env = FakeEnv(answer_errors=[GuestRefused("pending", 409, "state_conflict")])
    calls = calls_with(FakeWorkVms())

    async def run() -> None:
        calls.spawn(env, VM, session(), pending_id=PENDING, tool="workvm_status", arguments={})
        await settle(calls)

    asyncio.run(run())
    assert (len(env.attempts), env.answers, env.lines, sleeps) == (1, [], [], [])


def test_an_answer_the_guest_refuses_is_replaced_by_a_tool_error_once(sleeps: list[float]) -> None:
    refusal = GuestRefused("pending", 400, "request_invalid", pointers=["/result/workvm"])
    env = FakeEnv(answer_errors=[refusal])
    assert answer_of(calls_with(FakeWorkVms()), env) == {
        "status": "error",
        "error": {"error": "unavailable", "message": journal.REFUSED},
    }
    assert env.attempts[0][1] == {"status": "ok", "result": {"tool": "workvm_status"}}
    assert env.lines == [
        f"runner.workvm answer_refused pending_id={PENDING} tool=workvm_status status=400 refusal=request_invalid"
        " pointers=/result/workvm"
    ]
    assert sleeps == []
    env = FakeEnv(answer_errors=[refusal, refusal])
    calls = calls_with(FakeWorkVms())

    async def run() -> None:
        calls.spawn(env, VM, session(), pending_id=PENDING, tool="workvm_status", arguments={})
        await settle(calls)

    asyncio.run(run())
    assert (len(env.attempts), env.answers, len(env.lines)) == (2, [], 2)  # the replacement is not replaced again


def test_a_refusal_after_the_last_retry_still_sends_its_replacement(sleeps: list[float]) -> None:
    """Review 2 of #1304: unreachable, unreachable, then `400 request_invalid` on the last attempt - the replacement is
    sent outside the attempts of an unreachable guest, so the session gets it instead of its time-out."""
    unreachable = GuestError("guest_unreachable", "answer_pending")
    refusal = GuestRefused("pending", 400, "request_invalid")
    env = FakeEnv(answer_errors=[unreachable, unreachable, refusal])
    assert answer_of(calls_with(FakeWorkVms()), env) == {
        "status": "error",
        "error": {"error": "unavailable", "message": journal.REFUSED},
    }
    assert len(env.attempts) == 4
    assert [line.split()[1] for line in env.lines] == ["answer_failed", "answer_failed", "answer_refused"]
    assert sleeps == [0.2, 0.4]


def test_a_call_that_outlasts_the_guests_wait_is_answered_in_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guest waits `wait_seconds` plus 5 s, at most 33 s, counted before the runner took the call: a call whose
    work goes on (a slow start, a slow store) is answered `timeout` within that time, its own result is not sent."""
    monkeypatch.setattr(journal, "GUEST_MAX", 0.15)
    monkeypatch.setattr(journal, "DELIVERY_S", 0.1)
    ended: list[str] = []

    async def slow(tool: str, arguments: Mapping[str, Any]) -> Json:
        await asyncio.sleep(0.3)
        ended.append(tool)
        return {"tool": tool}

    env = FakeEnv()
    calls = calls_with(FakeWorkVms(slow))
    assert answer_of(calls, env, "workvm_exec", {"command": "x"}) == {
        "status": "error",
        "error": {"error": "timeout", "message": journal.SLOW},
    }
    assert ended == ["workvm_exec"]  # the work went on to its end without its caller
    [line] = env.lines
    assert line.startswith(f"runner.workvm call_slow pending_id={PENDING} tool=workvm_exec seconds=")
    assert line.endswith(" error=none")
    assert (calls.running, calls.tasks) == ({SESSION_A: 0}, set())


_UNREACHABLE = GuestError("guest_unreachable", "answer_pending")


@pytest.mark.usefixtures("sleeps")
@pytest.mark.parametrize(
    ("errors", "handed_back"),
    [
        ([], 0),
        ([_UNREACHABLE], 0),
        ([_UNREACHABLE] * 3, 1),
        ([GuestRefused("pending", 404, "not_found")], 1),
        ([GuestRefused("pending", 409, "state_conflict")], 0),
        ([GuestRefused("pending", 400, "request_invalid")], 0),
    ],
    ids=["arrived", "arrived-later", "unreachable", "late", "answered", "refused"],
)
def test_a_tool_error_the_session_did_not_get_is_handed_back(errors: list[BaseException], handed_back: int) -> None:
    """Reviews of #4660: the work VMs judged by their own clock whether the session still heard an error."""
    kept: list[str] = []

    async def fail(tool: str, arguments: Mapping[str, Any]) -> Json:
        failed = CallFailed("unavailable", "The volume did not open.")
        failed.unheard = lambda: kept.append(tool)
        raise failed

    calls = calls_with(FakeWorkVms(fail))

    async def run() -> None:
        env = FakeEnv(answer_errors=list(errors))
        calls.spawn(env, VM, session(), pending_id=PENDING, tool="workvm_status", arguments={})
        await settle(calls)

    asyncio.run(run())
    assert kept == ["workvm_status"] * handed_back


def test_a_tool_error_after_the_answer_timeout_is_handed_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #4660: also one of the last second, in which the guest still waits but was answered already."""
    monkeypatch.setattr(journal, "GUEST_MAX", 0.3)
    monkeypatch.setattr(journal, "DELIVERY_S", 0.25)
    kept: list[str] = []

    async def fail(tool: str, arguments: Mapping[str, Any]) -> Json:
        await asyncio.sleep(0.1)
        failed = CallFailed("unavailable", "The volume did not open.")
        failed.unheard = lambda: kept.append(tool)
        raise failed

    assert answer_of(calls_with(FakeWorkVms(fail)), FakeEnv())["error"]["error"] == "timeout"
    assert kept == ["workvm_status"]


def test_an_answer_cancelled_while_it_waits_cancels_the_calls_work() -> None:
    """The daemon ends while a call waits for its work: the work ends with it, nothing is answered."""
    started, ended = asyncio.Event(), list[str]()

    async def forever(tool: str, arguments: Mapping[str, Any]) -> Json:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(tool)
        return {}

    env = FakeEnv()
    calls = calls_with(FakeWorkVms(forever))

    async def run() -> None:
        task = calls.spawn(env, VM, session(), pending_id=PENDING, tool="workvm_status", arguments={})
        assert task is not None
        await started.wait()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        for _ in range(5):  # the cancellation of the work reaches its innermost await
            await asyncio.sleep(0)

    asyncio.run(run())
    assert (ended, env.attempts, env.lines) == (["workvm_status"], [], [])
    assert (calls.running, calls.tasks) == ({SESSION_A: 0}, set())


def test_the_end_of_a_slow_call_names_how_it_ended() -> None:
    """`_slow_end` (a call answered `timeout`): its work ended, was cancelled or raised."""

    async def run() -> list[str]:
        env, calls = FakeEnv(), calls_with(FakeWorkVms())

        async def boom() -> None:
            raise RuntimeError("x")

        async def hang() -> None:
            await asyncio.Event().wait()

        failed = asyncio.ensure_future(boom())
        with contextlib.suppress(RuntimeError):
            await failed
        cancelled = asyncio.ensure_future(hang())
        await asyncio.sleep(0)
        cancelled.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cancelled
        for work in (failed, cancelled):
            calls.tasks.add(work)
            calls._slow_end(env, PENDING, "workvm_exec", work, begun=time.monotonic(), unheard=[])
        assert calls.tasks == set()
        return [line.split()[-1] for line in env.lines]

    assert asyncio.run(run()) == ["error=RuntimeError", "error=cancelled"]


def test_guest_waits_follows_the_guest() -> None:
    assert journal.guest_waits({"wait_seconds": True}) == 33.0  # no integer: the guest's default
    assert journal.guest_waits({}) == 33.0
    assert journal.guest_waits({"wait_seconds": 30}) == 33.0
    assert journal.guest_waits({"wait_seconds": 10}) == 15.0
    assert journal.guest_waits({"wait_seconds": 0}) == 5.0
    assert journal.guest_waits({"url": URL}) == 33.0  # a browser tool names no wait


def test_a_pending_call_is_taken_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(journal, "PENDING_MEMORY", 2)
    env, workvms = FakeEnv(), FakeWorkVms()
    calls = calls_with(workvms)

    async def run() -> list[bool]:
        taken = []
        for n in (1, 1, 2, 3, 2, 1):
            task = calls.spawn(env, VM, session(), pending_id=pending(n), tool="workvm_status", arguments={})
            taken.append(task is not None)
        await settle(calls)
        return taken

    # the third ID evicts the first, so a late repeat of the first is taken again; the second is still known
    assert asyncio.run(run()) == [True, False, True, True, False, True]
    assert list(calls.answered) == [pending(3), pending(1)]
    assert [pending_id for pending_id, _ in env.answers] == [pending(1), pending(2), pending(3), pending(1)]


def test_a_call_answered_elsewhere_is_taken_once_in_the_same_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Calls.elsewhere` takes a call like `spawn` (`Calls._take`): once, in the same bounded memory."""
    monkeypatch.setattr(journal, "PENDING_MEMORY", 2)
    env, workvms = FakeEnv(), FakeWorkVms()
    calls = calls_with(workvms)

    async def run() -> list[bool]:
        taken = []
        for n in (1, 1, 2, 3, 1):
            task = calls.elsewhere(env, VM, pending_id=pending(n), tool="workvm_status")
            taken.append(task is not None)
        again = calls.spawn(env, VM, session(), pending_id=pending(3), tool="workvm_status", arguments={})
        taken.append(again is not None)
        await settle(calls)
        return taken

    # the third ID evicts the first, which is then taken again; a call answered elsewhere is not run by `spawn`
    assert asyncio.run(run()) == [True, False, True, True, True, False]
    assert list(calls.answered) == [pending(3), pending(1)]
    assert workvms.calls == []
    assert [pending_id for pending_id, _ in env.answers] == [pending(1), pending(2), pending(3), pending(1)]


def test_calls_per_session_are_limited() -> None:
    release = asyncio.Event()

    async def blocked(tool: str, arguments: Mapping[str, Any]) -> Json:
        await release.wait()
        return {}

    env, workvms = FakeEnv(), FakeWorkVms(blocked)
    calls = calls_with(workvms)
    limit = journal.MAX_CALLS_PER_SESSION

    async def run() -> None:
        for n in range(limit + 1):
            calls.spawn(env, VM, session(), pending_id=pending(n), tool="workvm_status", arguments={})
        calls.spawn(env, VM, session(SESSION_B), pending_id=pending(100), tool="workvm_status", arguments={})
        for _ in range(5):
            await asyncio.sleep(0)
        assert env.answers == [
            (
                pending(limit),
                {
                    "status": "error",
                    "error": {
                        "error": "unavailable",
                        "message": "Too many work VM calls of this session run at once. Try again.",
                    },
                },
            )
        ]
        assert calls.running == {SESSION_A: limit, SESSION_B: 1}
        release.set()
        await settle(calls)

    asyncio.run(run())
    assert len(workvms.calls) == limit + 1
    assert calls.running == {SESSION_A: 0, SESSION_B: 0}
    assert sum(answer["status"] == "ok" for _, answer in env.answers) == limit + 1


# -- calls_for and the handler -----------------------------------------------------------------------------------


def test_calls_for_creates_once_per_context(monkeypatch: pytest.MonkeyPatch) -> None:
    workvms = FakeWorkVms()
    seen: list[Any] = []

    def workvms_for(context: Any) -> Any:
        seen.append(context)
        return workvms

    browsers = FakeWorkVms()
    monkeypatch.setattr(journal, "workvms_for", workvms_for)
    monkeypatch.setattr(journal, "browsers_for", lambda context: browsers)
    monkeypatch.setattr(journal, "macs_for", lambda context: None)
    context = SimpleNamespace(_workvm_calls="not calls")
    first = journal.calls_for(context)
    assert cast(Any, first.workvms) is workvms
    assert cast(Any, first.browsers) is browsers
    assert journal.calls_for(context) is first
    assert seen == [context]
    # the kept files of the daemon's test runs, looked up at a call
    monkeypatch.setattr(journal, "runs_of", lambda context, vms: SimpleNamespace(files=(context, vms)))
    assert first.files is not None
    assert cast(Any, first.files()) == (context, workvms)
    monkeypatch.setattr(journal, "workvms_for", lambda context: None)
    bare = journal.calls_for(SimpleNamespace())
    assert (bare.workvms, bare.files) == (None, None)


@dataclass
class FakeJournal:
    env: FakeEnv
    found: LocalSession | None
    vm: VmRow = field(default_factory=lambda: VM)
    records: list[JournalRecord] = field(default_factory=list)

    async def session(self, conn: Any, record: JournalRecord) -> LocalSession | None:
        self.records.append(record)
        return self.found


def record(record_body: Json) -> JournalRecord:
    return JournalRecord(
        seq=7, ts="2026-11-23T10:00:00.000Z", session_id=SESSION_A, kind=journal.KIND, body=record_body
    )


async def _no_profile(_conn: object, _session: object, _tool: str, _target: str | None = None) -> None:
    return None


def test_handler_answers_the_call_of_an_own_session(monkeypatch: pytest.MonkeyPatch) -> None:
    workvms = FakeWorkVms()
    monkeypatch.setattr(journal, "workvms_for", lambda context: workvms)
    # the profile check itself: tests/platform/runner/profiles
    monkeypatch.setattr(journal, "profile_check", SimpleNamespace(tool=_no_profile))
    monkeypatch.setattr(journal, "session_moving", _not_moving)  # the store read itself: tests/platform/runner/prompts
    env = FakeEnv()
    target = FakeJournal(env, session())
    entry = record(body("workvm_output", {"job_id": JOB}))

    async def run() -> None:
        await journal.HANDLERS[journal.KIND](target, cast(Any, None), entry)
        await settle(journal.calls_for(env.context))

    asyncio.run(run())
    assert target.records == [entry]
    assert workvms.calls == [(env, SESSION_A, "workvm_output", {"job_id": JOB})]
    assert env.answers == [(PENDING, {"status": "ok", "result": {"tool": "workvm_output"}})]
    assert env.vms == [VM]


@pytest.mark.parametrize(
    ("tool", "arguments", "machine"),
    [
        ("browser_click", {"target": "mac"}, None),
        ("browser_type", {"target": "e1", "text": "x"}, None),
        ("workvm_status", {"target": "mac"}, "mac"),
        ("workvm_status", {}, None),
    ],
)
def test_handler_gives_the_profile_check_the_machine_target_only(
    monkeypatch: pytest.MonkeyPatch, tool: str, arguments: Json, machine: str | None
) -> None:
    seen: list[tuple[str, str | None]] = []

    async def check(_conn: object, _session: object, name: str, target: str | None = None) -> str:
        seen.append((name, target))
        return "refused by the profile"

    monkeypatch.setattr(journal, "workvms_for", lambda context: FakeWorkVms())
    monkeypatch.setattr(journal, "profile_check", SimpleNamespace(tool=check))
    monkeypatch.setattr(journal, "session_moving", _not_moving)
    env = FakeEnv()

    async def run() -> None:
        await journal.workvm_call(FakeJournal(env, session()), cast(Any, None), record(body(tool, arguments)))
        await settle(journal.calls_for(env.context))

    asyncio.run(run())
    assert seen == [(tool, machine)]
    refusal = {"status": "error", "error": {"error": "forbidden", "message": "refused by the profile"}}
    assert env.answers == [(PENDING, refusal)]


def test_handler_ignores_an_invalid_call_of_a_session_of_another_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(journal, "workvms_for", lambda context: pytest.fail("no Calls needed"))
    env = FakeEnv()
    target = FakeJournal(env, None)
    asyncio.run(journal.workvm_call(target, cast(Any, None), record({"garbage": True})))
    assert env.attempts == []
    assert not hasattr(env.context, journal.ATTRIBUTE)


def test_handler_answers_the_call_of_a_session_of_another_vm_with_a_named_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-12-16 (bursts of `guest.error pending_expired`): the valid call of a session that does not run on the VM
    that journaled it is answered at once, once, with `unavailable` (`ELSEWHERE`); nothing of it runs. Red before: no
    answer at all - the guest's call ended only at its own time limit and its pending row an hour later."""
    workvms = FakeWorkVms()
    monkeypatch.setattr(journal, "workvms_for", lambda context: workvms)
    env = FakeEnv()
    target = FakeJournal(env, None)
    entry = record(body("workvm_status", {}))

    async def run() -> None:
        await journal.workvm_call(target, cast(Any, None), entry)
        await journal.workvm_call(target, cast(Any, None), entry)  # the loop after the lane: answered once
        await settle(journal.calls_for(env.context))

    asyncio.run(run())
    assert workvms.calls == []
    elsewhere = {"status": "error", "error": {"error": "unavailable", "message": journal.ELSEWHERE}}
    assert env.answers == [(PENDING, elsewhere)]
    assert [line.split()[1] for line in env.lines] == ["call_elsewhere"]


def test_handler_refuses_an_invalid_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(journal, "workvms_for", lambda context: None)
    target = FakeJournal(FakeEnv(), session())
    with pytest.raises(JournalRecordInvalid):
        asyncio.run(
            journal.workvm_call(
                target,
                cast(Any, None),
                record(
                    body(
                        "workvm_exec",
                        {},
                    )
                ),
            )
        )


async def _not_moving(_conn: Any, _session_id: str) -> bool:
    return False


def test_handler_refuses_the_call_of_a_task_whose_main_session_is_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-631, review 2: a call of a session that is, or whose main session is, released or cut here and stored
    `stopping` (`moving.session_moving`, which a restart of the daemon keeps) is answered `unavailable` with `MOVING`;
    nothing reaches the work VMs."""
    workvms = FakeWorkVms()
    monkeypatch.setattr(journal, "workvms_for", lambda context: workvms)
    monkeypatch.setattr(journal, "profile_check", SimpleNamespace(tool=_no_profile))

    async def ending(_conn: Any, session_id: str) -> bool:
        return session_id == SESSION_A

    monkeypatch.setattr(journal, "session_moving", ending)
    env = FakeEnv()
    target = FakeJournal(env, session())

    async def run() -> None:
        await journal.HANDLERS[journal.KIND](target, cast(Any, None), record(body("workvm_output", {"job_id": JOB})))
        await settle(journal.calls_for(env.context))

    asyncio.run(run())
    assert workvms.calls == []
    assert env.answers == [(PENDING, {"status": "error", "error": {"error": "unavailable", "message": MOVING}})]
