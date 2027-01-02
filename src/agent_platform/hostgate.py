"""The owner's own gate of the laptop bridge (ADR-904 section 4, "The owner's control on the laptop"; stage S4a).

These settings live on the laptop on purpose: a compromised hub or central executor must not be able to open the
owner's computer. ADR-904 section 4 states that ADR-820 and rule E-76 cover runner devices and guests, not a person's
agent tool: this gate is the person's own, like a passkey, not a policy of the platform.

- **Confirmation per operation** (on by default, decision 5; an optional setting the owner may switch off, rule E-11):
  before anything runs, the laptop shows the command or the file and its task and asks Allow or Deny (`confirm`). On
  macOS a dialog (`osascript`, the text passed as an argument, never as script code) that gives up after
  `CONFIRM_SECONDS` (a deny); elsewhere, and in tests, the program named in `AGENT_PLATFORM_HOST_CONFIRMER` gets the
  text on standard input and allows with exit code 0. Without either the gate denies (fails closed).
- **Standing permission per task and category** (`shell` for `host.exec`, `files` for `host.file`, `applescript` for
  `host.applescript`, `browser` for `host.browser.*`; stage S4b added the last two) for a limited time, at most
  `MAX_PERMISSION_MINUTES`: an operation of that task and category runs without a question until it ends. The
  categories "keychain" and "hardware key" do not exist (decisions 6 and 4).
- **Off** (`agent-platform host off`): the marker file `host.off` in the agent tool's directory stops a running bridge
  at once - its command or question is stopped - and the hub's switch goes off as well.
- **The refusal list** (`refused`): commands of the known credential tools of the laptop - the GitHub CLI, `git push`,
  the model's own CLI, `ssh` and its kin, `security` - and files of their credential stores are refused. This list is
  best effort: a shell can always find another way to a credential the account holds. The owner accepts this residual
  as an exception of rule E-50 (ADR-904 decision 5); the harness rules tell every session that the bridge is never for
  GitHub, model access or SSH. An AppleScript is refused by the same list and, besides, when it names the keychain,
  the Security framework, the password manager or a hardware security key, or a credential store (`refused_script`,
  decisions 6 and 4; best effort as well: a script can build a name at run time).
- **Once per operation** (`first_hand_over`): the IDs of the verified operations handed over are kept in
  `host-handled.json` for `HANDLED_KEEP` - as long as their `operation.params` event could still be accepted - so an
  operation handed over again never runs a second time, also when two bridges of one account run at once (an advisory
  lock around the record). Only a request whose parameters verified as the session device's is recorded, and a young
  ID is never evicted: at `MAX_HANDLED` young IDs a new request is refused instead.

The file `host.json` (0600, in the agent tool's directory) holds `{confirm, permissions:[{task, category, granted,
until, agent?}], agent_confirm?, local_only?}`. A permission counts only while `until` lies at most
`MAX_PERMISSION_MINUTES` after `granted` and `granted` is not in the future, whatever the file says. The owner's hosted
orchestrator sets this gate with orders the laptop verifies (`hostorder`, ADR-5576): its `confirm off` is the entry
`agent_confirm` with the same bound, every entry names its agent, an entry of an agent counts only while the agent
does (`asks`, `permitted`, `reset_agents`), and `local_only` is the owner's choice to take no such order. `host.file`
never reads or writes the agent tool's state directory, so a session cannot change the gate through the bridge's file
operation. The residual: a command the owner allows (or a
standing `shell` permission) runs in the owner's account and can write `host.json` like any other file of the account -
the gate protects against the hub and the platform, not against a command the owner let run.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.errors import PlatformError
from agent_platform.state import Home

SETTINGS_FILE = "host.json"
OFF_FILE = "host.off"
HANDLED_FILE = "host-handled.json"
HANDLED_LOCK = "host-handled.lock"
"""The lock file (`fcntl.flock`) held around the read, check and write of `HANDLED_FILE`."""
MAX_HANDLED = 1000
"""Young operation IDs kept at most; at this count a new request is refused, a young ID is never evicted."""
HANDLED_KEEP = timedelta(minutes=20)
"""How long an operation ID is kept: the oldest accepted `operation.params` event (`hostbridge.MAX_PARAMS_AGE`, 15
minutes) plus the clock skew it may have (`hostbridge.MAX_SKEW`, 5 minutes); an older ID cannot be accepted again."""
HUB_CHECK_SECONDS = 5.0
"""How often a running command or question asks the hub whether the bridge is still on (`OffWatch`)."""
CONFIRMER_ENV = "AGENT_PLATFORM_HOST_CONFIRMER"
OSASCRIPT = "/usr/bin/osascript"
CONFIRM_SECONDS = 180
"""How long the laptop asks; no answer is a deny (the hub waits at most `service.ANSWER` for the whole operation)."""
MAX_PERMISSION_MINUTES = 480
BROWSER_TYPES = (
    "host.browser.navigate",
    "host.browser.snapshot",
    "host.browser.click",
    "host.browser.type",
    "host.browser.evaluate",
    "host.browser.screenshot",
)
"""The operations on the owner's Chrome (ADR-904 stage S4b, `hostchrome`)."""
CATEGORIES = {
    "host.exec": "shell",
    "host.file": "files",
    "host.applescript": "applescript",
    **dict.fromkeys(BROWSER_TYPES, "browser"),
}
"""The category of each operation for a standing permission (ADR-904 section 4: shell, AppleScript, files, Chrome);
there is no keychain and no hardware-key category (decisions 6 and 4)."""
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
    "Library/Application Support/Google/Chrome",
    "Library/Application Support/Chromium",
)
"""Credential stores below the owner's home that `host.file` never reads or writes (best effort); the Chrome profiles
hold the cookies and `DevToolsActivePort`, the port of the browser's developer endpoint (Review 1 of #1044 at c68142f,
defect 1)."""


def refused_command(command: str) -> bool:
    """The command names a refused credential tool (module docstring; best effort)."""
    return _PROGRAM_RE.search(command) is not None or _GIT_RE.search(command) is not None


REFUSED_SCRIPT_WORDS = (
    "keychain",
    "seckeychain",
    "secitem",
    'framework "security"',
    "1password",
    "yubikey",
    "yubico",
    "ykman",
    "smartcard",
    "gpg",
    "age-plugin",
)
"""Words of an AppleScript that reaches the keychain or the hardware key (ADR-904 decisions 6 and 4, best effort):
the keychain itself (`Keychain Scripting`, `Keychain Access`, the Security framework through AppleScriptObjC), the
password manager, and the tools of a hardware security key."""


def refused_script(script: str) -> bool:
    """The AppleScript reaches what the bridge never touches (best effort, module docstring): a word of
    `REFUSED_SCRIPT_WORDS`, a refused credential tool (`refused_command`, so `do shell script` gets the same list as
    `host.exec`) or a credential store of `REFUSED_PATHS` - compared case-folded and normalized, as AppleScript and the
    default macOS volume compare names. A script can always build such a name at run time: the owner's confirmation
    shows the whole script, and the list is no barrier against a script the owner allows."""
    folded = unicodedata.normalize("NFKC", script).casefold()
    if any(word in folded for word in REFUSED_SCRIPT_WORDS):
        return True
    if refused_command(script) or refused_command(folded):
        return True
    return any(store.casefold() in folded for store in REFUSED_PATHS)


def _folded(path: Path) -> str:
    """The path as a case-insensitive, normalization-insensitive volume compares it (APFS, HFS+, NTFS)."""
    return unicodedata.normalize("NFC", str(path)).casefold()


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def refused_path(path: Path, home: Path, state: Path | None = None) -> bool:
    """The path is a credential store below the owner's home or lies in the agent tool's state directory `state` -
    wherever `AGENT_PLATFORM_HOME` puts it (best effort; every path resolved by the caller). Compared twice (Review 2 of
    #998, defect 2): by name case-folded and normalized, so `~/.SSH` on a case-insensitive volume (the default on
    macOS) is `~/.ssh`, and by identity - the device and inode of the path and of each of its existing parents against
    those of each existing store - so no other spelling of the same directory passes."""
    stores = [home / name for name in REFUSED_PATHS] + ([] if state is None else [state])
    folded = _folded(path)
    for store in stores:
        mark = _folded(store)
        if folded == mark or folded.startswith(mark + "/"):
            return True
    found = {_identity(each) for each in (path, *path.parents)} - {None}
    return any(_identity(store) in found for store in stores)


@dataclass
class Settings:
    """The owner's settings of the gate (`host.json`)."""

    confirm: bool = True
    permissions: list[dict[str, str]] | None = None
    agent_confirm: dict[str, str] | None = None
    """`{agent, granted, until}`: the confirmation switched off by an agent of the owner (ADR-5576). It ends at
    `until`, at most `MAX_PERMISSION_MINUTES` after `granted`, whatever the file says; the owner's own `confirm` false
    has no end."""
    local_only: bool = False
    """The owner's choice that this gate is changed on this computer only: no order of an agent elsewhere is taken."""

    def to_json(self) -> dict[str, Any]:
        found: dict[str, Any] = {"confirm": self.confirm, "permissions": list(self.permissions or [])}
        if self.agent_confirm is not None:
            found["agent_confirm"] = dict(self.agent_confirm)
        if self.local_only:
            found["local_only"] = True
        return found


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
    by_agent, local_only = data.get("agent_confirm"), data.get("local_only", False)
    if (by_agent is not None and not isinstance(by_agent, dict)) or type(local_only) is not bool:
        raise PlatformError("state_damaged", reason=SETTINGS_FILE)
    return Settings(data["confirm"], [item for item in permissions if isinstance(item, dict)], by_agent, local_only)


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


def permit(
    home: Home, task: str, category: str, minutes: int, now: datetime, *, agent: str | None = None
) -> dict[str, str]:
    """A standing permission for the task's operations of `category` until `minutes` from now (it replaces one of the
    same task and category). `agent` names the agent that set it."""
    if category not in CATEGORIES.values() or not 1 <= minutes <= MAX_PERMISSION_MINUTES:
        raise PlatformError("invalid_argument", reason="category" if category not in CATEGORIES.values() else "minutes")
    settings = load(home)
    kept = [item for item in settings.permissions or [] if (item.get("task"), item.get("category")) != (task, category)]
    entry = {
        "task": task,
        "category": category,
        "granted": _time(now),
        "until": _time(now + timedelta(minutes=minutes)),
        **({} if agent is None else {"agent": agent}),
    }
    settings.permissions = [*kept, entry]
    save(home, settings)
    return entry


def _in_time(entry: Mapping[str, Any], now: datetime) -> bool:
    """The entry counts now: granted not in the future, `until` at most `MAX_PERMISSION_MINUTES` after it (a longer
    one in the file counts for nothing), and not ended."""
    granted, until = _parsed(entry.get("granted")), _parsed(entry.get("until"))
    if granted is None or until is None:
        return False
    return granted <= now < until and until - granted <= timedelta(minutes=MAX_PERMISSION_MINUTES)


def _trusted(entry: Mapping[str, Any], trusted: frozenset[str] | None) -> bool:
    """An entry without an agent is the owner's from before entries named one. `trusted` None: nobody was judged (the
    caller names no agents); else an entry of an agent counts only while `trusted` names the agent."""
    agent = entry.get("agent")
    return agent is None or trusted is None or agent in trusted


def asks(settings: Settings, now: datetime, trusted: frozenset[str] | None = None) -> bool:
    """Whether the laptop asks before an operation no standing permission covers: not while the owner switched the
    confirmation off (no end), and not while an agent's `confirm off` counts (`agent_confirm`: in time and its agent
    among `trusted`)."""
    if not settings.confirm:
        return False
    by_agent = settings.agent_confirm
    return by_agent is None or not (_in_time(by_agent, now) and _trusted(by_agent, trusted))


def agent_confirm(home: Home, agent: str, off: bool, minutes: int, now: datetime) -> dict[str, Any]:
    """An agent's `confirm off` for at most `MAX_PERMISSION_MINUTES` from now (it replaces an earlier one), or its
    `confirm on`, which ends any agent's `confirm off`. The owner's own `confirm` stays as it is."""
    if not 1 <= minutes <= MAX_PERMISSION_MINUTES:
        raise PlatformError("invalid_argument", reason="minutes")
    settings = load(home)
    settings.agent_confirm = (
        {"agent": agent, "granted": _time(now), "until": _time(now + timedelta(minutes=minutes))} if off else None
    )
    save(home, settings)
    return settings.to_json()


def agents_named(settings: Settings) -> frozenset[str]:
    """The agents the entries of the gate name."""
    entries = [*(settings.permissions or []), *([] if settings.agent_confirm is None else [settings.agent_confirm])]
    return frozenset(str(entry["agent"]) for entry in entries if entry.get("agent") is not None)


def reset_agents(home: Home, gone: frozenset[str]) -> int:
    """Remove exactly the entries the agents `gone` set (a revoked agent's, ADR-5576); how many were removed."""
    if not gone:
        return 0
    settings = load(home)
    before = list(settings.permissions or [])
    settings.permissions = [item for item in before if item.get("agent") not in gone]
    removed = len(before) - len(settings.permissions)
    if settings.agent_confirm is not None and settings.agent_confirm.get("agent") in gone:
        settings.agent_confirm = None
        removed += 1
    if removed:
        save(home, settings)
    return removed


def set_local_only(home: Home, on: bool) -> dict[str, Any]:
    """The owner's choice that this gate is changed on this computer only (off by default)."""
    settings = load(home)
    settings.local_only = on
    save(home, settings)
    return settings.to_json()


def revoke(home: Home, task: str | None) -> int:
    """Remove the standing permissions of a task (every one without `task`); how many were removed."""
    settings = load(home)
    before = list(settings.permissions or [])
    settings.permissions = [item for item in before if task is not None and item.get("task") != task]
    save(home, settings)
    return len(before) - len(settings.permissions)


def permitted(
    settings: Settings, task: str, op_type: str, now: datetime, trusted: frozenset[str] | None = None
) -> bool:
    """A standing permission of the task covers the operation's category now: granted not in the future, `until` at
    most `MAX_PERMISSION_MINUTES` after it (a longer one in the file counts for nothing), not ended, and - with
    `trusted` - set by an agent it names (`_trusted`)."""
    category = CATEGORIES[op_type]
    for item in settings.permissions or []:
        if item.get("task") != task or item.get("category") != category:
            continue
        if _in_time(item, now) and _trusted(item, trusted):
            return True
    return False


def _older(value: object, limit: datetime) -> bool:
    """The recorded time lies before `limit` (a time that does not read never counts as old)."""
    found = _parsed(value)
    return found is not None and found < limit


def first_hand_over(home: Home, operation_id: str, now: datetime | None = None) -> bool:
    """Record that the verified operation was handed over (the caller records it after its parameters verified and
    before anything runs); False when it was handed over before, or when `MAX_HANDLED` young IDs are kept already (it
    must not run). IDs older than `HANDLED_KEEP` are dropped - their `operation.params` event can no longer be accepted
    - and a young one is never dropped, also one whose time does not read; a record that does not read is
    `state_damaged`: the request runs nothing and is not answered (the hub ends it by its own time), and the bridge
    keeps polling - every later request ends the same way until the record reads again, so no operation runs twice.
    The read, the check and the write hold an
    exclusive lock (`HANDLED_LOCK`), so of two bridges of one account handed the same operation exactly one runs it."""
    moment = datetime.now(UTC) if now is None else now
    home.ensure_dir()
    fd = os.open(home.path / HANDLED_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # released when the descriptor is closed
        return _record(home.path / HANDLED_FILE, operation_id, moment)
    finally:
        os.close(fd)


def _record(path: Path, operation_id: str, moment: datetime) -> bool:
    """`first_hand_over` while it holds the lock."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        raise PlatformError("state_damaged", reason=HANDLED_FILE) from None
    if not isinstance(data, dict):
        raise PlatformError("state_damaged", reason=HANDLED_FILE)
    if operation_id in data:
        return False
    kept = {key: value for key, value in data.items() if not _older(value, moment - HANDLED_KEEP)}
    if len(kept) >= MAX_HANDLED:
        return False
    kept[operation_id] = _time(moment)
    temporary = path.with_name(path.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(kept) + "\n")
    os.replace(temporary, path)
    return True


class OffWatch:
    """Whether the bridge was switched off while a question or a command runs: the local marker (`host off` on this
    computer) at every look, the hub's switch (`hub_on`: `host off` with the agent tool on another computer) asked
    every `HUB_CHECK_SECONDS` in a thread of its own, whose last answer `off` only reads - a hub that hangs (up to its
    request timeouts) never delays the local marker, the command's timeout or the question's end (Review 1 pass 5 of
    #998). A hub that reports the bridge off is written to the local marker as well, so a LaunchAgent's restart stays
    off."""

    def __init__(self, home: Home, hub_on: Any = None, clock: Any = time.monotonic) -> None:
        self.home = home
        self.hub_on = hub_on
        self.clock = clock
        self.asked = clock()
        self.hub_off = False
        self.asking: threading.Thread | None = None

    def _ask_hub(self) -> None:
        try:
            on = self.hub_on()
        except Exception:
            # no answer of the hub and no transport failure (both come as the agent tool's errors, which `hub_on`
            # weighs): an error of this computer, so off - fail closed (Review 1 of #998 at b02d17f, defect 1)
            on = False
        if not on:
            self.hub_off = True

    def off(self, *, now: bool = False) -> bool:
        """`now`: ask the hub at once and wait for it at most `HUB_CHECK_SECONDS` (right before a command starts; a hub
        that does not answer by then counts as on, like one out of reach)."""
        if is_off(self.home):
            return True
        if self.hub_on is None:
            return False
        if (now or self.clock() - self.asked >= HUB_CHECK_SECONDS) and (
            self.asking is None or not self.asking.is_alive()
        ):
            self.asked = self.clock()
            self.asking = threading.Thread(target=self._ask_hub, daemon=True)
            self.asking.start()
        if now and self.asking is not None:
            self.asking.join(HUB_CHECK_SECONDS)
        if not self.hub_off:
            return False
        self.home.ensure_dir()
        off_marker(self.home).touch(mode=0o600)
        return True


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


def ask(
    home: Home, environ: Mapping[str, str], text: str, *, clock: Any = time.monotonic, watch: OffWatch | None = None
) -> str:
    """Ask the owner on the laptop (module docstring): `allow`, `deny`, or `off` when the bridge was switched off
    meanwhile, here or at the hub (`watch`; the question is stopped). The question reaches the confirmer's standard
    input as the pipe takes it, never blocking, between the looks at the off switch and the question's time - a
    confirmer that reads only part of a large question cannot hold the gate (Review 1 of #998 at b02d17f, defect 2)."""
    watch = watch or OffWatch(home)
    program = confirmer(environ)
    if program is None:
        return DENY
    osascript = program[0] == OSASCRIPT
    argv = [*program, text] if osascript else program
    try:
        process = subprocess.Popen(
            argv,
            stdin=None if osascript else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return DENY  # a confirmer that does not start asks nobody: denied (Review 2 of #998, defect 8)
    feed = process.stdin
    pending = memoryview(text.encode())
    if feed is not None:
        os.set_blocking(feed.fileno(), False)
    until = clock() + CONFIRM_SECONDS + 5
    try:
        while process.poll() is None:
            if feed is not None:
                pending = fed(feed.fileno(), pending)
                if not pending:
                    _close(feed)
                    feed = None
            if watch.off():
                stop(process)
                return OFF
            if clock() > until:
                stop(process)
                return DENY
            time.sleep(STEP)
    finally:
        if feed is not None:
            _close(feed)
    said = (process.stdout.read() if process.stdout is not None else b"").decode(errors="replace").strip()
    if osascript:
        return ALLOW if process.returncode == 0 and said == ALLOW else DENY
    return ALLOW if process.returncode == 0 else DENY


def fed(fd: int, pending: memoryview) -> memoryview:
    """Write what the non-blocking pipe `fd` takes of `pending`; what is left (nothing once the reader closed it)."""
    try:
        return pending[os.write(fd, pending[:65536]) :]
    except BlockingIOError:
        return pending
    except OSError:
        return pending[:0]


def _close(pipe: Any) -> None:
    """Close a pipe whose reader may be gone already."""
    with contextlib.suppress(OSError):
        pipe.close()


def stop(process: subprocess.Popen[Any]) -> None:
    """Stop a process and its group at once (SIGKILL; it may hold no lock the bridge needs)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, 9)
    process.wait()
