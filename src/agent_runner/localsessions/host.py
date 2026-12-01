"""The private tmux server of local sessions on the own Mac (ADR-308 section 4), shared by the agent tool
(`agent_platform/local.py`, which creates the tmux sessions) and the runner (`localsessions.adopt`, which adopts,
reads the text log of and types into them). Both run as the Mac's owner account (ADR-074), so both reach the same
server.

- `socket_path(uid)`: `/tmp/dfx-agent-<uid>/tmux`; `ensure_dir(path)` creates its directory 0700 and refuses a link,
  a directory of another account or one that group or others may enter (`LocalError("socket_dir_unsafe")`).
- `tmux_binary(exists, which)`: the first tmux of Homebrew and the system (the runner's LaunchDaemon has no Homebrew on
  its `PATH`), else the one on `PATH`; None without tmux.
- `terminal(...)`: the `agent_guest.tmux.Tmux` of that server (no systemd scope on a Mac); session names are the
  guest's `s-<session_id>` (`agent_guest.tmux.session_name`).
- `options(terminal, name)`: the session options `@dfx_task` and `@dfx_user` the agent tool sets when it creates the
  session; None when the session does not exist.
- `session_path(terminal, name)` and `config_dir(terminal, name, home)`: where Claude Code of the session writes its
  transcript (`<config dir>/projects/<cwd key>/<session_id>.jsonl`, the agent tool starts it with `--session-id`).
- `type_text(terminal, name, text)`: a text message of the starter, pasted (bracketed) and sent with Enter; `typable`
  refuses one with control characters (only line break and tab pass), which would act as keys.
- `show_state(terminal, name, text)`: what agent.dfx.swiss knows of the session in its status line (`status-right`):
  connecting (set by `local start`), connected, or not taken over with the cause - so the terminal never shows a
  running Claude Code that the platform reports as failed without saying so.
- `target(name)`: `=<name>:`, the exact target of the session for the commands that take a pane or window.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

from agent_guest import tmux

SOCKET_ROOT = Path("/tmp")
SOCKET_NAME = "tmux"
TMUX_CANDIDATES = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")
TASK_OPTION = "@dfx_task"
USER_OPTION = "@dfx_user"
COMMAND_FILE = "DFX Agent.command"
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"


class LocalError(RuntimeError):
    """A local session cannot be used (`code`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def socket_path(uid: int, root: Path = SOCKET_ROOT) -> Path:
    """The socket of the account's private tmux server."""
    return root / f"dfx-agent-{uid}" / SOCKET_NAME


def ensure_dir(socket: Path, uid: int) -> None:
    """The socket's directory, 0700 and owned by `uid` (created when missing)."""
    folder = socket.parent
    with contextlib.suppress(FileExistsError):
        os.mkdir(folder, 0o700)
    info = os.lstat(folder)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise LocalError("socket_dir_unsafe")
    if info.st_uid != uid or info.st_mode & 0o077:
        raise LocalError("socket_dir_unsafe")


def tmux_binary(
    exists: Callable[[str], bool] = os.path.exists, which: Callable[[str], str | None] = shutil.which
) -> str | None:
    """The tmux to use, None when there is none."""
    for candidate in TMUX_CANDIDATES:
        if exists(candidate):
            return candidate
    return which("tmux")


def terminal(socket: Path, binary: str, run: tmux.Runner = subprocess.run) -> tmux.Tmux:
    """The tmux wrapper of the private server."""
    return tmux.Tmux(str(socket), run, scope=False, binary=binary)


def target(name: str) -> str:
    """The exact target of the tmux session `name` for a command that takes a pane or window target (`show-options`,
    `show-environment`, `display-message`, `set-option`, `paste-buffer`): `=<name>:`. Without the colon tmux reads
    `=<name>` as a pane and finds none - `show-options -q` then answers an empty value with status 0 (tmux 3.4) or
    "no such session" (3.7b). Only `has-session`, `kill-session` and `attach-session` take a session: `=<name>`."""
    return f"={name}:"


def options(terminal: tmux.Tmux, name: str) -> tuple[str, str] | None:
    """`(task, user)` of the tmux session `name`; None when it does not exist. A missing option reads as ''."""
    if not terminal.has_session(name):
        return None
    found = []
    for option in (TASK_OPTION, USER_OPTION):
        result = terminal.command("show-options", "-v", "-q", "-t", target(name), option)
        found.append(result.stdout.strip() if result.returncode == 0 else "")
    return found[0], found[1]


def session_path(terminal: tmux.Tmux, name: str) -> str | None:
    """The working directory the agent tool started the session in (`new-session -c`); None when tmux cannot tell."""
    result = terminal.command("display-message", "-p", "-t", target(name), "#{session_path}")
    path = result.stdout.strip()
    return path if result.returncode == 0 and path.startswith("/") else None


def config_dir(terminal: tmux.Tmux, name: str, home: str) -> str:
    """Claude Code's configuration directory of the session: `CLAUDE_CONFIG_DIR` of the session's environment (the
    tmux server inherits the user's), else `<home>/.claude`."""
    result = terminal.command("show-environment", "-t", target(name), CONFIG_VARIABLE)
    prefix = f"{CONFIG_VARIABLE}="
    found = result.stdout.strip()
    if result.returncode != 0 or not found.startswith(prefix) or not found[len(prefix) :].startswith("/"):
        # the session's environment may not name it; then the server's global one may
        result = terminal.command("show-environment", "-g", CONFIG_VARIABLE)
        found = result.stdout.strip()
    if result.returncode == 0 and found.startswith(prefix) and found[len(prefix) :].startswith("/"):
        return found[len(prefix) :]
    return os.path.join(home, ".claude")


STATE_OPTION = "status-right"
STATE_LENGTH = "status-right-length"
STATE_PREFIX = "agent.dfx.swiss: "
STATE_STARTING = STATE_PREFIX + "connecting ..."
STATE_ADOPTED = STATE_PREFIX + "connected"
STATE_NOT_ADOPTED = STATE_PREFIX + "NOT connected ({cause}) - this session is not on the platform, see the task"
_STATE_TEXT = re.compile(r"^[ -\"$-~]{1,200}$")  # printable ASCII without `#`: no tmux format reaches the status line


def show_state(terminal: tmux.Tmux, name: str, text: str) -> bool:
    """Shows `text` in the status line of the session (`status-right`): what agent.dfx.swiss knows of it - connecting,
    connected, or not taken over with the cause. Only an option of the session, nothing is typed (E-46); False when
    tmux refused it or the text is no plain status text."""
    if not _STATE_TEXT.fullmatch(text):
        return False
    done = terminal.command("set-option", "-t", target(name), STATE_LENGTH, "200")
    shown = terminal.command("set-option", "-t", target(name), STATE_OPTION, text)
    return done.returncode == 0 and shown.returncode == 0


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def typable(text: str) -> bool:
    """A text message may reach the session: not empty and without control characters other than line break and tab
    (C0, DEL and C1 - an ESC or the end of a bracketed paste, `ESC [201~`, would act as keys, E-46)."""
    return bool(text.strip()) and _CONTROL.search(text) is None


def type_text(terminal: tmux.Tmux, name: str, text: str) -> None:
    """Writes `text` into the session as one bracketed paste (line breaks stay inside the message) and presses Enter.
    The caller checked it with `typable`."""
    buffer = f"dfx-{name}"
    for args in (
        ("set-buffer", "-b", buffer, "--", text),
        ("paste-buffer", "-p", "-d", "-b", buffer, "-t", target(name)),
    ):
        if terminal.command(*args).returncode != 0:
            raise tmux.TmuxError(f"tmux {args[0]} failed")
    terminal.send_keys(name, "Enter")
