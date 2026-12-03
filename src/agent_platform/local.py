"""Local sessions on the person's own computer (KONZEPT E-47, ADR-308 second revision; 11-agent-access.md section 8.4).

The computer is no execution device: it is not enrolled, not listed on the devices page, offers no VM slots, builds no
image, keeps no VM, and nothing runs as root. What a local session needs runs as the person and only while local
sessions run: the bridge (`localbridge`, `local bridge`).

- `local install [--org ORG] [--wg WG]`: puts `DFX Agent.command` on the desktop - a double click opens Terminal, which
  runs `agent-platform local start --attach --wg <wg>`. The workgroup is chosen here once: `--wg`, else the default
  workgroup of `--org`, else of the account's only organization; with several, in a terminal, of the one the person
  picks from a numbered list, otherwise `org_ambiguous` naming them (`orgs`). Without tmux it runs `brew install tmux`
  (no Homebrew: `tmux_missing`). It sets up nothing else - no device, no service: removing the icon leaves nothing of
  the platform on the computer. Idempotent.
- `local start [--wg WG] [--attach]`: a new task with a local main session (`POST /v1/tasks` with the sealed
  `task.meta` and `local_session: true`, no placement), then one tmux call on the private server (`localhost`) creates
  the detached session `s-<session>` running Claude Code (the `claude` on `PATH`) with `--session-id <session>` in the
  current directory, with the options `@dfx_task` and `@dfx_user` and the status line `connecting ...`. It starts the
  bridge when it does not run and waits up to `START_WAIT_S` until the session is `working`; otherwise the terminal
  says so before it attaches (the status line keeps saying it). A tmux session that did not start fails the session at
  once (`agent_start_failed`, `details {local: "not_adopted", cause: "tmux_failed"}`). `--attach` then becomes
  `tmux attach-session` to it: closing the Terminal window ends only that client.
- `local bridge`: the bridge in the foreground (`localbridge.run`); `local start` and `local open` start it detached.
- `local list`: the local sessions on this computer's tmux server (session, task, attached terminals).
- `local open SESSION`: starts the bridge when needed and attaches this terminal to the session, or - without a
  terminal - opens a Terminal window that does.
- `local input SESSION TEXT` (`-` reads the text from stdin): a text message to a live local session, as its starter
  writes it in the browser (`POST /v1/sessions/{session}/input` with a sealed `session.input` event). It works from
  anywhere: the starter's own agent writes to the session as the starter does; the bridge writes it into the tmux
  session.

The tmux server inherits the environment of the first `local start` (the person's `PATH`, `HOME` and login keychain),
so Claude Code runs as the person would start it.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from agent_guest import tmux
from agent_platform import localbridge, localhost, orgskills
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.errors import PlatformError
from agent_platform.eventio import post_event, seal
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.sessions import session_row
from agent_platform.tasks import _seal
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import WG

BREW_CANDIDATES = ("/opt/homebrew/bin/brew", "/usr/local/bin/brew")
OSASCRIPT = "/usr/bin/osascript"
TITLE = "Local session {time}"
INPUT_KIND = "session.input"
INPUT_MAX = 4096
"""At most this many characters per text message (`contracts/events/session.input.json`)."""
START_WAIT_S = 10.0
START_POLL_S = 0.5
BRIDGE_LOG = "bridge.log"
NOT_ADOPTED = "agent_start_failed"


def _spawn(argv: list[str], log: Path) -> object:
    """The bridge, detached from this terminal (its own session), its output appended to `log` (0600)."""
    descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        return subprocess.Popen(  # the agent tool's own program
            argv, stdin=subprocess.DEVNULL, stdout=descriptor, stderr=descriptor, start_new_session=True
        )
    finally:
        os.close(descriptor)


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
    cwd: Callable[[], str] = os.getcwd
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    socket_root: Path = localhost.SOCKET_ROOT
    program: str = field(default_factory=lambda: os.path.abspath(sys.argv[0]))
    ask: Callable[[str], str] = input
    """A question in the terminal (the choice of the organization, `local install`); stdout keeps the JSON answer."""
    say: Callable[[str], object] = field(default_factory=lambda: sys.stderr.write)
    spawn: Callable[[list[str], Path], object] = _spawn
    bridge_running: Callable[[Path], bool] = localbridge.running

    @property
    def home(self) -> Path:
        return Path(self.environ.get("HOME", str(Path.home())))

    def socket(self) -> Path:
        socket = localhost.socket_path(self.uid(), self.socket_root)
        try:
            localhost.ensure_dir(socket, self.uid())
        except localhost.LocalError:
            raise PlatformError("local_unavailable", reason="socket_dir_unsafe") from None
        return socket

    def tmux(self) -> str:
        found = localhost.tmux_binary(self.exists, self.which)
        if found is None:
            raise PlatformError("tmux_missing")
        return found

    def claude(self) -> str:
        found = self.which("claude")
        if found is None:
            raise PlatformError("local_unavailable", reason="claude_missing")
        return found


def local_for(environ: Mapping[str, str]) -> Local:
    return Local(environ)


LOCAL_PURPOSE = "local sessions of this computer"
"""What the organization is chosen for, in the question of `_ask_org` (`window install` asks for its own purpose)."""


def _ask_org(account: Account, local: Local, candidates: list[str], purpose: str) -> str:
    local.say(f"This account is in several organizations. Which one are {purpose} for?\n")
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


def choose_workgroup(
    account: Account, local: Local, org: str | None, wg: str | None, purpose: str = LOCAL_PURPOSE
) -> tuple[str, str]:
    """`(org, workgroup)` of local sessions (module docstring, `local install`), or of what `purpose` names."""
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
            org = _ask_org(account, local, candidates, purpose)
        else:
            raise PlatformError("invalid_argument", reason="org_ambiguous", orgs=candidates)
    return org, str(account.org_log(org).state.default_wg)


def ensure_bridge(local: Local, socket: Path) -> bool:
    """Start the bridge detached when it does not run; True when it was started now."""
    if local.bridge_running(socket):
        return False
    local.spawn([local.program, "local", "bridge"], localhost.state_dir(socket) / BRIDGE_LOG)
    return True


def _await_working(account: Account, local: Local, session_id: str) -> str:
    """The session's state once the bridge reported it `working`, else the last state seen within `START_WAIT_S`."""
    deadline = local.clock() + START_WAIT_S
    state = "requested"
    while True:
        try:
            state = str(session_row(account, session_id)["session"].get("state"))
        except PlatformError:
            state = "unknown"
        if state != "requested" or local.clock() >= deadline:
            return state
        local.sleep(START_POLL_S)


def _fail_start(account: Account, place: tuple[str, str, str], session_id: str, cause: str) -> None:
    """A local session whose tmux session did not start: the task says so at once (decision 6); `place` is
    `(org, workgroup, task)`."""
    org, wg, task = place
    status = {"state": "failed", "reason": NOT_ADOPTED, "details": {"local": "not_adopted", "cause": cause}}
    try:
        event = seal(account, org, (WG, wg), "session.status", status, wg=wg, task=task, session=session_id)
        post_event(account, event)
        account.call("POST", f"/v1/sessions/{segment(session_id)}/local", {"state": "failed", "reason": NOT_ADOPTED})
    except PlatformError:
        pass  # the hub ends it after its silence (`local_unreachable`)


def local_start(account: Account, local: Local, wg: str | None, attach: bool) -> dict[str, Any]:
    binary = local.tmux()
    socket = local.socket()
    claude = local.claude()
    org, chosen = choose_workgroup(account, local, None, wg)
    if orgskills.used_by(account, org, chosen) is not None:
        # ADR-433 section 4: the person's own `claude` gets no organization skills, and a session never starts
        # silently without them
        raise PlatformError("local_unavailable", reason="org_skills")
    task = uuid7()
    title = TITLE.format(time=time.strftime("%Y-%m-%d %H:%M", time.localtime(local.now())))
    meta = _seal(account, (org, chosen, task), "task.meta", {"title": title})
    body = {"task_id": task, "wg_id": chosen, "events": [meta], "local_session": True}
    answer = account.call("POST", "/v1/tasks", body)
    session = answer.get("session")
    session_id = str(session.get("session_id", "")) if isinstance(session, dict) else ""
    if not is_uuid7(session_id):
        raise PlatformError("hub_refused", reason="response_invalid")
    name = tmux.session_name(session_id)
    target = localhost.target(name)
    # the session ID names Claude Code's transcript, the text log the bridge reads (E-46: never a terminal recording)
    # a directory ending in `;` gets a trailing `/` (the same directory): tmux reads an argument ending in `;` as the
    # end of a command
    cwd = local.cwd()
    cwd = f"{cwd}/" if cwd.endswith(";") else cwd
    argv = [binary, "-S", str(socket), "new-session", "-d", "-s", name, "-c", cwd, "--", claude]
    argv += ["--session-id", session_id]
    argv += [";", "set-option", "-t", target, localhost.TASK_OPTION, task]
    argv += [";", "set-option", "-t", target, localhost.USER_OPTION, account.user_id]
    # the status line says what agent.dfx.swiss knows of the session; the bridge says "connected" or why not
    argv += [";", "set-option", "-t", target, localhost.STATE_LENGTH, "200"]
    argv += [";", "set-option", "-t", target, localhost.STATE_OPTION, localhost.STATE_STARTING]
    done = local.run(argv, capture_output=True, text=True, check=False, env=dict(local.environ))
    if done.returncode != 0:
        _fail_start(account, (org, chosen, task), session_id, "tmux_failed")
        raise PlatformError("local_unavailable", reason="tmux_failed")
    ensure_bridge(local, socket)
    state = _await_working(account, local, session_id)
    result = {"org_id": org, "wg_id": chosen, "task_id": task, "session_id": session_id, "title": title}
    result["state"] = state
    if state != "working":
        local.say(
            f"agent.dfx.swiss: this session is NOT connected yet (state {state}); Claude Code runs anyway. The status "
            "line of the session shows when it is; the task names the cause if it does not take.\n"
        )
    if attach:
        _attach(local, binary, socket, name)
    return {**result, "open": f"agent-platform local open {session_id}"}


def _attach(local: Local, binary: str, socket: Path, name: str) -> None:
    local.execv(binary, [binary, "-S", str(socket), "attach-session", "-t", f"={name}"])


def local_list(local: Local) -> dict[str, Any]:
    binary = local.tmux()
    socket = local.socket()
    fmt = "#{session_name} #{session_attached} #{@dfx_task}"
    done = local.run(
        [binary, "-S", str(socket), "list-sessions", "-F", fmt], capture_output=True, text=True, check=False
    )
    sessions = []
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        parts = line.split()
        if len(parts) != 3 or not parts[0].startswith("s-") or not parts[1].isdigit():
            continue
        session = parts[0][2:]
        if not is_uuid7(session) or not is_uuid7(parts[2]):
            continue
        sessions.append({"session_id": session, "task_id": parts[2], "attached": int(parts[1])})
    return {"sessions": sessions}


def local_open(local: Local, session: str) -> dict[str, Any]:
    if not is_uuid7(session):
        raise PlatformError("invalid_argument")
    binary = local.tmux()
    socket = local.socket()
    name = tmux.session_name(session)
    found = local.run([binary, "-S", str(socket), "has-session", "-t", f"={name}"], capture_output=True, check=False)
    if found.returncode != 0:
        raise PlatformError("not_found")
    ensure_bridge(local, socket)
    if local.isatty():
        _attach(local, binary, socket, name)
        return {"session_id": session, "opened": "attached"}
    command = shlex.join([local.program, "local", "open", session])
    script = f'tell application "Terminal" to do script {json.dumps(command)}'
    local.run([OSASCRIPT, "-e", script, "-e", 'tell application "Terminal" to activate'], check=False)
    return {"session_id": session, "opened": "terminal"}


def local_bridge(account: Account, local: Local) -> dict[str, Any]:
    """The bridge in the foreground until it is idle (`localbridge.run`); `already` when one runs.

    A `local start` that creates its tmux session while this bridge decides to end sees the lock still held and starts
    no bridge; so once the lock is free, a session of the person found then runs the bridge again (review of #399)."""
    binary = local.tmux()
    socket = local.socket()
    terminal = localhost.terminal(socket, binary, local.run)
    ticks = 0
    while True:
        with localbridge.single(socket) as alone:
            if not alone:
                return {"bridge": "already"} if ticks == 0 else {"bridge": "ended", "ticks": ticks}
            bridge = localbridge.Bridge(
                account=account,
                terminal=terminal,
                socket=socket,
                uid=local.uid(),
                home=str(local.home),
                log=sys.stderr,
            )
            ticks += localbridge.run(bridge, local.sleep)
        if not any(user == account.user_id for _session, _task, user in localhost.sessions(terminal)):
            return {"bridge": "ended", "ticks": ticks}


def local_input(account: Account, session: str, text: str) -> dict[str, Any]:
    """A text message to a live local session (module docstring); `invalid_argument` for a blank or too long text or
    one with control characters (an ESC would act as a key, E-46)."""
    if not is_uuid7(session):
        raise PlatformError("invalid_argument")
    if len(text) > INPUT_MAX or not localhost.typable(text):
        raise PlatformError("invalid_argument", reason="text")
    row = session_row(account, session)["session"]
    wg, task = str(row["wg_id"]), str(row.get("task_id", ""))
    if not is_uuid7(wg) or not is_uuid7(task):
        raise unverified("response_invalid")
    org = find_org(account, wg)
    event = seal(account, org, (WG, wg), INPUT_KIND, {"text": text}, wg=wg, task=task, session=session)
    answer = account.call("POST", f"/v1/sessions/{segment(session)}/input", {"event": event})
    seq = answer.get("scope_seq")
    if not isinstance(seq, int) or isinstance(seq, bool):
        raise unverified("response_invalid")
    header = cast(dict[str, Any], event["header"])
    return {"session_id": session, "task_id": task, "event_id": header["id"], "scope_seq": seq}


def _brew(local: Local) -> str | None:
    for candidate in BREW_CANDIDATES:
        if local.exists(candidate):
            return candidate
    return local.which("brew")


COMMAND_TEXT = (
    "#!/bin/sh\n# DFX Agent: every double click starts a new local session (agent.dfx.swiss, ADR-308)\n"
    "exec {program} local start --attach --wg {wg}\n"
)


def local_install(account: Account, local: Local, org: str | None = None, wg: str | None = None) -> dict[str, Any]:
    """The desktop icon for local sessions of the chosen workgroup, with tmux when it is missing; nothing else
    (module docstring)."""
    found_org, chosen = choose_workgroup(account, local, org, wg)
    steps: list[str] = []
    if localhost.tmux_binary(local.exists, local.which) is None:
        brew = _brew(local)
        if brew is None:
            raise PlatformError("tmux_missing", reason="no_homebrew")
        if local.run([brew, "install", "tmux"], check=False).returncode != 0:
            raise PlatformError("tmux_missing", reason="brew_failed")
        steps.append("tmux")
    path = local.home / "Desktop" / localhost.COMMAND_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = COMMAND_TEXT.format(program=shlex.quote(local.program), wg=chosen)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        steps.append("icon")
    path.chmod(0o755)
    return {"icon": str(path), "org_id": found_org, "wg_id": chosen, "done": steps}


# --- command line ---


def _install(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_install(account, local_for(context.environ), args.org, args.wg)


def _start(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_start(account, local_for(context.environ), args.wg, args.attach)


def _bridge(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_bridge(account, local_for(context.environ))


def _list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_list(local_for(context.environ))


def _open(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_open(local_for(context.environ), args.session)


def _input(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_input(account, args.session, text_argument(args, context))


WORDS = "lokal lokaler agent desktop icon symbol tmux terminal session mac local agent desktop launcher"


def register(tree: Tree) -> None:
    group = tree.group("local", "local sessions on this computer (ADR-308): no device, nothing as root")
    sub = tree.command(
        group,
        "install",
        _install,
        "put the DFX Agent icon on the desktop for local sessions of a workgroup (installs tmux when needed)",
        writes=True,
        example="agent-platform local install",
        words=WORDS + " installieren install organisation organization auswählen choose",
    )
    sub.add_argument("--org", help="the organization (default: the only one, else asked)")
    sub.add_argument("--wg", help="the workgroup of the sessions (default: the organization's default workgroup)")
    sub = tree.command(
        group,
        "start",
        _start,
        "start Claude Code in a new local tmux session, registered as a task on agent.dfx.swiss",
        writes=True,
        example="agent-platform local start --attach",
        words=WORDS + " starten start neu new",
        then="agent-platform local open <session_id>",
    )
    sub.add_argument("--wg", help="the workgroup (default: the default workgroup of the only organization)")
    sub.add_argument("--attach", action="store_true", help="attach this terminal to the new session")
    tree.command(
        group,
        "bridge",
        _bridge,
        "carry this computer's local sessions to agent.dfx.swiss until the last one ends (started by local start)",
        writes=True,
        example="agent-platform local bridge",
        # Own words, not WORDS: `local start` runs the bridge, and the user-facing local commands stay the five
        # hits of a search for local sessions.
        words="brücke bridge verbindung connection hintergrund background textprotokoll transcript",
    )
    tree.command(
        group,
        "list",
        _list,
        "list the local sessions on this computer",
        example="agent-platform local list",
        words=WORDS + " liste list",
    )
    sub = tree.command(
        group,
        "open",
        _open,
        "open a local session again in a terminal",
        example="agent-platform local open <session_id>",
        words=WORDS + " öffnen open wieder reopen",
    )
    sub.add_argument("session", help="the session ID")
    sub = tree.command(
        group,
        "input",
        _input,
        "write a text message to a live local session, as its starter does in the browser (also as its agent)",
        writes=True,
        example='agent-platform local input <session_id> "Run the tests again."',
        words=WORDS + " eingabe input nachricht message schreiben write text",
    )
    sub.add_argument("session", help="the session ID")
    sub.add_argument("text", help=f"the message (at most {INPUT_MAX} characters; - reads it from stdin)")
