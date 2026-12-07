"""Loopback allowlist for remote argv. Store and spine only; never git/gh/control.

Each connection gets a fresh nonce; only a request whose proof is the HMAC of that nonce and its argv under the
bridge token of ``$AGENT_HOME/cli-bridge.token`` (mode 0600, owned by the device owner) runs. Other processes on the
host cannot read the file, and the token itself never crosses the socket.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import re
import secrets
import shlex
import socket
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .daemon import agent_argv
from .keys import _ensure_home, _write_new_file
from .runtime import Completed
from .runtime import run_argv as _default_run_argv
from .store import StoreError
from .stub import TOKEN_FILE_NAME, request_proof

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7846
MAX_REQUEST_BYTES = 1_048_576
_TOKEN_SHAPE = re.compile(r"[0-9a-f]{64}")
OUTDATED_CLIENT = "cli-bridge: this client predates the request proof; update agent where the client runs"


def challenge_line(nonce: str) -> dict[str, Any]:
    """The first line of a connection: the nonce, and an answer that a client without the proof prints and exits on.

    A client from before the request proof reads the first line as its answer; the current client reads only
    ``nonce``.
    """
    return {"nonce": nonce, "exit_code": 2, "stdout": "", "stderr": OUTDATED_CLIENT}


def load_or_create_token(agent_home: Path) -> str:
    """The bridge token of ``agent_home``; created with mode 0600 when the file does not exist.

    The new file is written and synced under a temporary name and then linked to its name, so the name never holds a
    partial token. An existing file must be a regular file of the current user without any group or other permission
    bit.
    """
    _ensure_home(agent_home)
    path = agent_home / TOKEN_FILE_NAME
    _create_token_file(path)
    _check_token_file(path, path.lstat())
    # The name may change between `lstat` and `open`: the opened file is checked again and is the one read.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        _check_token_file(path, os.fstat(handle.fileno()))
        token = handle.read().decode("ascii", errors="replace").strip()
    if not _TOKEN_SHAPE.fullmatch(token):
        raise StoreError(f"cli-bridge token {path} is malformed; remove it and restart the bridge")
    return token


def _check_token_file(path: Path, info: os.stat_result) -> None:
    """Refuse a token file that is not a regular file of the current user or that grants any group or other bit."""
    if not stat.S_ISREG(info.st_mode):
        raise StoreError(f"{path} is not a regular file")
    if info.st_uid != os.geteuid():
        raise StoreError(f"{path} belongs to another user")
    if info.st_mode & 0o077:
        raise StoreError(f"{path} grants group or other permissions; run chmod 600 {shlex.quote(str(path))}")


def _create_token_file(path: Path) -> None:
    """Give ``path`` a fresh token unless it exists; the token is complete on disk before the name appears."""
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    _write_new_file(tmp, secrets.token_hex(32).encode("ascii"))
    try:
        fd = os.open(tmp, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        with contextlib.suppress(FileExistsError):
            os.link(tmp, path)
    finally:
        tmp.unlink()


_STORE_COMMANDS = frozenset(
    {
        "activity",
        "task",
        "checklist",
        "round",
        "agent",
        "check",
        "gate",
        "work",
        "allow",
        "next",
        "close-step",
        "models",
        "status",
        "skills",
    }
)
_SESSION_SUB = frozenset({"register", "heartbeat", "list", "close", "skill"})


def allowed(argv: list[str]) -> bool:
    """True when argv is a store/spine command. Control, git, and hub stay local."""
    if not argv:
        return False
    if argv[:2] == ["task", "close-from-pr"]:
        return False
    cmd = argv[0]
    if cmd in _STORE_COMMANDS:
        return True
    if cmd != "session" or len(argv) < 2:
        return False
    return argv[1] in _SESSION_SUB


def handle_request(
    raw: bytes,
    *,
    token: str,
    nonce: str,
    runner: Callable[[list[str]], Completed] | None = None,
) -> dict[str, Any]:
    """Parse one JSON request, check its proof for ``nonce``, run an allowlisted command, return a JSON-ready dict."""
    run = runner or _default_run_argv
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"exit_code": 2, "stdout": "", "stderr": "cli-bridge: invalid JSON"}
    if not isinstance(body, dict):
        return {"exit_code": 2, "stdout": "", "stderr": "cli-bridge: request must be an object"}
    argv = body.get("argv")
    supplied = body.get("proof")
    expected = request_proof(token, nonce, argv)
    if not isinstance(supplied, str) or not supplied.isascii() or not hmac.compare_digest(supplied, expected):
        return {"exit_code": 2, "stdout": "", "stderr": "cli-bridge: proof missing or wrong"}
    if not isinstance(argv, list) or not all(isinstance(item, str) and item != "" for item in argv):
        return {"exit_code": 2, "stdout": "", "stderr": "cli-bridge: argv must be an array of strings"}
    if not allowed(argv):
        return {"exit_code": 2, "stdout": "", "stderr": "cli-bridge: command not allowed"}
    completed = run([*agent_argv(), *argv])
    return {
        "exit_code": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def serve(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    token: str,
    runner: Callable[[list[str]], Completed] | None = None,
    bind: Callable[..., socket.socket] | None = None,
) -> None:
    """Listen on loopback and serve one request per connection that proves ``token``. Does not return."""
    opener = bind or socket.socket
    if host not in ("127.0.0.1", "::1"):
        raise StoreError("cli-bridge bind must be 127.0.0.1 or ::1")
    if token == "":
        raise StoreError("cli-bridge token is empty")
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    sock = opener(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen(16)
    while True:
        try:
            conn, addr = sock.accept()
        except OSError:
            continue
        try:
            conn.settimeout(30)
            del addr
            nonce = secrets.token_hex(32)
            conn.sendall((json.dumps(challenge_line(nonce)) + "\n").encode("utf-8"))
            raw = _read_request(conn)
            payload = handle_request(raw, token=token, nonce=nonce, runner=runner)
            conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        except OSError:
            continue
        except Exception as exc:
            failure = {"exit_code": 2, "stdout": "", "stderr": f"cli-bridge: {type(exc).__name__}"}
            with contextlib.suppress(OSError):
                conn.sendall((json.dumps(failure) + "\n").encode("utf-8"))
            continue
        finally:
            with contextlib.suppress(OSError):
                conn.close()


def _read_request(conn: socket.socket) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        piece = conn.recv(4096)
        if not piece:
            break
        chunks.append(piece)
        total += len(piece)
        if total > MAX_REQUEST_BYTES:
            return b""
        if b"\n" in piece:
            break
    return b"".join(chunks).split(b"\n", 1)[0]
