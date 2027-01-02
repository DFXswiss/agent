"""The window of a cloud task (KONZEPT E-51 and E-56, ADR-484 and ADR-544; 11-agent-access.md section 8.4): a program on
the desktop starts a normal task of agent.dfx.swiss and puts this terminal into the agent's own terminal of its main
session - a `tmux attach` over OpenSSH to the session's pane in its VM, exactly like a local `claude` in tmux.

The task is an ordinary platform task: it is created with `tasks.task_create` (`POST /v1/tasks`, as `task create` and
the browser do, here with `start`: the main session starts without a first prompt and the agent waits for the
person), placed by the hub, and runs in a work VM with the platform harness on the platform's subscriptions. On the
computer runs only the person's own `ssh`, while the window is open (`agent_platform.terminal`): no agent program, no
model access, no runner, no VM, no service, nothing as root, no device. Closing the window, sleep, a lost network or a
switched-off computer never stop, pause or change the session; opening it again attaches again.

- `window install [--org ORG] [--wg WG]`: puts `DFX Cloud Task.command` on the desktop - a double click opens Terminal,
  which runs `agent-platform window new --wg <wg>`. The workgroup is chosen here once (`choose_workgroup`): `--wg`,
  else the default workgroup of `--org`, else of the account's only organization; with several, in a terminal, of the
  one the person picks from a numbered list, otherwise `org_ambiguous` naming them (`orgs`). It ends what the local
  session of KONZEPT E-47 left on this computer (ADR-484 section "The local session is removed",
  `retire_local_session`): the icon `DFX Agent.command` on the desktop, the private tmux server of local sessions with
  the Claude Code sessions in it, and the bridge that carried them to the platform; it says in words what it ended.
  It also registers the handler of the button "tmux starten" of the web (`install_handler`, E-56 change of 2026-12-04):
  the small app `DFX Agent Link.app` in `~/Applications`, an AppleScript applet that macOS opens for links
  `dfx-agent://...` and that hands the link, as one quoted argument and nothing else, to `window url`. A repeated
  install changes nothing when the handler is current. Nothing else is installed: `ssh` is part of macOS.
- `window new [--wg WG] [--model MODEL]`: creates the task at once - no question - and opens its window; `--model`
  chooses the task's model (ADR-641). The desktop program passes none and asks nothing (E-56): the person's default.
- `window url LINK`: what the handler runs for a link of the button. It takes only the exact form
  `dfx-agent://open?task=<task_id>&session=<session_id>` (both UUIDv7, `parse_link`) and refuses anything else; it
  opens a new Terminal window running `window open <task_id> --session <session_id>` and nothing else. It asks the hub
  nothing itself: the window it opens does, and the hub decides the rights as for every window.
  The other form, `dfx-agent://screen?request=...&pass=...&key=...` of the button "Bildschirm übernehmen", opens the
  screen of a platform browser in Screen Sharing (`agent_platform.screenlink`, ADR-106 section 3a).
- `window open TASK [--session SESSION]`: the window of any task the person may read, also one not created here and
  on another computer; with `--session`, the window of that session of the task - a subagent's as well as the main
  session (E-56, change of 2026-12-04); it ends when that session ends (the hub's `running` is false) instead of
  waiting for the next main session; with an older hub that serves no `running` it keeps waiting and says so.
  In a terminal it says in one line that the agent is starting while the main session has no pane yet, then attaches
  (`terminal.attach`) and gives this terminal to `ssh`: full screen, colours, resize, scrolling, mouse, copy and paste
  and every key are tmux's own. A person who may only read the task watches (`tmux attach -r`); the hub refuses a person
  who may not read it. `Ctrl-b d` detaches and ends the window; when the connection breaks (sleep, network), it
  attaches again by itself; when the session's pane ends (the session ended or was replaced), it waits for the next
  main session and attaches to it. Outside a terminal it opens Terminal with this command, and without Terminal (no
  Mac) it names the command. Several windows run side by side, also for the same task. An image or a file dragged
  into the window, or an image on this computer's clipboard pasted with Ctrl+V, reaches the session: it is uploaded
  as a prompt attachment and the pane gets its path in the VM (`agent_platform.windowfiles`, ADR-544 section "Files
  into the window"), for a device that announced it.
- `window log TASK`: the task's text log from its beginning and live (E-46, the platform's record of the session): it
  names every author by the name the web app shows (`View.who`: an agent by its person, a device as agent.dfx.swiss, an
  ID only without a name) and says in plain words what the person needs to know: the hub not reachable (and again
  reachable), the task waiting for a place to run with its reason, starting, a start that is stuck, working, waiting
  for an answer, finished its turn, failed, closed.

Nothing of the screen is read, drawn or recorded here (E-46): the window passes SSH's encrypted bytes between the
person's `ssh` and the hub, looks at the person's keys only for a dragged file or a pasted image and stores none, and
the text log prints text the hub holds anyway.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import plistlib
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.parsers.expat import ExpatError

from agent_platform import refusals, screenlink, sessions, tasks, terminal, weblinks, windowfiles
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.devicereq import device_keys
from agent_platform.diagnose import REASONS, chosen_access, hub_next, resume_stuck, start_stuck, task_next
from agent_platform.errors import PlatformError, unanswered
from agent_platform.orgs import find_org
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import AGENT, DEVICE, USER

SOCKET_ROOT = Path("/tmp")
TMUX_CANDIDATES = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")
LSOF_CANDIDATES = ("/usr/sbin/lsof", "/usr/bin/lsof")
SSH_CANDIDATES = ("/usr/bin/ssh",)
OSASCRIPT = "/usr/bin/osascript"


@dataclass
class Local:
    """This computer as the commands see it; tests replace the programs, the paths and the clock."""

    environ: Mapping[str, str]
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    exists: Callable[[str], bool] = os.path.exists
    which: Callable[[str], str | None] = shutil.which
    uid: Callable[[], int] = os.getuid
    isatty: Callable[[], bool] = field(default_factory=lambda: sys.stdin.isatty)
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    socket_root: Path = SOCKET_ROOT
    program: str = field(default_factory=lambda: os.path.abspath(sys.argv[0]))
    ask: Callable[[str], str] = input
    """A question in the terminal (the choice of the organization)."""
    say: Callable[[str], object] = field(default_factory=lambda: sys.stderr.write)
    kill: Callable[[int, int], None] = os.kill
    pid: Callable[[], int] = os.getpid
    attach: Callable[..., terminal.Attached] = terminal.attach
    """One connection of this terminal to a session's pane (`agent_platform.terminal.attach`)."""

    @property
    def home(self) -> Path:
        return Path(self.environ.get("HOME", str(Path.home())))

    @property
    def private(self) -> Path:
        """The account's private directory of this program (`/tmp/dfx-agent-<uid>`)."""
        return self.socket_root / f"dfx-agent-{self.uid()}"

    def private_state(self) -> str:
        """The private directory, decided once from `os.lstat`: `safe` when it is this account's own (a directory, no
        link, owned by this account, closed to group and others), `missing` when there is none, `unsafe` for anything
        else - a link, another owner, open to others, or one that cannot be read; nothing in it is trusted then."""
        try:
            info = os.lstat(self.private)
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "unsafe"
        unsafe = stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
        return "unsafe" if unsafe or info.st_uid != self.uid() or info.st_mode & 0o077 else "safe"

    def tmux(self) -> str | None:
        """The tmux of the removed local sessions: the first of Homebrew and the system, else the one on `PATH`."""
        return self.first(TMUX_CANDIDATES, "tmux")

    def ssh(self) -> str | None:
        """The person's `ssh`: the system's, else the one on `PATH`; None without one."""
        return self.first(SSH_CANDIDATES, "ssh")

    def first(self, candidates: tuple[str, ...], name: str) -> str | None:
        """The first of `candidates` that exists, else `name` on `PATH`; None when there is none."""
        for candidate in candidates:
            if self.exists(candidate):
                return candidate
        return self.which(name)


def local_for(environ: Mapping[str, str]) -> Local:
    return Local(environ)


def _ask_org(account: Account, local: Local, candidates: list[str]) -> str:
    local.say(f"This account is in several organizations. Which one are {PURPOSE} for?\n")
    for number, org in enumerate(candidates, start=1):
        try:
            name = account.names(org).org or org
        except PlatformError:
            name = org
        local.say(f"  {number}. {name} ({org})\n")
    answer = local.ask(f"Number (1-{len(candidates)}): ").strip()
    if not answer.isdigit() or not 1 <= int(answer) <= len(candidates):
        raise PlatformError("invalid_argument", reason="org_ambiguous", orgs=candidates)
    return candidates[int(answer) - 1]


def choose_workgroup(account: Account, local: Local, org: str | None, wg: str | None) -> tuple[str, str]:
    """`(org, workgroup)` of the new tasks of this program (module docstring, `window install`)."""
    for given in (org, wg):
        if given is not None and not is_uuid7(given):
            raise PlatformError("invalid_argument")
    if wg is not None:
        found = find_org(account, wg)
        if org is not None and found != org:
            raise PlatformError("invalid_argument", reason="wg_not_in_org")
        return found, wg
    if org is None:
        candidates = [str(item["org_id"]) for item in account.me().get("orgs", [])]
        if not candidates:
            raise PlatformError("no_org")
        if len(candidates) == 1:
            org = candidates[0]
        elif local.isatty():
            org = _ask_org(account, local, candidates)
        else:
            raise PlatformError("invalid_argument", reason="org_ambiguous", orgs=candidates)
    return org, str(account.org_log(org).state.default_wg)


# --- what the local session of E-47 left on this computer ---

OLD_ICON = "DFX Agent.command"
"""The desktop icon of the removed local session (KONZEPT E-47, ADR-308)."""
OLD_SERVER = "tmux"
"""The removed local sessions' tmux server in the private directory: its sessions ran Claude Code."""
OLD_LOCK = "bridge.lock"
"""The lock the bridge of the removed local sessions held while it ran."""


def retire_local_session(local: Local) -> list[str]:
    """Ends what the removed local session (KONZEPT E-47) left on this computer and says each in words: the icon
    `DFX Agent.command` (only that file), the old tmux server of local sessions (`kill-server`, which ends the Claude
    Code sessions in it) and the process that holds the old bridge's lock (SIGTERM). The server and the lock are trusted
    only in a safe private directory (`Local.private_state`): in `/tmp` another account could prepare that directory,
    so that a foreign server or a lock held by other processes would be ended; a real old installation only ran in a
    safe one. What it ended, in the order it was ended."""
    ended: list[str] = []
    icon = local.home / "Desktop" / OLD_ICON
    if icon.is_symlink() or icon.is_file():
        icon.unlink()
        ended.append("icon")
        local.say(f'Removed the old icon "DFX Agent" from the desktop: {COMMAND_FILE} replaces it.\n')
    state = local.private_state()
    if state != "safe":
        if state == "unsafe":
            local.say(
                f"Left {local.private} alone: it is not this account's private directory (a link, another owner, open"
                " to others or unreadable), so nothing in it is ended.\n"
            )
        return ended
    binary = local.tmux()
    old = local.private / OLD_SERVER
    if binary is not None and local.exists(str(old)):
        done = local.run([binary, "-S", str(old), "kill-server"], capture_output=True, text=True, check=False)
        if done.returncode == 0:
            ended.append("local_sessions")
            local.say(
                'Ended the local sessions of the old "DFX Agent" on this computer (their tmux server and the Claude'
                " Code running in it); their tasks on agent.dfx.swiss keep their text log.\n"
            )
    lock = local.private / OLD_LOCK
    lsof = local.first(LSOF_CANDIDATES, "lsof")
    if lsof is not None and local.exists(str(lock)):
        found = local.run([lsof, "-t", "--", str(lock)], capture_output=True, text=True, check=False)
        pids = {int(word) for word in found.stdout.split() if word.isdigit()} - {local.pid()}
        for pid in sorted(pids):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                local.kill(pid, signal.SIGTERM)
                ended.append(f"bridge:{pid}")
                local.say(f"Ended the old bridge of the local sessions (process {pid}).\n")
    return ended


COMMAND_FILE = "DFX Cloud Task.command"
COMMAND_TEXT = (
    "#!/bin/sh\n# DFX Cloud Task: every double click starts a new task on agent.dfx.swiss and puts this window into its"
    " agent, which runs there (KONZEPT E-51, E-56; ADR-484, ADR-544)\n"
    "exec {program} window new --wg {wg}\n"
)
PURPOSE = "new tasks of the DFX Cloud Task program"
"""What the organization is chosen for (`choose_workgroup`), when the account has several."""
TITLE = "DFX Cloud Task {when}"
"""The title of a task the program starts: it has no text of its own (the person types to the agent)."""
FOLLOW_WAIT_S = 10
"""How long one read of the text log waits for news: the situation line is read again after each read, so a change of
the task's state shows within this time (the 60 s default of `task follow` serves one call of an agent instead)."""
RETRY_S = tasks.FOLLOW_POLL_S
"""How often the window asks the hub again while it does not answer, or while the agent is not there yet: the poll
interval of `task follow`."""
HUB = "agent.dfx.swiss"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
ON_THIS_COMPUTER = frozenset({"invalid_argument", "state_damaged", "not_paired", "internal"})
"""Error codes the agent tool raises on this computer before a request reaches the hub (`errors.NEXT`)."""
INTERRUPTED = "Ctrl-C does not close this window; close the Terminal window (the task goes on).\n"
HEADER = (
    "Task {task} on agent.dfx.swiss. The session runs there, not on this computer: closing this window does not stop"
    " it. Times are this computer's.\n\n"
)
PANE_STATES = frozenset({"agent_starting", "prompt_delivering", "working", "idle", "suspended", "resuming"})
"""Main session states the window attaches in: the pane is there, or the device wakes a paused session for it."""
STARTING = "The agent of this task is starting on agent.dfx.swiss; this window attaches as soon as it runs."
OPENED = (
    "Task {task}: the agent runs on agent.dfx.swiss. Ctrl-b d leaves it (it keeps running); `agent-platform window"
    " open {again}` comes back.\n"
)
LOST = "The connection to the agent broke ({why}); it keeps running there. Connecting again ...\n"
FAILED = "The terminal of the agent in its VM ended unexpectedly; the agent keeps running there. Trying again ...\n"
GONE = "The agent of this task ended there. This window attaches to the next session of the task.\n"
AGAIN = "This window attaches as soon as a session of the task runs again."
NO_TERMINAL = (
    "This session has no terminal for you there (yet): it may still be starting, be paused (credit or model quota) or"
    " have ended there, its VM may run an older image, or you may no longer read this task; this window tries again."
    " `agent-platform window log {task}` shows the task's text log meanwhile.\n"
)
HUB_BEHIND = (
    "No terminal yet: agent.dfx.swiss runs an older release than the device of this session and cannot promise to keep"
    " the task open while you type, so files could be lost. This window attaches by itself once its update is through."
    " `agent-platform window log {task}` shows the task's text log meanwhile.\n"
)
REFUSED = {"no_terminal": NO_TERMINAL, "flow_unavailable": HUB_BEHIND}
"""What the window says for a refusal of the device that has words of its own, by the device's failure code."""
OUTDATED = (
    "The device of this session runs an older runner without the terminal of this window; it attaches once the device"
    " is updated. `agent-platform window log {task}` shows the task's text log meanwhile.\n"
)


def clean(text: str) -> str:
    """A text of the hub as the terminal may show it: no control characters but line break and tab (an escape
    sequence in a session's output must not act on the person's terminal)."""
    return _CONTROL.sub("", text)


def clock(stamp: object) -> str:
    """The time of an event on this computer's clock, as the window's own lines say it; '' for none."""
    try:
        return time.strftime("%H:%M:%S", time.localtime(parse_time(stamp).timestamp()))
    except CryptoError:
        return ""


def problem(error: PlatformError) -> str:
    """What a failed call to the hub means, in words of the closed lists only."""
    if error.code == "hub_unreachable":
        return f"{HUB} is not reachable (network or hub)."
    if error.code == "hub_timeout":
        return f"{HUB} was reached but did not answer in time (a defect of the hub, not of the network)."
    shown = error.to_json()  # the next step for the code and, where one is written, for its reason
    hub_error = shown.get("hub_error") or shown.get("reason")
    named = f" ({hub_error})" if isinstance(hub_error, str) else ""
    # an error of this computer happened before anything reached the hub: it is no refusal of the hub; an error that
    # carries the hub's own code (`hub_error`, for example `not_paired` for a key the hub does not know) is the hub's
    local = error.code in ON_THIS_COMPUTER and "hub_error" not in error.fields
    who = "This computer stopped it" if local else f"{HUB} refused it"
    if error.code == "device_request_failed":
        who = "The session's device did not finish it"  # the hub passed the request on; the device answered so
    return f"{who}: {error.code}{named}. {shown['next']}"


def _task_id(task: str) -> str:
    if not is_uuid7(task):
        raise PlatformError("invalid_argument")
    return task


# --- the link of the button "tmux starten" and its handler (E-56, change of 2026-12-04) ---

LINK_SCHEME = "dfx-agent"
"""The URL scheme of the button "tmux starten" of the web (`web/src/ui/task-tabs/sessions/TmuxButton.tsx`)."""
LINK = re.compile(r"dfx-agent://open\?task=([0-9a-f-]{36})&session=([0-9a-f-]{36})")
"""The one form of a link the handler takes (`parse_link`): nothing before, between or after the two IDs."""
HANDLER_APP = "DFX Agent Link.app"
HANDLER_ID = "swiss.dfx.agent.link"
HANDLER_SOURCE = "dfx-agent-link.applescript"
"""The applet's source, kept in its bundle: a reinstall compares it and builds nothing when it is the same."""
HANDLER_SCRIPT = (
    '-- DFX Agent Link: opens what the buttons "tmux starten" (a session in Terminal; KONZEPT E-56, ADR-544) and\n'
    '-- "Take over the screen" (a browser in Screen Sharing; ADR-106 section 3a) on agent.dfx.swiss link to.\n'
    "-- It hands the link, as one quoted argument, to `agent-platform window url`, which takes only the exact form\n"
    "-- of these two links and refuses anything else.\n"
    "on open location theLink\n"
    "\ttry\n"
    '\t\tdo shell script quoted form of {program} & " window url " & quoted form of theLink\n'
    "\ton error\n"
    '\t\tdisplay alert "DFX Agent Link could not open the link" message "For a screen, press the button in the browser'
    " again: its link works once. For a session, run `agent-platform window url` with the link in Terminal to see why."
    " If macOS asked whether DFX Agent Link may control Terminal, allow it in System"
    ' Settings > Privacy & Security > Automation."\n'
    "\tend try\n"
    "end open location\n"
    "\n"
    "on run\n"
    '\tdisplay dialog "DFX Agent Link opens a session of agent.dfx.swiss in Terminal when you press'
    ' \\"tmux starten\\" in the browser, and the screen of its browser when you press \\"Take over the screen\\".'
    ' There is nothing to do here." buttons {{"OK"}} default button "OK"\n'
    "end run\n"
)
OSACOMPILE = "/usr/bin/osacompile"
CODESIGN = "/usr/bin/codesign"
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
NO_HANDLER = (
    'This computer is no Mac (no osacompile): the button "tmux starten" of the web cannot open a terminal here; '
    "`agent-platform window open <task_id> --session <session_id>` does the same by hand.\n"
)


def parse_link(link: str) -> tuple[str, str]:
    """`(task, session)` of a link of the button, only in the exact form `LINK` with two UUIDv7; `invalid_argument`
    `link_invalid` for anything else (another scheme, host or parameter, a parameter twice or in another order, upper
    case, an encoded character, a fragment, a line break, a missing or wrong ID)."""
    found = LINK.fullmatch(link) if len(link) <= 120 else None
    if found is None or not is_uuid7(found[1]) or not is_uuid7(found[2]):
        raise PlatformError("invalid_argument", reason="link_invalid")
    return found[1], found[2]


def _applescript(text: str) -> str:
    """`text` as an AppleScript string literal (a path: backslash and double quote escaped, no line break)."""
    if any(char in text for char in "\r\n"):
        raise PlatformError("invalid_argument")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _plist(app: Path) -> dict[str, Any] | None:
    """The `Info.plist` of the bundle `app`, None when there is none or it cannot be read."""
    try:
        with (app / "Contents" / "Info.plist").open("rb") as file:
            found = plistlib.load(file)
    except (OSError, ValueError, ExpatError, AttributeError, TypeError, OverflowError):
        # missing, unreadable, not a plist (`InvalidFileException` is a `ValueError`), cut-off XML, a bad value
        return None
    return found if isinstance(found, dict) else None


def _ours(found: dict[str, Any] | None) -> bool:
    """Whether a bundle's plist is the handler's: its identifier and exactly the scheme `LINK_SCHEME`."""
    if found is None or found.get("CFBundleIdentifier") != HANDLER_ID:
        return False
    types = found.get("CFBundleURLTypes")
    if not isinstance(types, list):
        return False
    return [item.get("CFBundleURLSchemes") if isinstance(item, dict) else None for item in types] == [[LINK_SCHEME]]


def _current(app: Path, source: str) -> bool:
    """The handler at `app` is this one: its plist is ours and it was built from `source`."""
    try:
        built = (app / "Contents" / "Resources" / HANDLER_SOURCE).read_text(encoding="utf-8")
    except OSError:
        return False
    return built == source and _ours(_plist(app))


def _present(path: Path) -> bool:
    """Whether anything lies at `path`, a link included (`os.lstat`: a missing path is no error, any other `OSError`
    is raised - CONTRIBUTING.md "Python versions")."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def _build(local: Local, app: Path, source: str) -> None:
    """Compile the applet into a temporary folder, make it the handler of `LINK_SCHEME` (its plist), sign it again
    (the plist is part of the signature) and put it at `app`, replacing only a former handler of ours."""
    present = _present(app)
    if present and (app.is_symlink() or not _ours(_plist(app))):
        raise PlatformError("install_failed", reason="handler_foreign_app", path=str(app))
    with tempfile.TemporaryDirectory(prefix="dfx-agent-link-") as folder:
        script = Path(folder) / HANDLER_SOURCE
        script.write_text(source, encoding="utf-8")
        built = Path(folder) / HANDLER_APP
        done = local.run([OSACOMPILE, "-o", str(built), str(script)], capture_output=True, text=True, check=False)
        found = _plist(built) if done.returncode == 0 else None
        if found is None:
            raise PlatformError("install_failed", reason="handler_osacompile")
        found.update(
            CFBundleIdentifier=HANDLER_ID,
            CFBundleName="DFX Agent Link",
            CFBundleURLTypes=[{"CFBundleURLName": "DFX Agent session", "CFBundleURLSchemes": [LINK_SCHEME]}],
            LSUIElement=True,
        )
        with (built / "Contents" / "Info.plist").open("wb") as file:
            plistlib.dump(found, file)
        resources = built / "Contents" / "Resources"
        resources.mkdir(parents=True, exist_ok=True)
        (resources / HANDLER_SOURCE).write_text(source, encoding="utf-8")
        signed = local.run(
            [CODESIGN, "--force", "--sign", "-", str(built)], capture_output=True, text=True, check=False
        )
        if signed.returncode != 0:
            raise PlatformError("install_failed", reason="handler_codesign")
        app.parent.mkdir(parents=True, exist_ok=True)
        if present:
            shutil.rmtree(app)
        shutil.move(str(built), str(app))


def install_handler(local: Local) -> dict[str, Any]:
    """The handler of the button's links (module docstring, `window install`): built when it is missing or not the
    current one, registered with Launch Services every time (registering again changes nothing). `{"handler": path,
    "built": bool}`; on a computer without `osacompile` (no Mac) it says so and installs nothing (`handler` None)."""
    if not local.exists(OSACOMPILE):
        local.say(NO_HANDLER)
        return {"handler": None, "built": False}
    app = local.home / "Applications" / HANDLER_APP
    source = HANDLER_SCRIPT.format(program=_applescript(local.program))
    built = not _current(app, source)
    if built:
        _build(local, app, source)
    local.run([LSREGISTER, "-f", str(app)], capture_output=True, text=True, check=False)
    return {"handler": str(app), "built": built}


def _in_terminal(local: Local, command: str) -> dict[str, Any]:
    """`command` in a new Terminal window (`osascript`); without Terminal (no Mac) the command to run by hand. When
    `osascript` fails - most often because the person refused macOS's question whether the program may control
    Terminal - it says so (`terminal_refused`) instead of answering that a window opened; the handler's applet then
    shows an alert (`HANDLER_SCRIPT`)."""
    if not local.exists(OSASCRIPT):
        return {"opened": "none", "open": command}
    # an AppleScript string literal: non-ASCII characters stay as they are (JSON's `\uXXXX` is none)
    script = f'tell application "Terminal" to do script {_applescript(command)}'
    done = local.run(
        [OSASCRIPT, "-e", script, "-e", 'tell application "Terminal" to activate'],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise PlatformError("terminal_refused", open=command)
    return {"opened": "terminal"}


def window_url(local: Local, link: str) -> dict[str, Any]:
    """The window of the session a link of the button names, in a new Terminal window (module docstring)."""
    task, session = parse_link(link)
    command = shlex.join([local.program, "window", "open", task, "--session", session])
    return {"task_id": task, "session_id": session, **_in_terminal(local, command)}


# --- the program on the desktop ---


def window_install(account: Account, local: Local, org: str | None, wg: str | None) -> dict[str, Any]:
    """The desktop program for new cloud tasks of the chosen workgroup and the handler of the button "tmux starten"
    (`install_handler`); it ends what the removed local session left on this computer (module docstring,
    `retire_local_session`)."""
    found_org, chosen = choose_workgroup(account, local, org, wg)
    steps: list[str] = []
    path = local.home / "Desktop" / COMMAND_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = COMMAND_TEXT.format(program=shlex.quote(local.program), wg=chosen)
    try:
        current: str | None = path.read_text(encoding="utf-8")
    except FileNotFoundError:  # CONTRIBUTING.md "Python versions": a missing file, not `Path.exists()`
        current = None
    if current != text:
        path.write_text(text, encoding="utf-8")
        steps.append("icon")
    path.chmod(0o755)
    handler = install_handler(local)
    if handler["built"]:
        steps.append("handler")
    ended = retire_local_session(local)
    return {
        "program": str(path),
        "handler": handler["handler"],
        "org_id": found_org,
        "wg_id": chosen,
        "done": steps,
        "ended": ended,
    }


def window_new(account: Account, local: Local, wg: str | None, model: str | None = None) -> dict[str, Any]:
    """A new task whose main session starts without a first prompt, then its window (module docstring); `model` the
    task's model (ADR-641), None for the person's default."""
    _org, chosen = choose_workgroup(account, local, None, wg)
    title = TITLE.format(when=time.strftime("%Y-%m-%d %H:%M", time.localtime(local.now())))
    created = _create(account, local, chosen, title, model)
    # also after a lost answer, when the task was looked up instead (`_create`): its window names its link
    return {**created, **window_open(account, local, str(created["task_id"]))}


def _create(account: Account, local: Local, wg: str, title: str, model: str | None = None) -> dict[str, Any]:
    """`task_create` under one task ID chosen here: after a lost answer (`errors.unanswered`) the window looks the task
    up before it sends it again, and sends it again only when the hub answers that it does not have it (`not_found`);
    a send that was still in flight then and makes the hub answer `id_conflict` is looked up instead: a retry never
    starts a second task with a second session, and the person never sees the first one as a conflict (ADR-484)."""
    task = uuid7()
    told = False
    while True:
        try:
            return tasks.task_create(account, wg, None, title=title, task=task, model_id=model)
        except PlatformError as error:
            if told and error.fields.get("hub_error") == "id_conflict":
                # an earlier send was still in flight when the lookup answered `not_found`: the task is there
                if _stored(account, local, task):
                    refusals.settled(error)  # exactly this task is there
                    return {"task_id": task}
                raise
            if not unanswered(error):
                raise
            if not told:
                local.say(f"{problem(error)}\n")
                told = True
            failure = error
        if _stored(account, local, task):
            refusals.settled(failure)  # only the answer was lost: the task is there
            return {"task_id": task}
        refusals.again(failure)


def _stored(account: Account, local: Local, task: str) -> bool:
    """Whether the hub has `task`, asked until it answers (no answer, `errors.unanswered`, is asked again and never
    taken as no)."""
    while True:
        local.sleep(RETRY_S)
        try:
            tasks.task_answer(account, task)
        except PlatformError as error:
            if unanswered(error):
                continue
            if error.fields.get("hub_error") == "not_found":
                return False
            raise
        return True


# --- the window ---


def window_open(account: Account, local: Local, task: str, session: str | None = None) -> dict[str, Any]:
    """Opens the window of `task` (module docstring), or of its session `session`; the task must be one the person
    may read."""
    if session is not None and not is_uuid7(session):
        raise PlatformError("invalid_argument")
    answer = tasks.task_answer(account, _task_id(task))
    if session is not None:
        named(account, task, session)  # one of the task's sessions, else refused before anything opens
    # the task's page (`agent_platform.weblinks`), resolved before anything opens
    link = {weblinks.FIELD: weblinks.task_url(account, weblinks.org_of(account, answer["task"]), task)}
    if not local.isatty():
        words = [local.program, "window", "open", task, *([] if session is None else ["--session", session])]
        # no terminal: a new Terminal window, or without the Terminal app (not a Mac) the command to run by hand
        return {"task_id": task, **link, **_in_terminal(local, shlex.join(words))}
    ssh = local.ssh()
    if ssh is None:
        raise PlatformError("ssh_missing")
    return weblinks.beside(Window(account, local, task, ssh, uuid7(), session=session).run(answer), link)


def named(account: Account, task: str, session: str) -> dict[str, Any]:
    """Device, VM, state and the hub's `running` of the session `session`, read on its own (`GET /v1/sessions/{id}`,
    `sessions.session_row`: a task's answer lists only its first sessions); `invalid_argument` `session_not_in_task`
    when it belongs to another task."""
    row = sessions.session_row(account, session)["session"]
    if row.get("task_id") != task:
        raise PlatformError("invalid_argument", reason="session_not_in_task")
    found = {key: row.get(key) for key in ("session_id", "state", "running", "device_id", "vm_id")}
    # what the session does, as the hub stored it (ADR-4759; an older hub sends none)
    return {**found, "meaning": row["meaning"]} if isinstance(row.get("meaning"), dict) else found


ENDED_SESSION = (
    "This session ended on agent.dfx.swiss; the window closes. `agent-platform window open {task}` opens the task's"
    " main session.\n"
)
UNKNOWN_SESSION = (
    "agent.dfx.swiss does not say whether this session still runs (an older hub); this window attaches when its"
    " agent runs and waits until then. Ctrl-b d or closing the window ends it; `agent-platform window open"
    " {task}` opens the task's main session.\n"
)


@dataclass
class Window:
    """One window: its task, the session it is for (None: the task's main session, whichever it is), its own ID (the
    slot of its connections, `terminal.attach`) and the line said last."""

    account: Account
    local: Local
    task: str
    ssh: str
    window: str
    shown: str = ""
    connections: int = 0
    session: str | None = None

    def target(self, answer: dict[str, Any]) -> dict[str, Any] | None:
        """The session this window attaches to now: the named one (`named`), else the task's main session."""
        return tasks.main_session(answer) if self.session is None else named(self.account, self.task, self.session)

    def say(self, line: str) -> None:
        """Says `line` when it is not the one said last."""
        if line != self.shown:
            self.local.say(line)
            self.shown = line

    @refusals.apart()  # the window says each failure to the person and tries again
    def run(self, answer: dict[str, Any]) -> dict[str, Any]:
        """Attach until the person detaches (module docstring)."""
        while True:
            try:
                main = self.target(answer)
                state = None if main is None else main.get("state")
                if self.session is not None and main is not None and main.get("running") is False:
                    # the named session ended (the hub's `running`): its window has nothing to wait for
                    self.local.say(ENDED_SESSION.format(task=self.task))
                    return {"task_id": self.task, "opened": "ended", "connections": self.connections}
                if main is not None and state in PANE_STATES and isinstance(main.get("device_id"), str):
                    wg = answer["task"].get("wg_id")
                    if self.once(str(main["session_id"]), str(main["device_id"]), wg if isinstance(wg, str) else None):
                        return {"task_id": self.task, "opened": "attached", "connections": self.connections}
                else:
                    # no agent yet: it starts (a new session), or the task waits for something the situation names
                    running = None if main is None else main.get("running")
                    if self.session is not None and running is None:
                        # an older hub serves no `running`: the window cannot tell an ended session from one that
                        # starts, keeps waiting for the named session's pane and says so (no client state rule, E-58)
                        self.say(UNKNOWN_SESSION.format(task=self.task))
                    else:
                        access = chosen_access(self.account, answer["task"])
                        self.say(f"{STARTING if running is True else situation(answer, access) + ' ' + AGAIN}\n")
                    self.local.sleep(RETRY_S)
                answer = tasks.task_answer(self.account, self.task)
            except PlatformError as error:
                refused = REFUSED.get(str(error.fields.get("failure")))
                if error.code == "device_request_failed" and refused is not None:
                    self.say(refused.format(task=self.task))
                else:
                    self.say(f"{problem(error)} The agent goes on there; this window tries again.\n")
                self.local.sleep(RETRY_S)
                # read the task again: the refused session may have ended and the task have a next one
                with contextlib.suppress(PlatformError):
                    answer = tasks.task_answer(self.account, self.task)
            except KeyboardInterrupt:
                self.local.say(INTERRUPTED)

    def once(self, session: str, device: str, wg: str | None = None) -> bool:
        """One connection to the session's pane; True when the person detached (the window ends). Files dragged or
        pasted into the window reach the session of a device that places them (`windowfiles.FEATURE`) in the task's
        workgroup `wg`; with another device the keys go to `ssh` unchanged."""
        features = terminal.device_features(self.account, device)
        if terminal.FEATURE not in features:
            self.say(OUTDATED.format(task=self.task))
            self.local.sleep(RETRY_S)
            return False
        keys = device_keys(self.account, device)
        if keys is None:
            raise PlatformError("no_device", reason="device_not_assigned")
        again = self.task if self.session is None else f"{self.task} --session {self.session}"
        self.say(OPENED.format(task=self.task, again=again))
        files = wg if windowfiles.FEATURE in features else None
        found = self.local.attach(self.account, session, self.window, (device, keys), ssh=self.ssh, wg=files)
        self.connections += 1
        self.shown = ""
        if found.status == 0:
            return True
        if found.status == terminal.GONE:
            # a window of the task waits for its next main session; one of a named session closes (`run`)
            self.say(GONE if self.session is None else "")
        elif found.status == terminal.FAILED:
            self.say(FAILED)
            self.local.sleep(RETRY_S)
        else:
            self.say(LOST.format(why=found.local.reason))
            self.local.sleep(RETRY_S)
        return False


# --- the text log (`window log`) ---


@dataclass
class View:
    """What the text log of one task needs to show its events: the members' names, who each author of the org is and
    the types of the operations seen so far."""

    account: Account
    org: str
    names: dict[str, str] | None = None
    provisional: set[str] = field(default_factory=set)
    """Members whose shown name is not their own (an admin gave it, or the invitation, ADR-073)."""
    principals: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    """`author -> (kind, parent)` of the verified org log: `user`, `agent` (with its user) or `device`."""
    operations: dict[str, str] = field(default_factory=dict)

    def who(self, author: str) -> str:
        """The author's name from the same source as the web app (`web/src/ui/names/names.tsx` `personName`: the
        verified profile names of the org, `Account.names`), also for the reader: an agent writes for its person and is
        named by that person's name; a name an admin gave is marked `(provisional)` as in the web app; a device is the
        platform (`agent.dfx.swiss`: a continuation or notice of the platform). An ID only where no name is known:
        `member <id>`, `agent of member <id>`, `agent <id>` or `author <id>`."""
        if self.names is None:
            try:
                found = self.account.names(self.org)
                self.names = dict(found.members)
                self.provisional = {key for key, source in found.sources.items() if source.get("source") != "own"}
                state = self.account.org_log(self.org).state
                self.principals = {p.id: (p.kind, p.parent) for p in state.principals.values()}
            except PlatformError:
                self.names = {}
        kind, parent = self.principals.get(author, (None, None))
        if kind == DEVICE:
            return HUB
        person = parent if kind == AGENT and parent else author
        name = self.names.get(person)
        if name:
            return clean(f"{name} (provisional)" if person in self.provisional else name)
        if kind == AGENT:
            return f"agent of member {person[:8]}" if parent else f"agent {author[:8]}"
        return f"member {author[:8]}" if kind == USER else f"author {author[:8]}"


def _line(when: str, text: str) -> str:
    return f"[{when}] {clean(text)}\n"


def render(view: View, event: dict[str, Any]) -> str:
    """One event of the text log as the window shows it; '' for one it leaves out (hook records)."""
    kind, when = event["kind"], clock(event.get("ts"))
    if event.get("locked"):
        return _line(when, f"(a {kind} this computer cannot open: the workgroup key is missing here)")
    if kind in BLOCKS:
        return BLOCKS[kind](view, when, event)
    text = LINES[kind](view, event["body"]) if kind in LINES else ""
    return _line(when, text) if text else ""


def _prompt(view: View, when: str, event: dict[str, Any]) -> str:
    body = event["body"]
    files = len(body.get("attachments") or [])
    attached = f" ({files} file(s) attached, see the browser)" if files else ""
    return f"\n{_line(when, view.who(event['author']) + ' wrote' + attached + ':')}{clean(body['text'])}\n\n"


def _output(view: View, when: str, event: dict[str, Any]) -> str:
    return f"{_line(when, 'Agent:')}{clean(str(event['body'].get('text', '')))}\n\n"


def _params(view: View, when: str, event: dict[str, Any]) -> str:
    """An operation the session requested; a question to a person (`human.question`, `human.approval`; none is asked
    since ADR-2911) in full."""
    body = event["body"]
    kind = str(body.get("type"))
    view.operations[str(body.get("operation_id"))] = kind
    params = body.get("params")
    question = params.get("question") if isinstance(params, dict) else None
    if isinstance(question, str):
        return f"{_line(when, '? ' + kind + ' - the session asks a person:')}{clean(question)}\n\n"
    return _line(when, "  operation " + kind)


BLOCKS: dict[str, Callable[[View, str, dict[str, Any]], str]] = {
    "prompt": _prompt,
    "session.output": _output,
    "operation.params": _params,
}
"""The kinds shown as a block of their own (who wrote, the agent's answer, a question to a person)."""


def _tool(view: View, body: dict[str, Any]) -> str:
    first = str(body.get("result_summary", "")).split("\n")[0][:200]
    failed = f" - FAILED: {first}" if body.get("is_error") else ""
    return f"  {body.get('name')} {body.get('input_summary', '')}{failed}"


def _result(view: View, body: dict[str, Any]) -> str:
    failed = body.get("error")
    code = f" ({failed.get('code')})" if isinstance(failed, dict) and failed.get("code") else ""
    return f"  operation {view.operations.get(str(body.get('operation_id')), '')} {body.get('status')}{code}"


INSTRUCTION_MARK = "instruction_accepted"
"""The reason of the `session.status` with which the device of a child placed for a parent on another device names the
instruction a turn began with (ADR-631 section 7, `agent_runner.subagents.remote.MARK`): it only orders the turn ends
and is no line of the window, as it is no row of the web's chat (`web/src/core/chat/timeline.ts`); nor is the mark of
the turn's end, `INSTRUCTION_END_MARK` (`agent_runner.subagents.remote.END_REASON`)."""
INSTRUCTION_END_MARK = "instruction_ended"


def _skills(body: dict[str, Any]) -> str:
    """The organization's skill set of a start (ADR-433 section 5): what was loaded, or why it could not be used."""
    source = f"{body.get('repo')} @ {body.get('ref')}" if body.get("repo") else "the organization's setting"
    if body.get("outcome") == "failed":
        return f"! the organization's skills could not be used ({body.get('error')}): {source}"
    count = len(body.get("skills") or [])
    return f"  organization skills: {count} of {source} at {str(body.get('sha') or '')[:12]}"


def _status(view: View, body: dict[str, Any]) -> str:
    if body.get("reason") in (INSTRUCTION_MARK, INSTRUCTION_END_MARK):
        return ""
    if body.get("state") == "waiting":
        return f"! an operation waits for {body.get('waiting_for')}: see the task in the browser"
    if body.get("state") == "skills":
        return _skills(body)
    reason = f" ({body.get('reason')})" if body.get("reason") else ""
    return f"{'!' if body.get('state') == 'failed' else ' '} session {body.get('state')}{reason}"


def _fields(prefix: str, *names: str) -> Callable[[View, dict[str, Any]], str]:
    return lambda _view, body: " ".join([prefix, *(str(body.get(name, "")) for name in names)])


LINES: dict[str, Callable[[View, dict[str, Any]], str]] = {
    "session.tool": _tool,
    "operation.result": _result,
    "session.status": _status,
    "session.file": _fields("  file", "op", "path"),
    "session.error": _fields("! the session reported an error:", "code"),
    "workvm.run": _fields("  work VM", "kind", "state", "command"),
    "workvm.state": _fields("  work VM", "state", "workvm_id"),
}
"""The kinds shown as one line each; the hook records (`session.hook`) are left out."""


STATES = {
    "closed": "The task is closed. A prompt opens it again.",
    "idle": "The session finished its turn and waits for the next prompt.",
    "starting": "The session is starting in its work VM.",
    "unknown": "The session's device does not answer, so nobody can say whether the session still works.",
}
WORKS = "The session works."
PENDING = "Nothing of the task works now: it waits ({reason}) since {since} and goes on by itself."
PENDING_UNKNOWN = (
    "Nothing of the task works now: it waits ({reason}) since {since}. Whether it goes on is unknown: the computer it"
    " depends on does not answer, or the hub has not derived the next step yet."
)
WAITS = "The session waits for an answer of a person (in its window, the browser or `agent-platform task answer`)."
PULL_LACKS = {
    "pull_late_silent": "the hub is late with the review of its pull request and names no reason",
    "pull_late_change_unread": "the hub is late with the review of its pull request: it did not read the change",
    "pull_late_merge_unknown": "the hub is late with the review of its pull request: the merge state is unknown",
    "pull_late_carry_pending": "the hub is late with the review of its pull request: earlier reviews are not judged",
    "pull_late_light_missing": "the hub is late with the light checks of its pull request",
    "pull_late_review2_unread": "the hub is late with the evaluation of Review 2 of its pull request",
    "pull_many_rounds": "its pull request had many rounds of defects and repairs and does not converge",
    "pull_job_again": "the same job of its pull request came again and again without a result",
    "pull_draft": "its pull request is still a draft",
    "pull_conflict": "its pull request has a merge conflict",
    "pull_checks_red": "checks of its pull request failed",
    "pull_review_defects": "a review of its pull request found defects",
    "pull_review_missing": "a review of the current head of its pull request is missing",
    "pull_checks_missing": "checks of its pull request have not run yet",
    "pull_checks_running": "checks of its pull request are running",
    "pull_person": "its pull request waits for a named person",
    "pull_held": "another merge condition of its pull request is not met",
    "pull_undecided": "the hub has not decided on the merge of its pull request yet",
    "pull_unread": "the hub does not know the state of its pull request",
    "pull_hub_merge": "its pull request is ready, and the hub merges it by itself",
}
"""What the pull request furthest from its merge lacks, by the record's reason (`agent_hub.attention.derive`)."""
RECORDS = {
    ("needs_decision", "question"): WAITS,
    ("needs_decision", "approval"): WAITS,
    ("needs_decision", "merge"): "The session finished its turn; its pull request waits for a person's merge.",
    **{("done", reason): f"The session finished its turn; {words}." for reason, words in PULL_LACKS.items()},
    ("needs_decision", "quota_choice"): (
        "The session waits for model quota; a person may let it go on with DFX access (agent-platform task"
        " model-consent --task {task}), otherwise it goes on by itself when the quota is back."
    ),
    ("needs_decision", "assigned"): "The task waits for the person it is assigned to.",
    ("needs_decision", "confirmation"): (
        "A message of the session waits until the person whose account sends it confirms it (`agent-platform vault"
        " held`, `agent-platform vault decide`). Without a decision within 15 minutes it is not sent."
    ),
    ("blocked", "quota_wait"): "The session waits for model quota and goes on by itself when the quota is back.",
    ("blocked", "model_retry"): (
        "The model provider refused the session's last request; the session waits, and the platform continues its turn"
        " by itself."
    ),
    ("needs_decision", "model_refused"): (
        "The model provider refused the session's last request and the platform does not continue it by itself: a"
        " person signs in to the model access again, or a new prompt starts the next turn."
    ),
    ("blocked", "urgency_hold"): (
        "The session is paused by its task's urgency while its organization's free subscription quota is low; it"
        " goes on by itself once the quota is at the threshold of its urgency or above and the pause has lasted at"
        " least 15 minutes; a higher urgency lifts the pause at once when the quota reaches its threshold, and urgent"
        " always does (agent-platform task edit --task {task} --urgency urgent)."
    ),
    ("blocked", "wake_pending"): (
        "A step the session waited for has ended; the platform is waking the session, which goes on by itself."
    ),
    ("blocked", "wake_unknown"): (
        "A step the session waited for has ended, but the session's device is not reachable: whether the session works"
        " is unknown. The platform wakes it when the device is back; after an hour without it the task counts as stuck."
    ),
    ("blocked", "wake_undelivered"): (
        "The task is stuck: a step the session waited for has ended, but the platform could not wake the session for it"
        " and has given up. A prompt continues it."
    ),
    ("done", "unstarted"): "Nobody has started an agent on this task yet; a prompt starts it.",
    ("pending", "repair_place"): (
        "The task repairs an ignored row and waits for a free place, because only a few such repairs of an organization"
        " run at the same time; the platform starts it by itself, and a prompt starts it at once."
    ),
    ("blocked", "ended_early"): (
        "The session ended its last turn or an earlier one with a question, an announced step or open work, and no turn"
        " finished that work since: the task is not finished; a prompt starts the next turn."
    ),
    ("blocked", "end_unchecked"): (
        "The session finished its turn; whether the work is finished is unknown, because nobody checked whether the"
        " turn stopped early."
    ),
    ("blocked", "result_unread"): (
        "The session finished its turn while an operation or a subagent was still at work, and has not read that result"
        " yet; a prompt starts the next turn."
    ),
    ("blocked", "pull_missing"): (
        "The session finished its turn, but it changed a repository and no pull request holds the changes; closing the"
        " task would lose them."
    ),
    ("blocked", "terminal_open"): (
        "The session finished its turn; a terminal is attached to it, so the hub does not close the task before it is"
        " detached."
    ),
    ("blocked", "files_unsaved"): (
        "The session finished its turn, but it holds files git does not; closing the task would lose them."
    ),
    ("blocked", "files_unknown"): (
        "The session finished its turn; whether git holds all its files is unknown, because its computer has not said"
        " so or a subagent is still open, so the hub does not close the task."
    ),
}
"""What the hub's attention record of the task (`agent_hub.attention.derive`, the start page's situations) means for
the person at the window, by category and reason."""
CATEGORIES = {
    "needs_decision": "The task waits for a decision of a person ({reason}); the browser shows which.",
    "blocked": "The task is stuck ({reason}): somebody must push it; the browser shows what.",
}
"""The words for every other reason of the two categories that need a person."""
GOES_ON = frozenset({"quota_wait", "urgency_hold", "model_retry", "wake_pending"})
"""The `blocked` reasons whose words say that the task goes on by itself: nobody knows that while the record's next step
is `unknown` (KONZEPT E-106, ADR-4783)."""


def _record(row: dict[str, Any], record: object) -> str | None:
    """The words of the task's attention record (`RECORDS`, else `CATEGORIES`), None for a record of another task or
    for one without words of its own in a category that needs nobody (`working`, `pending`, `unknown`, `done`)."""
    if not isinstance(record, dict) or record.get("task_id") != row.get("task_id"):
        return None
    key = (str(record.get("category")), str(record.get("reason")))
    if key[0] == "blocked" and key[1] in GOES_ON and record.get("hub_next") == "unknown":
        return REASONS["task_unknown"]
    found = RECORDS.get(key) or CATEGORIES.get(key[0])
    return None if found is None else found.format(task=row.get("task_id"), reason=key[1])


def situation(answer: dict[str, Any], access: str | None = None) -> str:  # noqa: PLR0911 - one sentence per situation
    """The task's situation in one plain sentence (state, its reason and the next step, `access` as `diagnose.task_next`
    takes it); a closed task is closed even when a question was left open; any other one that waits for a person or is
    stuck says why (`_record`)."""
    row = answer["task"]
    state = row.get("state")
    if state == "scheduling":
        return f"The task waits for a place to run ({tasks.waiting_reason(row)}): {task_next(row)}"
    if state == "failed":
        reason = row.get("state_reason") or "no reason given"
        step = task_next(row, tasks.main_session(answer), access)
        return f"The session failed ({reason}): {step} A prompt starts it again."
    said = None if state == "closed" else _record(row, answer.get("attention"))
    if said is not None:
        return said
    now = datetime.now(UTC)
    slow = start_stuck(answer, now)
    if slow is not None:
        return f"The session's start is stuck: {slow['next']}"
    if resume_stuck(answer, now):
        return f"The session's resume is stuck: {REASONS['session_resume_stuck']}"
    if state == "pending":
        words = PENDING_UNKNOWN if hub_next(answer) == "unknown" else PENDING
        return words.format(reason=row.get("state_reason") or "unknown cause", since=row.get("state_at"))
    # a resting task may go on by itself, and what nobody knows is said as such (KONZEPT E-106, ADR-4783)
    stands = {"continues": "task_continues", "unknown": "task_unknown"}.get(str(hub_next(answer)))
    return REASONS[stands] if stands is not None and state == "idle" else STATES.get(str(state), WORKS)


def window_log(account: Account, local: Local, task: str, rounds: int | None = None) -> dict[str, Any]:
    """The text log of `task` from its beginning and live, with its situation and the hub's reachability in words;
    `rounds` ends it after so many reads (tests), else it runs until the window closes."""
    _task_id(task)
    local.say(HEADER.format(task=task))
    log = Log(account, local, task)
    count = 0
    while rounds is None or count < rounds:
        count += 1
        try:
            log.read()
        except KeyboardInterrupt:
            local.say(INTERRUPTED)
    return {"task_id": task, "url": log.url, "rounds": count, "next_after": log.after}


EXPIRED = "== Records of tools and reads from before {time} are no longer stored. The conversation is complete.\n"
"""Said once, above the log of a task that reaches back further than they are kept (ADR-3022)."""


@dataclass
class Log:
    """The text log of one task as the window reads it: the position read so far, the line said last and the view."""

    account: Account
    local: Local
    task: str
    after: int = 0
    shown: str = ""
    view: View | None = None
    url: str | None = None
    """The link of the task's page, as the last read named it (`tasks.task_follow`, `agent_platform.weblinks`)."""

    def say(self, line: str, stamp: str = "") -> None:
        """Says the situation `line` when it is not the one said last."""
        if line != self.shown:
            self.local.say(f"{line}{stamp}\n")
            self.shown = line

    def read(self) -> None:
        """One read: the new events and the situation, or what failed and a pause before the next try."""
        try:
            found = tasks.task_follow(self.account, self.task, self.after, FOLLOW_WAIT_S if self.after else 0)
            answer = tasks.task_answer(self.account, self.task)
            access = chosen_access(self.account, answer["task"])
            view = self.view or View(self.account, find_org(self.account, str(answer["task"]["wg_id"])))
        except PlatformError as error:
            now = time.strftime("%H:%M:%S", time.localtime(self.local.now()))
            retry = f"The session goes on there; this window tries again every {RETRY_S:.0f} s."
            self.say(f"== {problem(error)} {retry}", f" ({now})")
            self.local.sleep(RETRY_S)
            return
        self.view = view
        self.url = found["url"]
        before = found["contents_expired_before"]
        if self.after == 0 and isinstance(before, str):
            self.local.say(EXPIRED.format(time=clean(before)))
        for event in found["events"]:
            self.local.say(render(view, event))
        self.after = found["next_after"]
        self.say(f"== {situation(answer, access)}")


# --- command line ---


def _install(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_install(account, local_for(context.environ), args.org, args.wg)


def _new(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_new(account, local_for(context.environ), args.wg, args.model)


def _open(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_open(account, local_for(context.environ), args.task, args.session)


def _url(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """`window url` opens no account itself: for a session's link it asks the hub nothing, for a screen's link the
    process of its own signs the one connection the person's pass in the link opens (`screenlink.serve`)."""
    if args.link == "-":
        return screenlink.serve(context.home, context.read_stdin(screenlink.LINK_CHARS))
    local = local_for(context.environ)
    if args.link.startswith(screenlink.PREFIX):
        return screenlink.start(local.program, context.home, args.link)
    return window_url(local, args.link)


def _log(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_log(account, local_for(context.environ), args.task)


WORDS = "fenster window cloud programm program schreibtisch desktop"


def register(tree: Tree) -> None:
    group = tree.group("window", "a cloud task's agent in a terminal of this computer (KONZEPT E-51, E-56)")
    sub = tree.command(
        group,
        "install",
        _install,
        "put the DFX Cloud Task program on the desktop and register the handler of the web's tmux button",
        writes=True,
        example="agent-platform window install",
        words="schreibtischprogramm desktopprogramm installieren install icon " + WORDS,
        then="a double click on DFX Cloud Task",
    )
    sub.add_argument("--org", help="the organization (default: the only one, else asked)")
    sub.add_argument("--wg", help="the workgroup of the tasks (default: the organization's default workgroup)")
    sub = tree.command(
        group,
        "new",
        _new,
        "a new task on the platform, its session opened in this terminal (tmux over SSH)",
        writes=True,
        example="agent-platform window new",
        words="cloudtask cloudaufgabe neu terminal " + WORDS,
        then="agent-platform window open <task_id>",
    )
    sub.add_argument("--wg", help="the workgroup (default: the default workgroup of the only organization)")
    sub.add_argument("--model", help="the task's model, a model ID of `agent-platform models` (default: the settings')")
    sub = tree.command(
        group,
        "open",
        _open,
        "attach this terminal to a task's session again (any task you may read, also from another computer)",
        example="agent-platform window open <task_id> --session <session_id>",
        words="wiederöffnen reopen öffnen open wieder attach tmux ssh subagent unteragent " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
    sub.add_argument("--session", help="a session of the task, also a subagent's (default: the task's main session)")
    sub = tree.add(
        group,
        "url",
        _url,
        "open what a link of the web's buttons names: a session's window (dfx-agent://open?task=...&session=...) in "
        "Terminal, or the screen the person takes over (dfx-agent://screen?...) in Screen Sharing",
        common=False,
        example="agent-platform window url 'dfx-agent://open?task=<task_id>&session=<session_id>'",
        words="tmuxknopf tmuxbutton link knopf button handler url " + WORDS,
    )
    sub.add_argument("link", help="the link exactly as the web's button follows it (- reads a screen's link on stdin)")
    sub = tree.command(
        group,
        "log",
        _log,
        "the text log of a task, live and from its beginning",
        example="agent-platform window log <task_id>",
        words="textprotokoll textlog verlauf history live " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
