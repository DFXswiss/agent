"""One operation of the hosted orchestrator's bridge, carried out inside its unit (``agent_guest.bridge``, ADR-5552).

Standalone: the standard library only, run as ``python3 -I -c <this source>`` by the account of the bridge. It reads
one JSON document from standard input and writes one JSON document to standard output:

* ``{"type": "host.exec", "command", "cwd"?, "stdin"?, "timeout_seconds"}`` runs ``/bin/sh -c <command>`` in the
  working directory (default the work directory) and answers the result of ``host.exec``: ``exit_code``, ``stdout``,
  ``stderr`` (the first ``MAX_OUTPUT`` bytes of each), ``stdout_bytes``, ``stderr_bytes``, ``truncated``,
  ``timed_out``, ``duration_ms``.
* ``{"type": "host.file", "action": "read"|"write", "path", "content"?, "encoding"?}`` reads or writes one regular
  file of at most ``MAX_FILE`` bytes and answers the result of ``host.file``.

A path is absolute or starts with ``~/``, which is the work directory. A refusal is ``{"reason": <code>}`` with a code
of the bridge's closed list (``invalid``, ``not_found``, ``no_permission``, ``too_large``, ``failed``). Nothing is
logged: the command, its input and its output are content.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Any

MAX_OUTPUT = 65536
MAX_FILE = 131072
MAX_COMMAND = 8192
MAX_STDIN = 65536
MAX_PATH = 1024
MAX_TIMEOUT = 600
SHELL = "/bin/sh"


class Refusal(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def expand(path: object, home: str) -> str:
    if not isinstance(path, str) or not path or len(path) > MAX_PATH or "\x00" in path:
        raise Refusal("invalid")
    if path.startswith("~/"):
        return os.path.join(home, path[2:])
    if path.startswith("/"):
        return path
    raise Refusal("invalid")


def _directory(path: str) -> None:
    try:
        found = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        raise Refusal("not_found") from None
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("invalid") from None
    if not stat.S_ISDIR(found.st_mode):
        raise Refusal("not_found")


class _Kept:
    """The first ``MAX_OUTPUT`` bytes of a stream, and the count of all of them."""

    def __init__(self, pipe: Any) -> None:
        self.data = bytearray()
        self.count = 0
        self.thread = threading.Thread(target=self._read, args=(pipe,), daemon=True)
        self.thread.start()

    def _read(self, pipe: Any) -> None:
        while True:
            chunk = pipe.read1(65536)
            if not chunk:
                return
            self.count += len(chunk)
            self.data.extend(chunk[: max(0, MAX_OUTPUT - len(self.data))])


def _feed(pipe: Any, data: bytes) -> None:
    with contextlib.suppress(OSError):  # the command closed its input
        pipe.write(data)
        pipe.close()


def run(document: dict[str, Any], home: str) -> dict[str, Any]:
    command, stdin = document.get("command"), document.get("stdin", "")
    timeout = document.get("timeout_seconds")
    if not isinstance(command, str) or not command or len(command) > MAX_COMMAND or "\x00" in command:
        raise Refusal("invalid")
    if not isinstance(stdin, str) or len(stdin) > MAX_STDIN:
        raise Refusal("invalid")
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
        raise Refusal("invalid")
    cwd = expand(document.get("cwd", "~/"), home)
    _directory(cwd)
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            [SHELL, "-c", command],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("failed") from None
    out, err = _Kept(process.stdout), _Kept(process.stderr)
    threading.Thread(target=_feed, args=(process.stdin, stdin.encode()), daemon=True).start()
    deadline = started + timeout
    # until the command has ended and closed its output, never past the deadline; what is left dies with the unit
    while process.poll() is None or out.thread.is_alive() or err.thread.is_alive():
        if time.monotonic() > deadline:
            break
        time.sleep(0.05)
    timed_out = process.poll() is None or out.thread.is_alive() or err.thread.is_alive()
    if timed_out:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
    code = process.poll()
    return {
        "exit_code": None if timed_out or code is None or code < 0 else code,
        "stdout": bytes(out.data).decode("utf-8", errors="replace"),
        "stderr": bytes(err.data).decode("utf-8", errors="replace"),
        "stdout_bytes": out.count,
        "stderr_bytes": err.count,
        "truncated": out.count > len(out.data) or err.count > len(err.data),
        "timed_out": timed_out,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


def _regular(path: str, flags: int) -> int:
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise Refusal("invalid")
    except FileNotFoundError:
        if flags == os.O_RDONLY:
            raise
    descriptor = os.open(path, flags | os.O_NONBLOCK, 0o600)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise Refusal("invalid")
    os.set_blocking(descriptor, True)
    return descriptor


def file(document: dict[str, Any], home: str) -> dict[str, Any]:
    action, raw = document.get("action"), document.get("path")
    encoding = document.get("encoding", "utf8")
    if action not in ("read", "write") or encoding not in ("utf8", "base64"):
        raise Refusal("invalid")
    path = expand(raw, home)
    try:
        if action == "read":
            if "content" in document:
                raise Refusal("invalid")
            with os.fdopen(_regular(path, os.O_RDONLY), "rb") as handle:
                data = handle.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise Refusal("too_large")
            content = data.decode("utf-8", errors="replace") if encoding == "utf8" else base64.b64encode(data).decode()
            return {"action": "read", "path": raw, "bytes": len(data), "content": content, "encoding": encoding}
        text = document.get("content")
        if not isinstance(text, str):
            raise Refusal("invalid")
        try:
            data = text.encode() if encoding == "utf8" else base64.b64decode(text, validate=True)
        except ValueError:
            raise Refusal("invalid") from None
        if len(data) > MAX_FILE:
            raise Refusal("too_large")
        with os.fdopen(_regular(path, os.O_WRONLY | os.O_CREAT), "wb") as handle:
            handle.truncate(0)
            handle.write(data)
        return {"action": "write", "path": raw, "bytes": len(data)}
    except FileNotFoundError:
        raise Refusal("not_found") from None
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("failed") from None


def main() -> int:
    home = os.getcwd()
    try:
        document = json.loads(sys.stdin.read())
        if not isinstance(document, dict):
            raise Refusal("invalid")
        kind = document.get("type")
        if kind == "host.exec":
            answer = run(document, home)
        elif kind == "host.file":
            answer = file(document, home)
        else:
            raise Refusal("invalid")
    except Refusal as refusal:
        answer = {"reason": refusal.reason}
    except ValueError:
        answer = {"reason": "invalid"}
    sys.stdout.write(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
