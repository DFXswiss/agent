"""Local sessions on the own Mac (KONZEPT E-47, ADR-308; 11-agent-access.md section 8.4).

- `local install`: puts `DFX Agent.command` on the desktop - a double click opens Terminal, which runs
  `agent-platform local start --attach`. What is missing is triggered, not explained (E-05): without tmux it runs
  `brew install tmux` (no Homebrew: `tmux_missing`), and a Mac that is no device yet becomes one
  (`ownmac.device_add`, one macOS dialog). Idempotent.
- `local start [--wg WG] [--attach]`: a new task with a local main session on this Mac (`POST /v1/tasks` with the
  sealed `task.meta`, `placement {device_id}` and `local: true`), then one tmux call on the private server
  (`agent_runner.localsessions.host`) creates the detached session `s-<session>` running Claude Code (the `claude` on
  `PATH`, else the host Claude Code of the device installation) with `--session-id <session>` in the current
  directory, with the options `@dfx_task` and `@dfx_user`; the runner adopts it, and agent.dfx.swiss shows the
  session's text log (Claude Code's transcript, never a terminal recording: E-46). `--attach` then
  becomes `tmux attach-session` to it: closing the Terminal window ends only that client, Claude Code keeps running.
  Every call starts a new session; it never offers an existing one (V1).
- `local list`: the local sessions on this Mac's tmux server (session, task, attached terminals).
- `local open SESSION`: attaches this terminal to the session, or - without a terminal - opens a Terminal window that
  does.
- `local input SESSION TEXT` (`-` reads the text from stdin): a text message to a live local session, as its starter
  writes it in the browser (`POST /v1/sessions/{session}/input` with a sealed `session.input` event naming the
  session's workgroup, task and session; the org from the verified log). It works from anywhere, not only on the
  session's Mac: the starter's own agent writes to the session as the starter does (an agent is never more and never
  less than its user, 11-agent-access.md section 6); the runner of the Mac writes the text into the tmux session.

The tmux server inherits the environment of the first `local start` (the user's `PATH`, `HOME` and login keychain),
so Claude Code runs as the user would start it.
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
from agent_platform import ownmac
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.errors import PlatformError
from agent_platform.eventio import seal
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.sessions import session_row
from agent_platform.tasks import _seal
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.localsessions import host

BREW_CANDIDATES = ("/opt/homebrew/bin/brew", "/usr/local/bin/brew")
OSASCRIPT = "/usr/bin/osascript"
TITLE = "Local session {time}"
INPUT_KIND = "session.input"
INPUT_MAX = 4096
"""At most this many characters per text message (`contracts/events/session.input.json`)."""


@dataclass
class Local:
    """This Mac as the commands see it; tests replace the programs, the paths and the clock."""

    machine: ownmac.Machine
    environ: Mapping[str, str]
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    execv: Callable[..., Any] = os.execv
    exists: Callable[[str], bool] = os.path.exists
    which: Callable[[str], str | None] = shutil.which
    uid: Callable[[], int] = os.getuid
    isatty: Callable[[], bool] = field(default_factory=lambda: sys.stdin.isatty)
    cwd: Callable[[], str] = os.getcwd
    now: Callable[[], float] = time.time
    socket_root: Path = host.SOCKET_ROOT
    program: str = field(default_factory=lambda: os.path.abspath(sys.argv[0]))

    @property
    def home(self) -> Path:
        return Path(self.environ.get("HOME", str(Path.home())))

    def socket(self) -> Path:
        socket = host.socket_path(self.uid(), self.socket_root)
        try:
            host.ensure_dir(socket, self.uid())
        except host.LocalError:
            raise PlatformError("local_unavailable", reason="socket_dir_unsafe") from None
        return socket

    def tmux(self) -> str:
        found = host.tmux_binary(self.exists, self.which)
        if found is None:
            raise PlatformError("tmux_missing")
        return found


def local_for(environ: Mapping[str, str]) -> Local:
    return Local(ownmac.machine_for(environ), environ)


def _device(local: Local) -> str:
    """The device of this Mac from the installation's public state; `device_missing` when it is none."""
    state = ownmac.read_state(local.machine)
    device = "" if state is None or state.get("enrolled") is not True else str(state.get("device_id", ""))
    if not is_uuid7(device):
        raise PlatformError("device_missing", reason="not_enrolled")
    return device


def _workgroup(account: Account, device: str, wg: str | None) -> tuple[str, str]:
    """`(org, workgroup)`: the given one, else the org's default workgroup when the device is assigned to it, else the
    only workgroup it is assigned to."""
    for org in (str(item["org_id"]) for item in account.me().get("orgs", [])):
        state = account.org_log(org).state
        assigned = [workgroup for workgroup in state.workgroups if state.assigned(device, workgroup)]
        if not assigned:
            continue
        if wg is not None:
            if wg not in assigned:
                raise PlatformError("invalid_argument", reason="wg_not_assigned")
            return org, wg
        if state.default_wg in assigned:
            return org, state.default_wg
        if len(assigned) == 1:
            return org, assigned[0]
        raise PlatformError("invalid_argument", reason="wg_ambiguous")
    raise PlatformError("device_missing", reason="not_assigned")


def _claude(local: Local) -> str:
    found = local.which("claude")
    return found if found is not None else str(local.machine.layout.claude_bin() / "claude")


def local_start(account: Account, local: Local, wg: str | None, attach: bool) -> dict[str, Any]:
    device = _device(local)
    binary = local.tmux()
    socket = local.socket()
    if wg is not None and not is_uuid7(wg):
        raise PlatformError("invalid_argument")
    org, chosen = _workgroup(account, device, wg)
    task = uuid7()
    title = TITLE.format(time=time.strftime("%Y-%m-%d %H:%M", time.localtime(local.now())))
    meta = _seal(account, (org, chosen, task), "task.meta", {"title": title})
    placed = {"device_id": device}
    body = {"task_id": task, "wg_id": chosen, "events": [meta], "placement": placed, "local_session": True}
    answer = account.call("POST", "/v1/tasks", body)
    session = answer.get("session")
    session_id = str(session.get("session_id", "")) if isinstance(session, dict) else ""
    if not is_uuid7(session_id):
        raise PlatformError("hub_refused", reason="response_invalid")
    name = tmux.session_name(session_id)
    # the session ID names Claude Code's transcript, the text log the runner reads (E-46: never a terminal recording)
    argv = [binary, "-S", str(socket), "new-session", "-d", "-s", name, "-c", local.cwd(), "--", _claude(local)]
    argv += ["--session-id", session_id]
    argv += [";", "set-option", "-t", name, host.TASK_OPTION, task]
    argv += [";", "set-option", "-t", name, host.USER_OPTION, account.user_id]
    done = local.run(argv, capture_output=True, text=True, check=False, env=dict(local.environ))
    if done.returncode != 0:
        raise PlatformError("local_unavailable", reason="tmux_failed")
    result = {"org_id": org, "wg_id": chosen, "task_id": task, "session_id": session_id, "title": title}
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
    if local.isatty():
        _attach(local, binary, socket, name)
        return {"session_id": session, "opened": "attached"}
    command = shlex.join([local.program, "local", "open", session])
    script = f'tell application "Terminal" to do script {json.dumps(command)}'
    local.run([OSASCRIPT, "-e", script, "-e", 'tell application "Terminal" to activate'], check=False)
    return {"session_id": session, "opened": "terminal"}


def local_input(account: Account, session: str, text: str) -> dict[str, Any]:
    """A text message to a live local session (module docstring); `invalid_argument` for a blank or too long text."""
    if not is_uuid7(session):
        raise PlatformError("invalid_argument")
    if not text.strip() or len(text) > INPUT_MAX:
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
    "exec {program} local start --attach\n"
)


def local_install(account: Account, local: Local) -> dict[str, Any]:
    steps: list[str] = []
    if host.tmux_binary(local.exists, local.which) is None:
        brew = _brew(local)
        if brew is None:
            raise PlatformError("tmux_missing", reason="no_homebrew")
        if local.run([brew, "install", "tmux"], check=False).returncode != 0:
            raise PlatformError("tmux_missing", reason="brew_failed")
        steps.append("tmux")
    state = ownmac.read_state(local.machine)
    if state is None or state.get("enrolled") is not True:
        ownmac.device_add(account, local.machine, None, [])
        steps.append("device")
    path = local.home / "Desktop" / host.COMMAND_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = COMMAND_TEXT.format(program=shlex.quote(local.program))
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        steps.append("icon")
    path.chmod(0o755)
    return {"icon": str(path), "done": steps}


# --- command line ---


def _install(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_install(account, local_for(context.environ))


def _start(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_start(account, local_for(context.environ), args.wg, args.attach)


def _list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_list(local_for(context.environ))


def _open(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_open(local_for(context.environ), args.session)


def _input(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return local_input(account, args.session, text_argument(args, context))


WORDS = "lokal lokaler agent desktop icon symbol tmux terminal session mac local agent desktop launcher"


def register(tree: Tree) -> None:
    group = tree.group("local", "local sessions on this Mac (ADR-308)")
    tree.command(
        group,
        "install",
        _install,
        "put the DFX Agent icon on the desktop (installs tmux and makes this Mac a device when needed)",
        writes=True,
        example="agent-platform local install",
        words=WORDS + " installieren install",
    )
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
    sub.add_argument("--wg", help="the workgroup (default: the default workgroup this Mac is assigned to)")
    sub.add_argument("--attach", action="store_true", help="attach this terminal to the new session")
    tree.command(
        group,
        "list",
        _list,
        "list the local sessions on this Mac",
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
