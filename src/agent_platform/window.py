"""The window of a cloud task (KONZEPT E-51, ADR-484; 11-agent-access.md section 8.4): a program on the desktop asks for
a text, which becomes a normal task of agent.dfx.swiss and its first prompt; a tmux window on the person's computer then
shows the task's text log from its beginning and live, and sends further prompts.

The task is an ordinary platform task: it is created with `tasks.task_create` (`POST /v1/tasks` with the sealed
`task.meta` and `prompt`, as `task create` and the browser do), placed by the hub, and runs in a work VM with the
platform harness. Every prompt of the window is `tasks.task_prompt` (`POST /v1/tasks/{task}/prompts`, as the browser's
composer), every line it shows comes from `tasks.task_follow` (the task's text log, E-46) and `tasks.task_answer`.
On the computer nothing runs but the window, and only while it is open: no Claude Code, no model access, no runner, no
VM, no service, nothing as root, no device. The window sends nothing when it closes, so closing it, sleep, a lost
network or a switched-off computer never stop, pause or change the session.

- `window install [--org ORG] [--wg WG]`: puts `DFX Cloud Task.command` on the desktop - a double click opens Terminal,
  which runs `agent-platform window new --wg <wg>`. The workgroup is chosen here once (`choose_workgroup`): `--wg`,
  else the default workgroup of `--org`, else of the account's only organization; with several, in a terminal, of the
  one the person picks from a numbered list, otherwise `org_ambiguous` naming them (`orgs`). Without tmux it runs
  `brew install tmux` (no Homebrew: `tmux_missing`). It ends what the local session of KONZEPT E-47 left on this
  computer, which this program replaces (ADR-484 section "The local session is removed", `retire_local_session`): the
  icon `DFX Agent.command` on the desktop, the private tmux server of local sessions with the Claude Code sessions in
  it, and the bridge that carried them to the platform; it says in words what it ended. Nothing else.
- `window new [--wg WG] [--text TEXT|-]`: asks for the text in the terminal (Enter sends, a line ending in `\\` goes
  on in the next line) unless `--text` gives it, creates the task with it and opens its window. After a lost answer
  of the hub, Enter looks the task up under its ID and sends it again only when the hub does not know it.
- `window open TASK`: the window of any task the person may read, also one not created here and on another computer;
  in a terminal this terminal becomes its tmux client (one attached `new-session` creates it, or it attaches to the
  running one), otherwise a Terminal window opens that does, and without Terminal the command is named. Closing the
  Terminal window ends the window (`destroy-unattached`), not the task; a client that cannot attach creates nothing.
- `window list`: the windows on this computer.
- `window log TASK` / `window input TASK`: the two panes of a window (`open` starts them), the text log and the prompt
  line. The log names every author by the name the web app shows (`View.who`: an agent by its person, a device as
  agent.dfx.swiss, an ID only without a name). Both say in plain words what the person needs to know: the hub not
  reachable (and again reachable), the task waiting for a place to run with its reason, starting, a start that is
  stuck, working, waiting for an answer, finished its turn, failed, closed; a prompt that was not sent stays and is
  sent again with Enter on an empty line, and a new text that replaces it says so.

The windows live on their own tmux server, `window` in the account's private directory `/tmp/dfx-agent-<uid>` (0700,
`Local.socket`), named `w-<task_id>`. Nothing of the screen is read or recorded (E-46): the panes print text they read
from the hub, and the text the person writes goes to the hub as a prompt.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform import tasks
from agent_platform.account import Account
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.diagnose import REASONS, start_stuck, task_next
from agent_platform.errors import PlatformError
from agent_platform.orgs import find_org
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import AGENT, DEVICE, USER

SOCKET_ROOT = Path("/tmp")
TMUX_CANDIDATES = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")
BREW_CANDIDATES = ("/opt/homebrew/bin/brew", "/usr/local/bin/brew")
LSOF_CANDIDATES = ("/usr/sbin/lsof", "/usr/bin/lsof")
OSASCRIPT = "/usr/bin/osascript"
STATE_OPTION = "status-right"


@dataclass
class Local:
    """This computer as the commands see it; tests replace the programs, the paths and the clock."""

    environ: Mapping[str, str]
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    execv: Callable[..., Any] = os.execv
    exists: Callable[[str], bool] = os.path.exists
    which: Callable[[str], str | None] = shutil.which
    uid: Callable[[], int] = os.getuid
    isatty: Callable[[], bool] = field(default_factory=lambda: sys.stdin.isatty)
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    socket_root: Path = SOCKET_ROOT
    program: str = field(default_factory=lambda: os.path.abspath(sys.argv[0]))
    ask: Callable[[str], str] = input
    """A question in the terminal (the choice of the organization, the text of a new task, the prompt line)."""
    say: Callable[[str], object] = field(default_factory=lambda: sys.stderr.write)
    kill: Callable[[int, int], None] = os.kill
    pid: Callable[[], int] = os.getpid

    @property
    def home(self) -> Path:
        return Path(self.environ.get("HOME", str(Path.home())))

    @property
    def private(self) -> Path:
        """The account's private directory of this program (`/tmp/dfx-agent-<uid>`)."""
        return self.socket_root / f"dfx-agent-{self.uid()}"

    def socket(self) -> Path:
        """The socket of the windows' tmux server in the private directory, which is created 0700 when missing;
        `local_unavailable` (`window_socket_dir_unsafe`) for a link, a directory of another account or one that group or
        others may enter."""
        folder = self.private
        with contextlib.suppress(FileExistsError):
            os.mkdir(folder, 0o700)
        if self.private_state() != "safe":
            raise PlatformError("local_unavailable", reason="window_socket_dir_unsafe")
        return folder / SOCKET_NAME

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
        """The tmux to use: the first of Homebrew and the system, else the one on `PATH`; None without tmux."""
        return self.first(TMUX_CANDIDATES, "tmux")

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
    Code sessions in it) and the process that holds the old bridge's lock (SIGTERM). The windows' own server in the
    same directory is not touched. The server and the lock are trusted only in a safe private directory
    (`Local.private_state`): in `/tmp` another account could prepare that directory, so that a foreign server or a lock
    held by other processes would be ended; a real old installation only ran in a safe one. What it ended, in the order
    it was ended."""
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
    "#!/bin/sh\n# DFX Cloud Task: every double click asks for a text and starts a new task on agent.dfx.swiss that runs"
    " there; this window only shows and prompts it (KONZEPT E-51, ADR-484)\n"
    "exec {program} window new --wg {wg}\n"
)
PURPOSE = "new tasks of the DFX Cloud Task program"
"""What the organization is chosen for (`choose_workgroup`), when the account has several."""
SOCKET_NAME = "window"
PREFIX = "w-"
INPUT_ROWS = "6"
FOLLOW_WAIT_S = 10
"""How long one read of the text log waits for news: the situation line is read again after each read, so a change of
the task's state shows within this time (the 60 s default of `task follow` serves one call of an agent instead)."""
RETRY_S = tasks.FOLLOW_POLL_S
"""How often the text log asks the hub again while it does not answer: the poll interval of `task follow`."""
HUB = "agent.dfx.swiss"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
ASK_FIRST = "> "
ASK_MORE = "  "
ON_THIS_COMPUTER = frozenset({"invalid_argument", "state_damaged", "not_paired", "internal"})
"""Error codes the agent tool raises on this computer before a request reaches the hub (`errors.NEXT`)."""
PASTE_S = 0.05
"""How soon the next line must be there to belong to the same paste (a person types slower than that after Enter)."""
INTERRUPTED = "Ctrl-C does not close this window; close the Terminal window (the task goes on).\n"
HEADER = (
    "Task {task} on agent.dfx.swiss. The session runs there, not on this computer: closing this window does not stop"
    " it. Times are this computer's.\n\n"
)
HELP = (
    "Write a prompt and press Enter to send it to the task's session on agent.dfx.swiss; end a line with \\ to go on"
    " in the next line, a paste is one prompt. /approve or /decline [comment] answer an approval, /help shows this."
    " Closing this window"
    " does not stop the task: open it again with `agent-platform window open {task}`.\n"
)


def window_name(task: str) -> str:
    """`w-<task>` for a task ID (`invalid_argument` for anything else)."""
    if not is_uuid7(task):
        raise PlatformError("invalid_argument")
    return PREFIX + task


def clean(text: str) -> str:
    """A text of the hub as the terminal may show it: no control characters but line break and tab (an escape
    sequence in a session's output must not act on the person's terminal)."""
    return _CONTROL.sub("", text)


def _server(local: Local) -> tuple[str, Path]:
    """The tmux program and the windows' tmux server; a missing tmux or an unsafe directory is refused with a reason of
    the window (`window_tmux`, `window_socket_dir_unsafe`), whose next step names `window install`."""
    binary = local.tmux()
    if binary is None:
        raise PlatformError("tmux_missing", reason="window_tmux")
    return binary, local.socket()


def _tmux(local: Local, binary: str, socket: Path, *args: str) -> Any:
    return local.run(
        [binary, "-S", str(socket), *args], capture_output=True, text=True, check=False, env=dict(local.environ)
    )


def burst(descriptor: int = 0) -> bool:
    """Whether more input is waiting on `descriptor` right now: the next line of a paste, which arrives in one burst
    while a person types a new line only after Enter."""
    return bool(select.select([descriptor], [], [], PASTE_S)[0])


def line_editor() -> None:
    """The terminal's line editor for the questions (`readline`, where Python has it): lines longer than the
    terminal's own line limit and a paste with line breaks reach `input` whole."""
    with contextlib.suppress(ImportError):
        importlib.import_module("readline")


More = Callable[[], bool] | None
"""Whether the next line belongs to the same text (`burst` on standard input when None)."""


def read_text(local: Local, more: More = None) -> str:
    """One text from the terminal: Enter ends it, a line ending in `\\` goes on in the next line, and the lines of a
    paste (they arrive together, `more`) stay one text; '' for an empty line. EOFError when the input ended."""
    more = more or burst
    lines: list[str] = []
    while True:
        try:
            line = local.ask(ASK_MORE if lines else ASK_FIRST)
        except EOFError:
            if not lines:
                raise
            return "\n".join(lines)  # the input ended after a text (a pipe): the text counts, the next read ends
        if line.endswith("\\"):
            lines.append(line[:-1])
            continue
        lines.append(line)
        if not more():
            return "\n".join(lines)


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
    shown = error.to_json()  # the next step for the code and, where one is written, for its reason
    hub_error = shown.get("hub_error") or shown.get("reason")
    named = f" ({hub_error})" if isinstance(hub_error, str) else ""
    # an error of this computer happened before anything reached the hub: it is no refusal of the hub; an error that
    # carries the hub's own code (`hub_error`, for example `not_paired` for a key the hub does not know) is the hub's
    local = error.code in ON_THIS_COMPUTER and "hub_error" not in error.fields
    who = "This computer stopped it" if local else f"{HUB} refused it"
    return f"{who}: {error.code}{named}. {shown['next']}"


# --- the program on the desktop ---


def window_install(account: Account, local: Local, org: str | None, wg: str | None) -> dict[str, Any]:
    """The desktop program for new cloud tasks of the chosen workgroup, with tmux when it is missing; it ends what the
    removed local session left on this computer (module docstring, `retire_local_session`)."""
    found_org, chosen = choose_workgroup(account, local, org, wg)
    steps: list[str] = []
    if local.tmux() is None:
        brew = local.first(BREW_CANDIDATES, "brew")
        if brew is None:
            raise PlatformError("tmux_missing", reason="window_no_homebrew")
        if local.run([brew, "install", "tmux"], check=False).returncode != 0:
            raise PlatformError("tmux_missing", reason="window_brew_failed")
        steps.append("tmux")
    path = local.home / "Desktop" / COMMAND_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = COMMAND_TEXT.format(program=shlex.quote(local.program), wg=chosen)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        steps.append("icon")
    path.chmod(0o755)
    ended = retire_local_session(local)
    return {"program": str(path), "org_id": found_org, "wg_id": chosen, "done": steps, "ended": ended}


def window_new(account: Account, local: Local, wg: str | None, text: str | None, more: More = None) -> dict[str, Any]:
    """A new task whose text and first prompt is the person's text, then its window (module docstring)."""
    _org, chosen = choose_workgroup(account, local, None, wg)
    created = _create(account, local, chosen, _ask(local, more) if text is None else text)
    task = created["task_id"]
    local.say(f"Task created: {created['title']} ({task}). It runs on {HUB}; this window only shows and prompts it.\n")
    return {**created, **window_open(account, local, task)}


def _ask(local: Local, more: More) -> str:
    """The text of a new task, asked in the terminal until it is not blank (a paste is one text, `read_text`);
    `invalid_argument` when the input ends."""
    line_editor()
    local.say(f"What should the new task on {HUB} do? Enter sends, a line ending in \\ goes on, a paste is one text.\n")
    try:
        while not (text := read_text(local, more)).strip():
            pass
    except EOFError:
        raise PlatformError("invalid_argument", reason="text") from None
    return text


def _create(account: Account, local: Local, wg: str, text: str) -> dict[str, Any]:
    """`task_create` with one task ID; after a lost answer (`hub_unreachable`, in a terminal) the person presses Enter
    and the task is looked up under that ID first: found, it is the task; only `not_found` sends it again (a second
    sealing under a known ID would be refused as `id_conflict`); any other answer is said and asked again."""
    task = uuid7()
    while True:
        try:
            return tasks.task_create(account, wg, text, task=task)
        except PlatformError as error:
            local.say(f"Creating the task did not finish: {problem(error)}\n")
            if error.code != "hub_unreachable" or not local.isatty():
                raise
        while True:
            local.ask("Press Enter to try again (Ctrl-C gives up): ")
            try:
                tasks.task_answer(account, task)
            except PlatformError as error:
                if error.fields.get("hub_error") == "not_found":
                    break  # the hub does not know the task: send it again
                local.say(f"Whether the task was created is not known yet: {problem(error)}\n")
                continue
            return {"task_id": task, "wg_id": wg, "title": tasks.derive_title(text)}


# --- the window ---


def window_open(account: Account, local: Local, task: str) -> dict[str, Any]:
    """Opens the window of `task` (module docstring); the task must be one the person may read."""
    name = window_name(task)
    tasks.task_answer(account, task)
    if not local.isatty():
        command = shlex.join([local.program, "window", "open", task])
        if not local.exists(OSASCRIPT):
            # no terminal and no Terminal app (not a Mac): the task is there, the window opens with this command
            return {"task_id": task, "window": name, "opened": "none", "open": command}
        script = f'tell application "Terminal" to do script {json.dumps(command)}'
        local.run([OSASCRIPT, "-e", script, "-e", 'tell application "Terminal" to activate'], check=False)
        return {"task_id": task, "window": name, "opened": "terminal"}
    binary, socket = _server(local)
    target = f"={name}:"  # the exact target of the session for a command that takes a pane or window
    chain = [binary, "-S", str(socket)]
    if _tmux(local, binary, socket, "has-session", "-t", f"={name}").returncode == 0:
        chain += ["attach-session", "-t", f"={name}"]
    else:
        # created attached, in one chain: a client that cannot attach creates nothing
        chain += ["new-session", "-s", name, "--", local.program, "window", "log", task]
        chain += [";", "split-window", "-v", "-l", INPUT_ROWS, "-t", target, "--"]
        chain += [local.program, "window", "input", task]
        # a pane that ended keeps its last words on the screen (never silently)
        chain += [";", "set-option", "-t", target, "remain-on-exit", "on"]
        chain += [";", "set-option", "-t", target, STATE_OPTION, f"{HUB} task {task[:8]}"]
    # set while attached: closing the Terminal window ends the window and its panes, never the task
    local.execv(binary, [*chain, ";", "set-option", "-t", target, "destroy-unattached", "on"])
    return {"task_id": task, "window": name, "opened": "attached"}


def window_list(local: Local) -> dict[str, Any]:
    """The windows of this computer: task and attached terminals."""
    binary, socket = _server(local)
    done = _tmux(local, binary, socket, "list-sessions", "-F", "#{session_name} #{session_attached}")
    windows = []
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        name, _space, attached = line.partition(" ")
        task = name.removeprefix(PREFIX)
        if name != task and is_uuid7(task) and attached.isdigit():
            windows.append({"task_id": task, "attached": int(attached)})
    return {"windows": windows}


# --- the text log (pane `window log`) ---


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
    return _line(when, LINES[kind](view, event["body"])) if kind in LINES else ""


def _prompt(view: View, when: str, event: dict[str, Any]) -> str:
    body = event["body"]
    files = len(body.get("attachments") or [])
    attached = f" ({files} file(s) attached, see the browser)" if files else ""
    return f"\n{_line(when, view.who(event['author']) + ' wrote' + attached + ':')}{clean(body['text'])}\n\n"


def _output(view: View, when: str, event: dict[str, Any]) -> str:
    return f"{_line(when, 'Claude:')}{clean(str(event['body'].get('text', '')))}\n\n"


def _params(view: View, when: str, event: dict[str, Any]) -> str:
    """An operation the session requested; a question to a person (`human.question`, `human.approval`) in full."""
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
"""The kinds shown as a block of their own (who wrote, Claude's answer, a question to a person)."""


def _tool(view: View, body: dict[str, Any]) -> str:
    first = str(body.get("result_summary", "")).split("\n")[0][:200]
    failed = f" - FAILED: {first}" if body.get("is_error") else ""
    return f"  {body.get('name')} {body.get('input_summary', '')}{failed}"


def _result(view: View, body: dict[str, Any]) -> str:
    failed = body.get("error")
    code = f" ({failed.get('code')})" if isinstance(failed, dict) and failed.get("code") else ""
    return f"  operation {view.operations.get(str(body.get('operation_id')), '')} {body.get('status')}{code}"


def _status(view: View, body: dict[str, Any]) -> str:
    if body.get("state") == "waiting":
        return f"! an operation waits for {body.get('waiting_for')}: see the task in the browser"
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
    "closed": "The task is closed. A prompt written below opens it again.",
    "idle": "The session finished its turn and waits for the next prompt.",
    "starting": "The session is starting in its work VM.",
}
WORKS = "The session works."
WAITS = "The session waits for an answer of a person: write it below (/approve or /decline for an approval)."
RECORDS = {
    ("needs_decision", "question"): WAITS,
    ("needs_decision", "approval"): WAITS,
    ("needs_decision", "merge"): "The session finished its turn; its pull request waits for the merge.",
    ("needs_decision", "quota_choice"): (
        "The session waits for model quota; a person may let it go on with DFX access (agent-platform task"
        " model-consent --task {task}), otherwise it goes on by itself when the quota is back."
    ),
    ("needs_decision", "assigned"): "The task waits for the person it is assigned to.",
    ("blocked", "quota_wait"): "The session waits for model quota and goes on by itself when the quota is back.",
    ("done", "unstarted"): "Nobody has started an agent on this task yet; a prompt written below starts it.",
}
"""What the hub's attention record of the task (`agent_hub.attention.derive`, the start page's situations) means for
the person at the window, by category and reason."""
CATEGORIES = {
    "needs_decision": "The task waits for a decision of a person ({reason}); the browser shows which.",
    "blocked": "The task is stuck ({reason}): somebody must push it; the browser shows what.",
}
"""The words for every other reason of the two categories that need a person."""


def _record(row: dict[str, Any], record: object) -> str | None:
    """The words of the task's attention record (`RECORDS`, else `CATEGORIES`), None for a record of another task or
    of a category that needs nobody (`working`, `done`)."""
    if not isinstance(record, dict) or record.get("task_id") != row.get("task_id"):
        return None
    key = (str(record.get("category")), str(record.get("reason")))
    found = RECORDS.get(key) or CATEGORIES.get(key[0])
    return None if found is None else found.format(task=row.get("task_id"), reason=key[1])


def situation(answer: dict[str, Any]) -> str:
    """The task's situation in one plain sentence (state, its reason and the next step); a closed task is closed even
    when a question was left open; any other one that waits for a person or is stuck says why (`_record`)."""
    row = answer["task"]
    state = row.get("state")
    if state == "scheduling":
        return f"The task waits for a place to run ({tasks.waiting_reason(row)}): {task_next(row)}"
    if state == "failed":
        reason = row.get("state_reason") or "no reason given"
        return f"The session failed ({reason}): {task_next(row)} A prompt written below starts it again."
    said = None if state == "closed" else _record(row, answer.get("attention"))
    if said is not None:
        return said
    if start_stuck(answer, datetime.now(UTC)):
        return f"The session's start is stuck: {REASONS['session_start_stuck']}"
    return STATES.get(str(state), WORKS)


def window_log(account: Account, local: Local, task: str, rounds: int | None = None) -> dict[str, Any]:
    """The text log of `task` from its beginning and live, with its situation and the hub's reachability in words;
    `rounds` ends it after so many reads (tests), else it runs until the window closes."""
    window_name(task)
    local.say(HEADER.format(task=task))
    log = Log(account, local, task)
    count = 0
    while rounds is None or count < rounds:
        count += 1
        try:
            log.read()
        except KeyboardInterrupt:
            local.say(INTERRUPTED)
    return {"task_id": task, "rounds": count, "next_after": log.after}


@dataclass
class Log:
    """The text log of one task as the window reads it: the position read so far, the line said last and the view."""

    account: Account
    local: Local
    task: str
    after: int = 0
    shown: str = ""
    view: View | None = None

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
            view = self.view or View(self.account, find_org(self.account, str(answer["task"]["wg_id"])))
        except PlatformError as error:
            now = time.strftime("%H:%M:%S", time.localtime(self.local.now()))
            retry = f"The session goes on there; this window tries again every {RETRY_S:.0f} s."
            self.say(f"== {problem(error)} {retry}", f" ({now})")
            self.local.sleep(RETRY_S)
            return
        self.view = view
        for event in found["events"]:
            self.local.say(render(view, event))
        self.after = found["next_after"]
        self.say(f"== {situation(answer)}")


# --- the prompt line (pane `window input`) ---


KEPT = "press Enter on an empty line to send it again, or write a new text instead."
TOO_LONG = (
    "NOT sent: the text has {length} characters, a prompt at most {most}. It is not kept: send it in parts, or attach"
    " it as a file in the browser.\n"
)
UNSURE = (
    "NOT confirmed: {why} It may have arrived all the same - the log above shows it when it did, so look there before"
    " you send it again. Your text is kept: "
)
"""A send whose answer did not come (no answer of the hub, or Ctrl-C while sending): it may have reached the hub."""
QUEUED = (
    "The session takes it after the prompts that wait before it, as every prompt"
    " (agent-platform task queue --task {task} lists them)."
)


def _prompt_text(text: str) -> str | None:
    """The prompt of a line: an answer for /approve and /decline, None for /help, else the text itself."""
    word, _space, rest = text.strip().partition(" ")
    if word in ("/approve", "/decline"):
        return tasks.answer_text(word[1:], rest or None)
    return None if word == "/help" else text


def window_input(account: Account, local: Local, task: str, more: More = None) -> dict[str, Any]:
    """Reads prompts until the input ends and sends each to the task (module docstring); Ctrl-C and, in a terminal,
    Ctrl-D are said in words and the prompt line goes on."""
    window_name(task)
    line_editor()
    local.say(HELP.format(task=task))
    pending: str | None = None
    sent = 0
    while True:
        try:
            text = read_text(local, more)
        except KeyboardInterrupt:
            local.say(INTERRUPTED)
            continue
        except EOFError:
            if not local.isatty():
                return {"task_id": task, "sent": sent}
            local.say("Ctrl-D does not close this window; close the Terminal window (the task goes on).\n")
            continue
        if not text.strip():
            if pending is None:
                continue
            text = pending
        prompt = _prompt_text(text)
        if prompt is None:
            local.say(HELP.format(task=task))
            continue
        if len(prompt) > tasks.PROMPT_MAX:
            local.say(TOO_LONG.format(length=len(prompt), most=tasks.PROMPT_MAX))
            continue
        if pending is not None and pending != text:
            local.say("The text that was not sent is replaced by this one.\n")
        try:
            done = tasks.task_prompt(account, task, prompt)
        except PlatformError as error:
            pending = text
            refused = f"NOT sent: {problem(error)} Your text is kept: "
            local.say(UNSURE.format(why=problem(error)) if error.code == "hub_unreachable" else refused)
            local.say(f"{KEPT}\n")
            continue
        except KeyboardInterrupt:
            pending = text
            local.say(UNSURE.format(why="Sending was interrupted with Ctrl-C."))
            local.say(f"{KEPT}\n")
            continue
        pending = None
        sent += 1
        local.say(f"Sent. {QUEUED.format(task=task)} (event {done.get('scope_seq')} of the workgroup's log)\n")


# --- command line ---


def _install(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_install(account, local_for(context.environ), args.org, args.wg)


def _new(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    text = None if args.text is None else text_argument(args, context)
    return window_new(account, local_for(context.environ), args.wg, text)


def _open(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_open(account, local_for(context.environ), args.task)


def _list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_list(local_for(context.environ))


def _log(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_log(account, local_for(context.environ), args.task)


def _input(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_input(account, local_for(context.environ), args.task)


WORDS = "fenster window cloud programm program schreibtisch desktop"


def register(tree: Tree) -> None:
    group = tree.group("window", "a cloud task in a tmux window of this computer (KONZEPT E-51, ADR-484)")
    sub = tree.command(
        group,
        "install",
        _install,
        "put the DFX Cloud Task program on the desktop: it asks for a text and starts a task that runs on the platform",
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
        "a new task from a text (its title and first prompt) that runs on the platform, shown in a tmux window",
        writes=True,
        example='agent-platform window new --text "Fix the login bug."',
        words="cloudtask cloudaufgabe neu text " + WORDS,
        then="agent-platform window open <task_id>",
    )
    sub.add_argument("--wg", help="the workgroup (default: the default workgroup of the only organization)")
    sub.add_argument("--text", help="the text (- reads it from stdin; without it the terminal asks)")
    sub = tree.command(
        group,
        "open",
        _open,
        "open the tmux window of a task again (any task you may read, also from another computer)",
        example="agent-platform window open <task_id>",
        words="wiederöffnen reopen öffnen open wieder " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
    tree.command(
        group,
        "list",
        _list,
        "list the task windows open on this computer",
        example="agent-platform window list",
        words="fensterliste windows liste list " + WORDS,
    )
    sub = tree.command(
        group,
        "log",
        _log,
        "the text log of a task, live and from its beginning (the upper pane of a window)",
        example="agent-platform window log <task_id>",
        words="textprotokoll textlog verlauf history live " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
    sub = tree.command(
        group,
        "input",
        _input,
        "write prompts to a task line by line (the lower pane of a window)",
        writes=True,
        example="agent-platform window input <task_id>",
        words="eingabezeile promptzeile prompts eingeben " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
