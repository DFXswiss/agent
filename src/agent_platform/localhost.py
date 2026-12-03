"""The private tmux server of local sessions on the person's own computer (ADR-308 second revision, decision 5), used
by `agent-platform local start|list|open` and by the bridge (`localbridge`). Everything runs as the person: no device,
no runner, nothing as root.

- `socket_path(uid)`: `/tmp/dfx-agent-<uid>/tmux`; `ensure_dir(path)` creates its directory 0700 and refuses a link,
  a directory of another account or one that group or others may enter (`LocalError("socket_dir_unsafe")`). The
  bridge keeps its lock and its state in the same directory (`state_dir`), so a restart of the computer leaves nothing.
- `tmux_binary(exists, which)`: the first tmux of Homebrew and the system, else the one on `PATH`; None without tmux.
- `terminal(...)`: the `Terminal` (the `agent_guest.tmux.Tmux` with `load_buffer`) of that server; session names are
  `s-<session_id>` (`agent_guest.tmux.session_name`).
- `target(name)`: `=<name>:`, the exact target of the session for every command that takes a pane or window; `=<name>`
  alone is a session only for `has-session`, `kill-session` and `attach-session` (tmux 3.7b answers "no such session"
  for `show-options -t =<name>`, 3.4 an empty value - no session was ever adopted).
- `sessions(terminal)`: `(session_id, task, user)` of every `s-<id>` session of the server (`list-sessions`).
- `session_path`, `config_dir`: where Claude Code of the session writes its transcript
  (`<config dir>/projects/<cwd key>/<session_id>.jsonl`).
- `show_state(terminal, name, text)`: what agent.dfx.swiss knows of the session, in its status line (`status-right`):
  connecting, connected, or not connected with the cause - never a running Claude Code the platform reports as failed
  without saying so. Only a session option, nothing is typed (E-46).
- `typable(text)` / `type_text(terminal, name, text)`: a text message, without control characters but line break and
  tab, loaded into a buffer on standard input (never a tmux argument: an argument ending in `;` would separate
  commands), pasted (bracketed) and sent with Enter.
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
STATE_OPTION = "status-right"
STATE_LENGTH = "status-right-length"
STATE_PREFIX = "agent.dfx.swiss: "
STATE_STARTING = STATE_PREFIX + "connecting ..."
STATE_ADOPTED = STATE_PREFIX + "connected"
STATE_NOT_ADOPTED = STATE_PREFIX + "NOT connected ({cause}) - this session is not on the platform, see the task"
STATE_ENDED = (
    STATE_PREFIX + "NOT connected any more: the platform ended this session (computer away 10 min or task closed), "
    "nothing is logged - close it, start a new one with local start"
)
"""The status line of a followed session the hub ended while Claude Code still runs (it refuses the heartbeat)."""
_STATE_TEXT = re.compile(r"^[ -\"$-~]{1,200}$")  # printable ASCII without `#`: no tmux format reaches the status line
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_LIST_FORMAT = f"#{{session_name}} #{{{TASK_OPTION}}} #{{{USER_OPTION}}}"


class LocalError(RuntimeError):
    """A local session cannot be used (`code`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def socket_path(uid: int, root: Path = SOCKET_ROOT) -> Path:
    """The socket of the account's private tmux server."""
    return root / f"dfx-agent-{uid}" / SOCKET_NAME


def state_dir(socket: Path) -> Path:
    """The private directory of the server, which also holds the bridge's lock and state."""
    return socket.parent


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


class Terminal(tmux.Tmux):
    """The guest's tmux wrapper on the private server, which also loads a paste buffer from standard input."""

    def load_buffer(self, buffer: str, text: str) -> subprocess.CompletedProcess[str]:
        """`load-buffer -b <buffer> -` with `text` on standard input: the text is no tmux argument, so a text that ends
        with `;` (an argument ending in `;` separates tmux commands) arrives as it is."""
        return self._run(
            self.argv("load-buffer", "-b", buffer, "-"),
            input=text,
            capture_output=True,
            text=True,
            timeout=tmux.TIMEOUT,
            check=False,
            env=tmux.CLIENT_ENV,
        )


def terminal(socket: Path, binary: str, run: tmux.Runner = subprocess.run) -> Terminal:
    """The tmux wrapper of the private server."""
    return Terminal(str(socket), run, scope=False, binary=binary)


def target(name: str) -> str:
    """The exact target of the tmux session `name` for a command that takes a pane or window (module docstring)."""
    return f"={name}:"


def sessions(terminal: tmux.Tmux) -> list[tuple[str, str, str]]:
    """`(session_id, task, user)` of every session `s-<session_id>` of the server; an option not set reads as ''."""
    done = terminal.command("list-sessions", "-F", _LIST_FORMAT)
    found = []
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        parts = line.split(" ")
        if len(parts) != 3 or not parts[0].startswith("s-"):
            continue
        with contextlib.suppress(tmux.TmuxError):
            tmux.session_name(parts[0][2:])  # the session ID form
            found.append((parts[0][2:], parts[1], parts[2]))
    return found


def session_path(terminal: tmux.Tmux, name: str) -> str | None:
    """The working directory the agent tool started the session in (`new-session -c`); None when tmux cannot tell."""
    result = terminal.command("display-message", "-p", "-t", target(name), "#{session_path}")
    path = result.stdout.strip()
    # without a trailing `/` (`local start` adds one to a directory ending in `;`): Claude Code's key of the directory
    return (path.rstrip("/") or "/") if result.returncode == 0 and path.startswith("/") else None


def config_dir(terminal: tmux.Tmux, name: str, home: str) -> str:
    """Claude Code's configuration directory of the session: `CLAUDE_CONFIG_DIR` of the session's environment (the
    tmux server inherits the person's), else of the server's, else `<home>/.claude`."""
    result = terminal.command("show-environment", "-t", target(name), CONFIG_VARIABLE)
    prefix = f"{CONFIG_VARIABLE}="
    found = result.stdout.strip()
    if result.returncode != 0 or not found.startswith(prefix) or not found[len(prefix) :].startswith("/"):
        result = terminal.command("show-environment", "-g", CONFIG_VARIABLE)
        found = result.stdout.strip()
    if result.returncode == 0 and found.startswith(prefix) and found[len(prefix) :].startswith("/"):
        return found[len(prefix) :]
    return os.path.join(home, ".claude")


def show_state(terminal: tmux.Tmux, name: str, text: str) -> bool:
    """Shows `text` in the status line of the session (module docstring); False when tmux refused it or the text is
    no plain status text."""
    if not _STATE_TEXT.fullmatch(text):
        return False
    done = terminal.command("set-option", "-t", target(name), STATE_LENGTH, "200")
    shown = terminal.command("set-option", "-t", target(name), STATE_OPTION, text)
    return done.returncode == 0 and shown.returncode == 0


def typable(text: str) -> bool:
    """A text message may reach the session: not empty and without control characters other than line break and tab
    (C0, DEL and C1 - an ESC or the end of a bracketed paste, `ESC [201~`, would act as keys, E-46)."""
    return bool(text.strip()) and _CONTROL.search(text) is None


def type_text(terminal: Terminal, name: str, text: str) -> None:
    """Writes `text` into the session as one bracketed paste (line breaks stay inside the message) and presses Enter.
    The caller checked it with `typable`. The text goes into the buffer on standard input, never as an argument."""
    buffer = f"dfx-{name}"
    if terminal.load_buffer(buffer, text).returncode != 0:
        raise tmux.TmuxError("tmux load-buffer failed")
    if terminal.command("paste-buffer", "-p", "-d", "-b", buffer, "-t", target(name)).returncode != 0:
        raise tmux.TmuxError("tmux paste-buffer failed")
    terminal.send_keys(name, "Enter")
