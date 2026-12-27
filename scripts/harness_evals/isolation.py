"""What a session and the commands it runs can reach (`evals/harness/README.md`): namespaces and users, as root.

Each trial gets two network namespaces, one for the agent and one for its commands, both with nothing but a loopback of
their own. The runner opens its listening sockets *inside* the agent's namespace (`listener`): a socket stays in the
namespace it was made in, so the agent reaches the gateway and the platform double on 127.0.0.1 and nothing else, while
these processes themselves keep the VM's network. A command reaches not even them.

Agent and commands run as two different users without rights, each in a mount, a PID and an IPC namespace of its own:
the directories in `hidden` (the checkout with the cases, the results) are covered by an empty file system, and what a
command starts ends with it. Every place of the machine each user may write to (`SHARED`) is an empty file system of its
own for the agent and for each command, so nothing passes there between them, to a check or to a later trial.

Root builds these surroundings, so what builds them starts with the runner's own environment (`LAUNCHER`). The
environment of a command, which a session chooses, is an argument that `env` sets once the user has no rights.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import socket
import subprocess
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol

CLONE_NEWNET = 0x40000000
PROGRAMS = ("ip", "nsenter", "unshare", "setpriv", "mount", "useradd", "git")
SETTINGS_DIR = "/etc/claude-code"
"""Where the agent program reads its managed settings (`agent_guest.sandbox.settings.DEFAULT_OUTPUT`)."""
WORKSPACE = "/workspace"
SHARED = ("/var/tmp", "/dev/shm", "/dev/mqueue", "/run/lock", "/var/crash")
"""Where every user may write besides /tmp, which each has of its own anyway."""
LAUNCHER = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
"""The whole environment of a command line of `Isolation.command` until the command has its own."""
ENTER = """
while [ "$1" != -- ]; do
  case "$1" in
    hide) if [ -d "$2" ]; then mount -t tmpfs -o mode=1777 tmpfs "$2"; fi; shift 2 ;;
    bind) mkdir -p "$3"; mount --bind "$2" "$3"; shift 3 ;;
  esac
done
user=$3
directory=$2
shift 3
exec setpriv --reuid="$user" --regid="$user" --clear-groups --inh-caps=-all --no-new-privs -- \
  /bin/sh -c 'cd "$0" && exec "$@"' "$directory" "$@"
"""
"""Runs in the new mount namespace: the binds and covers, then the user, the directory and the program. The directory is
entered by the user, because a command may have put a link in its place."""


class IsolationError(RuntimeError):
    """The machine cannot isolate a trial; the message names what is missing."""


class Isolation(Protocol):
    """What a trial needs of its surroundings (`Namespaces`; the tests of the runner have one without root)."""

    def listener(self, port: int) -> socket.socket:
        """A listening loopback socket the agent can reach."""

    def agent(self, argv: Sequence[str], *, cwd: Path, settings: Path) -> list[str]:
        """The command line that starts the agent program in `cwd` with the managed settings of `settings`."""

    def command(self, shell: str, *, workspace: Path, tmp: Path, cwd: str, env: Mapping[str, str]) -> list[str]:
        """The command line that runs `shell` with `workspace` at /workspace and with `env` as its whole environment;
        it is started with `LAUNCHER`, never with `env`."""

    def owner(self, *, to_agent: bool) -> int | None:
        """The user the trees of the agent or of the commands belong to; None when that is this process's own."""

    def give(self, path: Path, *, to_agent: bool) -> None:
        """Make `path` and everything below it the agent's or the commands' own: only what no other user reaches yet."""

    def close(self) -> None: ...


def missing(which: Sequence[str] = PROGRAMS) -> list[str]:
    """What this machine lacks to isolate a trial, as readable reasons."""
    reasons = [] if os.geteuid() == 0 else ["the runner is not root"]
    return reasons + [f"no program {name}" for name in which if shutil.which(name) is None]


def _run(*argv: str) -> None:
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if done.returncode:
        raise IsolationError(f"{' '.join(argv)}: {done.stderr.strip()}")


class User(NamedTuple):
    name: str
    uid: int


AGENT = User("harness-agent", 61701)
COMMAND = User("harness-command", 61702)


def ensure(user: User) -> None:
    """The user exists; it has no home, no password and no shell."""
    if subprocess.run(["id", "-u", user.name], capture_output=True, check=False).returncode:
        _run("useradd", "--no-create-home", "--shell", "/usr/sbin/nologin", "--uid", str(user.uid), user.name)


def with_env(env: Mapping[str, str]) -> list[str]:
    """The start of a command line whose program gets `env` and nothing else."""
    return ["/usr/bin/env", "-i", *(f"{name}={value}" for name, value in env.items())]


class Namespaces:
    """The isolation of one trial (module docstring)."""

    def __init__(self, name: str, hidden: Sequence[Path], sessions: Sequence[Path] = ()) -> None:
        self.hidden = [str(path) for path in hidden]
        self.sessions = [str(path) for path in sessions]
        """Hidden from the commands alone: a command sees the work VM, never the agent's own directory."""
        self.agent_space, self.command_space = f"{name}-a", f"{name}-c"
        for user in (AGENT, COMMAND):
            ensure(user)
        for space in (self.agent_space, self.command_space):
            _run("ip", "netns", "add", space)
            _run("ip", "-n", space, "link", "set", "lo", "up")

    def listener(self, port: int) -> socket.socket:
        found: list[socket.socket] = []
        failed: list[OSError] = []

        def work() -> None:
            # the namespace of this thread alone: every other thread of the runner stays where it is
            try:
                with open(f"/run/netns/{self.agent_space}", "rb") as space:
                    if ctypes.CDLL(None, use_errno=True).setns(space.fileno(), CLONE_NEWNET):
                        raise OSError(ctypes.get_errno(), "setns")
                found.append(socket.create_server(("127.0.0.1", port)))
            except OSError as error:
                failed.append(error)

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        if failed:
            raise IsolationError(f"no listener in {self.agent_space}: {failed[0]}")
        return found[0]

    def _enter(self, space: str, steps: Sequence[str], cwd: str, user: User, argv: Sequence[str]) -> list[str]:
        spaces = ["nsenter", f"--net=/run/netns/{space}", "unshare", "--mount", "--propagation", "private"]
        spaces += ["--ipc", "--pid", "--fork", "--kill-child", "--mount-proc"]
        return [*spaces, "/bin/sh", "-ec", ENTER, "enter", *steps, "--", cwd, str(user.uid), *argv]

    def agent(self, argv: Sequence[str], *, cwd: Path, settings: Path) -> list[str]:
        steps = ["bind", str(settings), SETTINGS_DIR, "hide", "/tmp"]
        steps += [part for path in (*SHARED, *self.hidden) for part in ("hide", path)]
        return self._enter(self.agent_space, steps, str(cwd), AGENT, argv)

    def command(self, shell: str, *, workspace: Path, tmp: Path, cwd: str, env: Mapping[str, str]) -> list[str]:
        # the binds first: their sources may lie below a directory that is hidden afterwards
        steps = ["bind", str(workspace), "/mnt", "bind", str(tmp), "/tmp"]
        steps += [part for path in (*SHARED, *self.hidden, *self.sessions) for part in ("hide", path)]
        steps += ["bind", "/mnt", WORKSPACE, "hide", "/mnt"]
        return self._enter(self.command_space, steps, cwd, COMMAND, [*with_env(env), "/bin/bash", "-lc", shell])

    def owner(self, *, to_agent: bool) -> int:
        return (AGENT if to_agent else COMMAND).uid

    def give(self, path: Path, *, to_agent: bool) -> None:
        uid = self.owner(to_agent=to_agent)
        os.chown(path, uid, uid, follow_symlinks=False)
        for directory, names, files in os.walk(path):
            for name in (*names, *files):
                os.chown(Path(directory) / name, uid, uid, follow_symlinks=False)

    def close(self) -> None:
        for space in (self.agent_space, self.command_space):
            _run("ip", "netns", "delete", space)
