"""Every call of the `git` binary, hardened.

- The environment is built from nothing (`environment`): no `GIT_*` of the service reaches a child, no system or user
  configuration is read, `HOME` is an empty directory, and nothing asks at a terminal.
- `CONFIG` switches off hooks, the file system monitor, credential helpers, redirects and git's own maintenance, and
  refuses every transport but the one of the upstream.
- Arguments are a list, never a shell. Every child has a time limit and a process group of its own, which is ended as a
  whole (`SIGTERM`, on which git removes its lock files, then `SIGKILL`).
- The token of a GitHub App reaches `git` only in the child's environment: `GIT_ASKPASS` names a small program without
  any secret that answers with the variable `TOKEN`.

Nothing a repository contains can run: only bare repositories exist, so there is no checkout, no attribute, no filter
and no submodule.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

CONFIG = (
    "core.hooksPath=/dev/null",
    "core.fsmonitor=false",
    "core.logAllRefUpdates=false",
    "protocol.version=2",
    "protocol.allow=never",
    "http.followRedirects=false",
    "http.lowSpeedLimit=1000",
    "http.lowSpeedTime=60",
    "credential.helper=",
    "submodule.recurse=false",
    "gc.auto=0",
    "maintenance.auto=false",
    "uploadpack.allowAnySHA1InWant=true",
    "uploadpack.allowFilter=true",
)
TOKEN = "GITMIRROR_ASKPASS_TOKEN"
"""The variable of a child's environment that holds the token `ASKPASS` answers with."""
ASKPASS = f"""#!/bin/sh
case "$1" in
  Username*) echo x-access-token ;;
  *) printf '%s\\n' "${TOKEN}" ;;
esac
"""
END_SECONDS = 5.0
"""How long a child may take to end after `SIGTERM`, before `SIGKILL`."""


class GitStopped(Exception):
    """The service stops: no further child is started."""


@dataclass(frozen=True)
class Done:
    """An ended call: its exit code (None: its time limit ended it), its output and its messages."""

    code: int | None
    out: bytes
    err: bytes

    @property
    def ok(self) -> bool:
        return self.code == 0

    def reason(self) -> str:
        """One printable line on a failure, for the log."""
        if self.code is None:
            return "time limit"
        last = (self.err.decode("ascii", "replace").strip().splitlines() or [""])[-1]
        return f"exit {self.code}: " + "".join(char if " " <= char <= "~" else "?" for char in last)[:200]


class Git:
    """The `git` binary for one data directory; `home` is its empty `HOME`, `askpass` the program of `ASKPASS`."""

    def __init__(self, run: Path, transport: str, binary: str | None = None) -> None:
        self.binary = binary or shutil.which("git") or "git"
        self.home = run / "home"
        self.askpass = run / "askpass"
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.askpass.write_text(ASKPASS, "utf-8")
        self.askpass.chmod(0o700)
        config = [*CONFIG, f"protocol.{transport}.allow=always"]
        self.command = [self.binary, *(part for item in config for part in ("-c", item))]
        self._lock = threading.Lock()
        self._live: set[subprocess.Popen[bytes]] = set()
        self._stopped = False

    def environment(self, token: str | None = None) -> dict[str, str]:
        """The whole environment of a child."""
        made = {
            "PATH": f"{os.path.dirname(os.path.abspath(self.binary))}:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.home),
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_LAZY_FETCH": "1",
        }
        if token is not None:
            made |= {"GIT_ASKPASS": str(self.askpass), TOKEN: token}
        return made

    def run(self, args: Sequence[str], *, timeout: float, stdin: bytes = b"", token: str | None = None) -> Done:
        """Run `git <args>` to its end, within `timeout` seconds."""
        process = self._start(args, subprocess.PIPE, subprocess.PIPE, self.environment(token))
        try:
            out, err = process.communicate(stdin, timeout=max(timeout, 0.001))
            return Done(process.returncode, out, err)
        except subprocess.TimeoutExpired:
            self._end(process)
            out, err = process.communicate()
            return Done(None, out, err)
        finally:
            self._forget(process)

    @contextlib.contextmanager
    def serving(self, args: Sequence[str], request: IO[bytes], limit: float) -> Iterator[subprocess.Popen[bytes]]:
        """`git <args>` with the file `request` as its input and its output as a pipe, for the length of the block and
        at most `limit` seconds; what still runs at the end of the block is ended."""
        made = self.environment() | {"GIT_PROTOCOL": "version=2"}
        process = self._start(args, request, subprocess.DEVNULL, made)
        timer = threading.Timer(limit, self._end, [process])
        timer.start()
        try:
            yield process
        finally:
            timer.cancel()
            self._end(process)
            timer.join()
            self._forget(process)
            assert process.stdout is not None  # a pipe (`_start`)
            process.stdout.close()

    def stop(self) -> None:
        """End every child and start no other one."""
        with self._lock:
            self._stopped = True
            live = list(self._live)
        for process in live:
            self._signal(process, signal.SIGTERM)

    def _start(
        self, args: Sequence[str], stdin: int | IO[bytes], stderr: int, environment: dict[str, str]
    ) -> subprocess.Popen[bytes]:
        with self._lock:
            if self._stopped:
                raise GitStopped
            process = subprocess.Popen(
                [*self.command, *args],
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=stderr,
                env=environment,
                cwd=self.home,
                bufsize=0,
                process_group=0,
            )
            self._live.add(process)
            return process

    def _forget(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._live.discard(process)

    def _signal(self, process: subprocess.Popen[bytes], number: signal.Signals) -> None:
        """Signal the child's process group, only while the child runs: afterwards its number may be another's."""
        if process.poll() is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, number)

    def _end(self, process: subprocess.Popen[bytes]) -> None:
        self._signal(process, signal.SIGTERM)
        try:
            process.wait(END_SECONDS)
        except subprocess.TimeoutExpired:
            self._signal(process, signal.SIGKILL)
            process.wait()
