"""The owner's own gate of the laptop bridge (ADR-904 section 4, "The owner's control on the laptop"; stage S4a).

These settings live on the laptop on purpose: a compromised hub or central executor must not be able to open the
owner's computer. ADR-904 section 4 states that ADR-820 and rule E-76 cover runner devices and guests, not a person's
agent tool: this gate is the person's own, like a passkey, not a policy of the platform.

- **Confirmation per operation** (on by default, decision 5; an optional setting the owner may switch off, rule E-11):
  before anything runs, the laptop shows the command or the file and its task and asks Allow or Deny (`confirm`). On
  macOS a dialog (`osascript`, the text passed as an argument, never as script code) that gives up after
  `CONFIRM_SECONDS` (a deny); elsewhere, and in tests, the program named in `AGENT_PLATFORM_HOST_CONFIRMER` gets the
  text on standard input and allows with exit code 0. Without either the gate denies (fails closed).
- **Standing permission per task and category** (`shell` for `host.exec`, `files` for `host.file`) for a limited
  time, at most `MAX_PERMISSION_MINUTES`: an operation of that task and category runs without a question until it
  ends. The categories "keychain" and "hardware key" do not exist (decisions 6 and 4).
- **Off** (`agent-platform host off`): the marker file `host.off` in the agent tool's directory stops a running bridge
  at once - its command or question is stopped - and the hub's switch goes off as well.
- **The refusal list** (`refused`): commands of the known credential tools of the laptop - the GitHub CLI, `git push`,
  the model's own CLI, `ssh` and its kin, `security` - and files of their credential stores are refused. This list is
  best effort: a shell can always find another way to a credential the account holds. The owner accepts this residual
  as an exception of rule E-50 (ADR-904 decision 5); the harness rules tell every session that the bridge is never for
  GitHub, model access or SSH.

The file `host.json` (0600, in the agent tool's directory) holds `{confirm, permissions:[{task, category, until}]}`.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.errors import PlatformError
from agent_platform.state import Home

SETTINGS_FILE = "host.json"
OFF_FILE = "host.off"
CONFIRMER_ENV = "AGENT_PLATFORM_HOST_CONFIRMER"
OSASCRIPT = "/usr/bin/osascript"
CONFIRM_SECONDS = 180
"""How long the laptop asks; no answer is a deny (the hub waits at most `service.ANSWER` for the whole operation)."""
MAX_PERMISSION_MINUTES = 480
CATEGORIES = {"host.exec": "shell", "host.file": "files"}
STEP = 0.2
"""Seconds between two looks at the off marker while a question or a command runs."""
ALLOW, DENY, OFF = "allow", "deny", "off"

REFUSED_PROGRAMS = (
    "gh",
    "ssh",
    "scp",
    "sftp",
    "ssh-add",
    "ssh-agent",
    "ssh-keygen",
    "security",
    "claude",
    "codex",
    "gemini",
    "op",
    "agent-platform",
)
"""Credential tools of a laptop (best effort, module docstring): the GitHub CLI, SSH, the macOS keychain tool, the
model CLIs, the password manager CLI and the agent tool itself (its keys are the owner's). A name counts anywhere in
the command where it stands as a word or the last part of a path, so a few harmless commands are refused as well."""
_BOUNDARY = r"(?:^|[\s;&|()`'\"$/<>])"
_END = r"(?=$|[\s;&|()`'\"<>])"
_PROGRAM_RE = re.compile(_BOUNDARY + "(?:" + "|".join(re.escape(name) for name in REFUSED_PROGRAMS) + ")" + _END)
_GIT_RE = re.compile(_BOUNDARY + r"git" + _END + r"[^;&|\n]*?\s(?:push|credential|credential-[a-z-]+)" + _END)
REFUSED_PATHS = (
    ".ssh",
    ".gnupg",
    ".config/gh",
    ".git-credentials",
    ".netrc",
    ".claude",
    ".claude.json",
    ".codex",
    ".agent-platform",
    "Library/Keychains",
    ".aws",
    ".docker/config.json",
)
"""Credential stores below the owner's home that `host.file` never reads or writes (best effort)."""


def refused_command(command: str) -> bool:
    """The command names a refused credential tool (module docstring; best effort)."""
    return _PROGRAM_RE.search(command) is not None or _GIT_RE.search(command) is not None


def refused_path(path: Path, home: Path) -> bool:
    """The path is a credential store below the owner's home (best effort; `path` resolved by the caller)."""
    for name in REFUSED_PATHS:
        store = home / name
        if path == store or store in path.parents:
            return True
    return False


@dataclass
class Settings:
    """The owner's settings of the gate (`host.json`)."""

    confirm: bool = True
    permissions: list[dict[str, str]] | None = None

    def to_json(self) -> dict[str, Any]:
        return {"confirm": self.confirm, "permissions": list(self.permissions or [])}


def _file(home: Home) -> Path:
    return home.path / SETTINGS_FILE


def load(home: Home) -> Settings:
    """The stored settings; the defaults (confirmation on, no permission) without a file, `state_damaged` for one
    that does not read."""
    path = _file(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError):
        raise PlatformError("state_damaged", reason=SETTINGS_FILE) from None
    permissions = data.get("permissions") if isinstance(data, dict) else None
    if not isinstance(data, dict) or type(data.get("confirm")) is not bool or not isinstance(permissions, list):
        raise PlatformError("state_damaged", reason=SETTINGS_FILE)
    return Settings(data["confirm"], [item for item in permissions if isinstance(item, dict)])


def save(home: Home, settings: Settings) -> None:
    home.ensure_dir()
    path = _file(home)
    temporary = path.with_name(path.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(settings.to_json(), indent=2) + "\n")
    os.replace(temporary, path)


def _time(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _parsed(text: object) -> datetime | None:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def permit(home: Home, task: str, category: str, minutes: int, now: datetime) -> dict[str, str]:
    """A standing permission for the task's operations of `category` until `minutes` from now (it replaces one of the
    same task and category)."""
    if category not in CATEGORIES.values() or not 1 <= minutes <= MAX_PERMISSION_MINUTES:
        raise PlatformError("invalid_argument", reason="category" if category not in CATEGORIES.values() else "minutes")
    settings = load(home)
    kept = [item for item in settings.permissions or [] if (item.get("task"), item.get("category")) != (task, category)]
    entry = {"task": task, "category": category, "until": _time(now + timedelta(minutes=minutes))}
    settings.permissions = [*kept, entry]
    save(home, settings)
    return entry


def revoke(home: Home, task: str | None) -> int:
    """Remove the standing permissions of a task (every one without `task`); how many were removed."""
    settings = load(home)
    before = list(settings.permissions or [])
    settings.permissions = [item for item in before if task is not None and item.get("task") != task]
    save(home, settings)
    return len(before) - len(settings.permissions)


def permitted(settings: Settings, task: str, op_type: str, now: datetime) -> bool:
    """A standing permission of the task covers the operation's category now."""
    category = CATEGORIES[op_type]
    for item in settings.permissions or []:
        until = _parsed(item.get("until"))
        if item.get("task") == task and item.get("category") == category and until is not None and now < until:
            return True
    return False


def off_marker(home: Home) -> Path:
    return home.path / OFF_FILE


def is_off(home: Home) -> bool:
    return off_marker(home).exists()


def confirmer(environ: Mapping[str, str], platform: str = sys.platform) -> list[str] | None:
    """The program that asks the owner (module docstring); None when there is none (the gate denies)."""
    named = environ.get(CONFIRMER_ENV, "")
    if named:
        return [named]
    if platform == "darwin" and Path(OSASCRIPT).exists():
        script = (
            "on run argv\n"
            'set answer to display dialog (item 1 of argv) with title "agent.dfx.swiss laptop bridge"'
            f' buttons {{"Deny", "Allow"}} default button "Deny" giving up after {CONFIRM_SECONDS}\n'
            'if gave up of answer then return "deny"\n'
            'if button returned of answer is "Allow" then return "allow"\n'
            'return "deny"\n'
            "end run"
        )
        return [OSASCRIPT, "-e", script, "--"]
    return None


def ask(home: Home, environ: Mapping[str, str], text: str, *, clock: Any = time.monotonic) -> str:
    """Ask the owner on the laptop (module docstring): `allow`, `deny`, or `off` when the bridge was switched off
    meanwhile (the question is stopped)."""
    program = confirmer(environ)
    if program is None:
        return DENY
    osascript = program[0] == OSASCRIPT
    argv = [*program, text] if osascript else program
    process = subprocess.Popen(
        argv,
        stdin=None if osascript else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    if process.stdin is not None:
        with contextlib.suppress(BrokenPipeError):
            process.stdin.write(text)
        with contextlib.suppress(BrokenPipeError):
            process.stdin.close()
    until = clock() + CONFIRM_SECONDS + 5
    while process.poll() is None:
        if is_off(home) or clock() > until:
            stop(process)
            return OFF if is_off(home) else DENY
        time.sleep(STEP)
    said = (process.stdout.read() if process.stdout is not None else "").strip()
    if osascript:
        return ALLOW if process.returncode == 0 and said == ALLOW else DENY
    return ALLOW if process.returncode == 0 else DENY


def stop(process: subprocess.Popen[Any]) -> None:
    """Stop a process and its group at once (SIGKILL; it may hold no lock the bridge needs)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, 9)
    process.wait()
