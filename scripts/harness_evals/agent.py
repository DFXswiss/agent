"""The agent program of a trial: the pinned version, started for one turn at a time with the platform's command line.

The flags are the guest's (`agent_guest.driver`), the environment is the one of a session's unit
(`agent_guest.sandbox.unit`); only the interface differs: one prompt on standard input and a stream of JSON events
instead of a terminal. A later turn resumes the conversation, as the platform does after a pause.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import platform
import signal
import subprocess
import tarfile
import threading
import time
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_guest.driver import ClaudeCodeDriver, Launch
from agent_guest.policy import ASK_TOOL
from agent_guest.sandbox import unit
from harness_evals.cases import REPO_ROOT
from harness_evals.isolation import Isolation

VERSIONS = REPO_ROOT / "images" / "versions.json"
PROGRAMS = Path("/opt/harness-eval")
HEADLESS = ("--print", "--verbose", "--output-format", "stream-json")
PACKED = "package/claude"
"""The program in the native package."""
TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
TIMEOUT_S = 300
TOOLS_MISSING = "platform_tools_missing"
EXITED = "agent_exited"
"""The program ended without the result of its turn."""


class ProgramError(RuntimeError):
    """The agent program cannot be provided; the message says why."""


def pinned(versions: Path = VERSIONS) -> tuple[str, str, str]:
    """Version, address and SHA-256 of the native program the golden image holds."""
    found = json.loads(versions.read_text(encoding="utf-8"))
    names = ("claude_code", "claude_code_native_tarball_url", "claude_code_native_tarball_sha256")
    version, url, digest = (str(found[name]) for name in names)
    return version, url, digest


def program(directory: Path = PROGRAMS, versions: Path = VERSIONS, machine: str | None = None) -> Path:
    """The pinned program, downloaded once and checked against its pinned SHA-256."""
    version, url, digest = pinned(versions)
    target = directory / f"claude-{version}"
    if target.is_file():
        return target
    found = machine or platform.machine()
    if found not in ("aarch64", "arm64"):
        raise ProgramError(f"the pinned program is built for arm64, not {found}: name another one with --agent-binary")
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as answer:
        data = answer.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ProgramError(f"the program at {url} does not have the pinned SHA-256")
    with tarfile.open(fileobj=io.BytesIO(data)) as packed:
        member = packed.extractfile(PACKED)
        if member is None:
            raise ProgramError(f"the package at {url} holds no {PACKED}")
        content = member.read()
    directory.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    partial.write_bytes(content)
    partial.chmod(0o755)
    partial.replace(target)
    return target


@dataclass
class Turn:
    """What one turn of the agent gave."""

    final: str = ""
    conversation: str | None = None
    tokens: dict[str, int] | None = None
    """None where the program did not come to name them, as in a turn the time limit ended."""
    questions: int = 0
    """How often the session used the tool that asks a person (`ASK_TOOL`)."""
    seconds: float = 0.0
    timed_out: bool = False
    failed: str | None = None
    """Why the program ended without a finished turn, None for a finished one."""


def read(events: Iterable[dict[str, Any]]) -> Turn:
    """The turn a stream of events describes."""
    turn = Turn(failed=EXITED)
    said = ""
    for event in events:
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            turn.conversation = str(event["session_id"])
            states = {str(item.get("name")): item.get("status") for item in event.get("mcp_servers", [])}
            if states.get("platform") in ("failed", "needs-auth", None):
                turn.failed = TOOLS_MISSING
                return turn
        elif kind == "assistant" and event.get("parent_tool_use_id") is None:
            parts = event["message"]["content"]
            texts = [part["text"] for part in parts if part.get("type") == "text"]
            turn.questions += sum(part.get("type") == "tool_use" and part.get("name") == ASK_TOOL for part in parts)
            said = "\n".join(texts) or said
        elif kind == "result":
            usage = event.get("usage") or {}
            turn.tokens = {name: int(usage.get(name) or 0) for name in TOKENS}
            turn.conversation = str(event.get("session_id") or turn.conversation)
            broken = event.get("is_error") or event.get("subtype") != "success"
            kind_of = event.get("subtype")
            turn.failed = f"agent_{'error' if kind_of == 'success' else kind_of}" if broken else None
            said = str(event.get("result") or said)
    turn.final = said
    return turn


class Agent:
    """The agent program in the surroundings of one trial."""

    def __init__(
        self,
        binary: Path,
        version: str,
        isolation: Isolation,
        *,
        base: Path,
        settings: Path,
        session_id: str,
        token: str,
        model_url: str,
        model_id: str,
        withheld: tuple[str, ...],
        transcript: Path,
    ) -> None:
        self.driver = ClaudeCodeDriver(version, binary=str(binary), mcp_config=str(base / "mcp.json"))
        self.isolation = isolation
        self.base = base
        self.settings = settings
        self.session_id = session_id
        self.model_id = model_id
        self.withheld = withheld
        self.transcript = transcript
        self.env = {
            **dict(unit.FIXED_MODEL_ENV),
            **dict(unit.SESSION_ENV),
            "HOME": str(base / "home"),
            "CLAUDE_CONFIG_DIR": str(base / "home" / ".claude"),
            "PLATFORM_SESSION_TOKEN": token,
            "ANTHROPIC_AUTH_TOKEN": token,
            "ANTHROPIC_BASE_URL": model_url,
        }

    def argv(self, conversation: str | None) -> list[str]:
        launch = Launch(
            self.session_id,
            str(self.base / "harness.md"),
            resume_claude_session_id=conversation,
            model_id=self.model_id,
            disallowed=self.withheld,
        )
        binary, *flags = self.driver.argv(launch)
        return [binary, *HEADLESS, *flags]

    def turn(self, prompt: str, conversation: str | None, limit: float) -> Turn:
        """One turn with `prompt`, ended after `limit` seconds."""
        began = time.monotonic()
        command = self.isolation.agent(self.argv(conversation), cwd=self.base / "work", settings=self.settings)
        with self.transcript.open("ab") as sink:
            sink.write(json.dumps({"type": "prompt", "text": prompt}).encode() + b"\n")
            sink.flush()
            start = sink.tell()
            process = subprocess.Popen(
                command,
                cwd=self.base / "work",
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=sink,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            errors: list[bytes] = []
            assert process.stderr is not None
            assert process.stdin is not None
            pipe = process.stderr
            reader = threading.Thread(target=lambda: errors.append(pipe.read()), daemon=True)
            reader.start()
            with contextlib.suppress(BrokenPipeError):
                process.stdin.write(prompt.encode())
                process.stdin.close()
            late = False
            try:
                process.wait(max(0.0, limit - (time.monotonic() - began)))
            except subprocess.TimeoutExpired:
                late = True
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            reader.join(timeout=10)
        with self.transcript.open("rb") as source:
            source.seek(start)
            turn = read(_events(source.read()))
        with self.transcript.open("ab") as sink:
            tail = b"".join(errors)[-4000:].decode(errors="replace")
            sink.write(json.dumps({"type": "exit", "code": process.returncode, "errors": tail}).encode() + b"\n")
        turn.conversation = turn.conversation or conversation
        turn.seconds = time.monotonic() - began
        if late:
            turn.timed_out, turn.failed, turn.tokens = True, None, None
        return turn


def _events(raw: bytes) -> list[dict[str, Any]]:
    """Every whole JSON object of a stream; a line cut by the end of the program is left out."""
    found = []
    for line in raw.splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if isinstance(event, dict):
                found.append(event)
    return found
