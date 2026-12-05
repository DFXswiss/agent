"""The person's terminal on a session's tmux pane: OpenSSH in inetd mode, forced `tmux attach` (KONZEPT E-56, ADR-544);
standard library only.

The window of the agent tool on the person's computer (`agent_platform.terminal`) runs the person's own `ssh`; its bytes
reach this VM through the device request `terminal.attach` (the hub and the runner relay them, `agent_runner.terminal`)
and enter here on standard input. Nothing listens in the VM: every connection is one `sshd -i` started for it.

The runner reaches this module only through `/usr/local/sbin/agent-guest-attach.sh` (root, the one sudo rule of the
Lima default user for it, `images/files/usr/local/lib/agent-guest/sudoers.in`):

- `hostkey` - the VM's own host key for these connections (`HOST_KEY`, Ed25519, made once with `ssh-keygen`); prints
  its public line `ssh-ed25519 <base64>`. The runner sends it to the person's tool inside the sealed device response,
  so `ssh` checks it (`StrictHostKeyChecking yes`): the end of the connection is this VM, not the hub or the runner.
- `sshd SESSION ACCESS KEY` - one SSH connection on standard input and output: a private directory under `RUN_DIR`
  with the configuration (`sshd_config`) and the one key allowed (`KEY`, the person's key of this connection, made by
  the tool for it and never stored), then `sshd -i`. Only that key logs in, only as `root` and only with the forced
  command (`ForceCommand`, `restrict,pty`): no shell, no other command, no forwarding of ports, agents or X11, no
  environment from the client. The directory goes when the connection ends. sshd's privilege separation directory
  (`PRIVSEP_DIR`) is made when it is missing: sshd refuses to start without it, and only a running ssh service of the
  VM would otherwise have made it.
- `run SESSION ACCESS` - the forced command: the tmux client of the session's pane (`tmux.session_name`, the root
  server of `agent_guest.tmux`), read-only for `read` (`-r`, and its size does not count, `ignore-size`). Before it
  attaches, the server's key tables are reduced to `KEY_TABLES`: detach, scrolling, selecting and copying - no command
  prompt, no new window or pane, no menu, no other session; a client cannot run anything but typing into the pane.
  Exit status 0 when the person detached, `GONE` when the session's pane is not there (any more), `FAILED` when the
  tmux client failed while the pane is still there (the window then connects again instead of ending).

`keyed(server, session, now)` (KONZEPT E-58, ADR-680): whether a write client attached to the session's pane sent keys
in the last `KEYED_SECONDS` - asked by the UserPromptSubmit decision (`control_routes.prompts`) before it marks typed
text as `keyed`; only then the runner may take the attached person as the acting user. A process in the session's
sandbox can call the hook, but it cannot reach the root tmux server or make a client's keys.

The connection carries the pane's screen and the person's keys end to end between the person's `ssh` and this `sshd`
(SSH encrypts them; the hub and the runner only pass on bytes they cannot read) and nothing of it is stored: the pane
is neither copied nor read here, and the stream is not logged (E-46 as clarified on 2026-12-04: the live
transmission stores nothing).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence

from agent_guest import tmux

SOCKET = tmux.SOCKET
"""The root tmux server of the session terminals (`agent_guest.tmux`)."""
HOST_KEY = "/var/lib/agent-guest/attach/ssh_host_ed25519_key"
PRIVSEP_DIR = "/run/sshd"
RUN_DIR = "/run/agent-guest/attach"
SSHD = "/usr/sbin/sshd"
SSH_KEYGEN = "/usr/bin/ssh-keygen"
WRAPPER = "/usr/local/sbin/agent-guest-attach.sh"
"""How root runs this module (`images/files/usr/local/sbin/agent-guest-attach.sh`): the runner through sudo, sshd as
the forced command."""
ACCESS = ("read", "write")
GONE = 3
FAILED = 4
USAGE = 2
READ_ONLY = "Read only: you may read this task, not write to it - you watch, your keys are not taken."
"""What a reader sees in tmux's status line when attached."""
KEY_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{68}")
"""The public line of an Ed25519 key (`ssh-keygen -y`, without a comment): the only key form taken."""
SESSION_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
KEYED_SECONDS = 10.0
"""How long before the UserPromptSubmit hook a write client's last key may lie for the text to count as typed by it
(`keyed`): Claude Code calls the hook right after the Enter that submitted it; tmux counts activity in whole seconds."""
CLIENT_RE = re.compile(r"([01]) ([0-9]{1,12})")
"""One line of `list-clients -F '#{client_readonly} #{client_activity}'`."""
CLIENT_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "TERM": "xterm-256color"}
"""The tmux client's environment: UTF-8, and the terminal type every terminal of the person's Mac understands (the
type the person's terminal names, `xterm-ghostty` for one, may be unknown in the VM; the owner's remote script set
the same), nothing of sshd's."""
WHEEL = "#{||:#{pane_in_mode},#{mouse_any_flag}}"
KEY_TABLES: tuple[tuple[str, ...], ...] = (
    ("set-option", "-g", "mouse", "on"),
    ("set-option", "-g", "mode-keys", "emacs"),
    ("set-option", "-g", "detach-on-destroy", "on"),
    ("set-option", "-g", "prefix", "C-b"),
    ("set-option", "-g", "prefix2", "None"),
    ("unbind-key", "-a", "-T", "prefix"),
    ("unbind-key", "-a", "-T", "root"),
    ("unbind-key", "-a", "-T", "copy-mode"),
    ("unbind-key", "-a", "-T", "copy-mode-vi"),
    ("bind-key", "-T", "prefix", "d", "detach-client"),
    ("bind-key", "-T", "prefix", "C-b", "send-prefix"),
    ("bind-key", "-T", "prefix", "[", "copy-mode"),
    ("bind-key", "-T", "prefix", "PageUp", "copy-mode", "-u"),
    ("bind-key", "-T", "root", "WheelUpPane", "if-shell", "-F", WHEEL, "send-keys -M", "copy-mode -e"),
    ("bind-key", "-T", "root", "MouseDown1Pane", "send-keys", "-M"),
    ("bind-key", "-T", "root", "MouseDrag1Pane", "if-shell", "-F", WHEEL, "send-keys -M", "copy-mode -M"),
    ("bind-key", "-T", "copy-mode", "WheelUpPane", "send-keys", "-X", "-N", "5", "scroll-up"),
    ("bind-key", "-T", "copy-mode", "WheelDownPane", "send-keys", "-X", "-N", "5", "scroll-down"),
    ("bind-key", "-T", "copy-mode", "MouseDrag1Pane", "send-keys", "-X", "begin-selection"),
    ("bind-key", "-T", "copy-mode", "MouseDragEnd1Pane", "send-keys", "-X", "copy-selection-and-cancel"),
    ("bind-key", "-T", "copy-mode", "Up", "send-keys", "-X", "cursor-up"),
    ("bind-key", "-T", "copy-mode", "Down", "send-keys", "-X", "cursor-down"),
    ("bind-key", "-T", "copy-mode", "Left", "send-keys", "-X", "cursor-left"),
    ("bind-key", "-T", "copy-mode", "Right", "send-keys", "-X", "cursor-right"),
    ("bind-key", "-T", "copy-mode", "PageUp", "send-keys", "-X", "page-up"),
    ("bind-key", "-T", "copy-mode", "PageDown", "send-keys", "-X", "page-down"),
    ("bind-key", "-T", "copy-mode", "Home", "send-keys", "-X", "history-top"),
    ("bind-key", "-T", "copy-mode", "End", "send-keys", "-X", "history-bottom"),
    ("bind-key", "-T", "copy-mode", "Space", "send-keys", "-X", "begin-selection"),
    ("bind-key", "-T", "copy-mode", "Enter", "send-keys", "-X", "copy-selection-and-cancel"),
    ("bind-key", "-T", "copy-mode", "M-w", "send-keys", "-X", "copy-selection-and-cancel"),
    ("bind-key", "-T", "copy-mode", "q", "send-keys", "-X", "cancel"),
    ("bind-key", "-T", "copy-mode", "Escape", "send-keys", "-X", "cancel"),
    ("bind-key", "-T", "copy-mode", "C-c", "send-keys", "-X", "cancel"),
)
"""The key tables of the root tmux server while people attach (module docstring, `run`): the prefix `C-b` with detach
(`d`), `C-b` itself for the pane, and scrolling (`[`, `PageUp`); the mouse wheel and a drag scroll and select, or go to
the program when it asks for the mouse; copy mode only moves, selects, copies into tmux and ends. Every other binding of
tmux's defaults is removed - among them the command prompt (`:`), new windows and panes, `run-shell`, the menus, the
session chooser and `customize-mode` -, so a client can do nothing but type into its pane. The platform itself writes
into panes with `send-keys` and needs no binding. `copy-selection-and-cancel` runs no command (`copy-pipe` would)."""

Run = Callable[..., "subprocess.CompletedProcess[str]"]
Call = Callable[..., int]


class AttachError(Exception):
    """A request outside the forms of this module (`USAGE`)."""


def check(session: str, access: str) -> tuple[str, str]:
    """`(tmux session name, access)` of a well-formed request; `AttachError` otherwise."""
    if SESSION_RE.fullmatch(session) is None or access not in ACCESS:
        raise AttachError("request")
    return tmux.session_name(session), access


def check_key(key: str) -> str:
    if KEY_RE.fullmatch(key) is None:
        raise AttachError("key")
    return key


def host_key(run: Run = subprocess.run, path: str = HOST_KEY) -> str:
    """The public line of the VM's host key for these connections, made on first use (root 0600). It is made under a
    temporary name and linked into place, so two first connections at once never overwrite or half-read each other's
    key: the first link wins, the other key is dropped."""
    try:
        os.stat(path)
        missing = False
    except FileNotFoundError:  # only a missing key is made; an unreadable one is an error, never replaced
        missing = True
    if missing:
        folder = os.path.dirname(path)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        made_in = tempfile.mkdtemp(dir=folder, prefix=".new-")
        fresh = os.path.join(made_in, "key")
        try:
            made = run(
                [SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", fresh], capture_output=True, check=False
            )
            if made.returncode != 0 or not os.path.isfile(fresh):
                raise AttachError("keygen")
            with contextlib.suppress(FileExistsError):  # another connection made it first: its key counts
                os.link(fresh, path)
        finally:
            shutil.rmtree(made_in, ignore_errors=True)
    shown = run([SSH_KEYGEN, "-y", "-f", path], capture_output=True, text=True, check=False)
    line = " ".join(shown.stdout.split()[:2])
    if shown.returncode != 0 or KEY_RE.fullmatch(line) is None:
        raise AttachError("hostkey")
    return line


def forced(session: str, access: str, wrapper: str = WRAPPER) -> str:
    """The forced command of a connection. sshd runs it with the user's shell (`-c`): every word is a fixed path or one
    of the forms `check` allows, so the shell sees nothing but plain words."""
    return f"{wrapper} run {session} {access}"


def sshd_config(directory: str, session: str, access: str, *, host: str = HOST_KEY, wrapper: str = WRAPPER) -> str:
    """The configuration of one connection (module docstring, `sshd`)."""
    lines = (
        f"HostKey {host}",
        f"AuthorizedKeysFile {directory}/authorized_keys",
        "AuthenticationMethods publickey",
        "PubkeyAuthentication yes",
        "PasswordAuthentication no",
        "KbdInteractiveAuthentication no",
        "HostbasedAuthentication no",
        "PermitRootLogin forced-commands-only",
        "AllowUsers root",
        "UsePAM no",
        "DisableForwarding yes",
        "PermitTunnel no",
        "PermitTTY yes",
        "PermitUserRC no",
        "PermitUserEnvironment no",
        "PrintMotd no",
        "PrintLastLog no",
        "MaxAuthTries 2",
        "LoginGraceTime 30",
        "ClientAliveInterval 30",
        "ClientAliveCountMax 4",
        "LogLevel QUIET",
        f"ForceCommand {forced(session, access, wrapper)}",
    )
    return "\n".join(lines) + "\n"


def serve(
    session: str,
    access: str,
    key: str,
    *,
    call: Call = subprocess.call,
    run_dir: str = RUN_DIR,
    host: str = HOST_KEY,
    sshd: str = SSHD,
    wrapper: str = WRAPPER,
    privsep: str = PRIVSEP_DIR,
) -> int:
    """One SSH connection on standard input and output (module docstring, `sshd`); sshd's exit status."""
    check(session, access)
    allowed = check_key(key)
    os.makedirs(privsep, mode=0o755, exist_ok=True)
    os.makedirs(run_dir, mode=0o700, exist_ok=True)
    directory = tempfile.mkdtemp(dir=run_dir, prefix="c-")
    try:
        with open(os.path.join(directory, "authorized_keys"), "w", encoding="ascii") as handle:
            handle.write(f'restrict,pty,command="{forced(session, access, wrapper)}" {allowed}\n')
        config = os.path.join(directory, "sshd_config")
        with open(config, "w", encoding="ascii") as handle:
            handle.write(sshd_config(directory, session, access, host=host, wrapper=wrapper))
        return call([sshd, "-i", "-f", config])
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def attach(
    session: str,
    access: str,
    *,
    server: tmux.Tmux,
    call: Call = subprocess.call,
) -> int:
    """The forced command (module docstring, `run`) on `server`: 0 after a detach, `GONE` without the pane, `FAILED`
    when the tmux client failed while the pane is still there."""
    name, access = check(session, access)
    found = server
    if not found.has_session(name):
        sys.stderr.write("The terminal of this session is not there (any more).\n")
        return GONE
    for command in KEY_TABLES:
        # one call each: in a chain, the refusal to clear a table that is empty already would end the chain
        found.command(*command)
    argv = [found.binary, "-u", "-S", found.socket, "attach-session"]
    if access == "read":
        argv += ["-r", "-f", "read-only,ignore-size", "-t", f"={name}", ";", "display-message", "-d", "8000", READ_ONLY]
    else:
        argv += ["-t", f"={name}"]
    status = call(argv, env=CLIENT_ENV)
    if not found.has_session(name):
        return GONE
    return 0 if status == 0 else FAILED


def keyed(server: tmux.Tmux, session: str, now: float, seconds: float = KEYED_SECONDS) -> bool:
    """Whether a client that is not read-only is attached to the session's pane and sent keys at most `seconds` before
    `now` (Unix time; tmux's `client_activity`): the evidence that text the UserPromptSubmit hook takes as typed came
    from a person's write terminal, not from a process that called the hook itself (KONZEPT E-58, ADR-680). Any error
    of tmux, an unknown session or a line it does not understand is False."""
    try:
        name = tmux.session_name(session)
        result = server.command("list-clients", "-t", f"={name}", "-F", "#{client_readonly} #{client_activity}")
    except (tmux.TmuxError, OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    for line in result.stdout.splitlines():
        found = CLIENT_RE.fullmatch(line.strip())
        if found is not None and found.group(1) == "0" and 0 <= now - int(found.group(2)) <= seconds:
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        # the module's paths as they are now (a test of the whole path sets its own before it calls `main`)
        if args == ["hostkey"]:
            print(host_key(path=HOST_KEY))
            return 0
        if len(args) == 4 and args[0] == "sshd":
            return serve(
                args[1],
                args[2],
                args[3],
                run_dir=RUN_DIR,
                host=HOST_KEY,
                sshd=SSHD,
                wrapper=WRAPPER,
                privsep=PRIVSEP_DIR,
            )
        if len(args) == 3 and args[0] == "run":
            return attach(args[1], args[2], server=tmux.Tmux(SOCKET))
    except AttachError as error:
        sys.stderr.write(f"attach.py: refused ({error})\n")
        return USAGE
    sys.stderr.write("usage: attach.py hostkey | sshd SESSION ACCESS KEY | run SESSION ACCESS\n")
    return USAGE


if __name__ == "__main__":
    sys.exit(main())
