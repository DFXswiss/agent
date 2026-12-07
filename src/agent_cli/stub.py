"""Stdlib-only client for the loopback CLI bridge. No store, no git, no tmux.

The bridge token never leaves this process: the client answers the nonce the bridge sends on each connection with
``request_proof`` over that nonce and the request argv.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import socket
import sys
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7846
MAX_REQUEST_BYTES = 1_048_576
TOKEN_FILE_NAME = "cli-bridge.token"
TOKEN_ENV = "AGENT_CLI_BRIDGE_TOKEN"
NO_CHALLENGE = (
    "cli-bridge: the bridge sent no nonce in time; it is busy with other requests, or it predates the request proof"
    " (then restart the agent daemon so it serves the current bridge)"
)
# The current bridge sends its nonce as soon as it accepts the connection, which can wait behind other requests. The
# wait for it stays below the 30 s a bridge from before the request proof gives a connection, so the client gives up
# first and shows NO_CHALLENGE instead of an empty answer.
CHALLENGE_TIMEOUT = 25
ANSWER_TIMEOUT = 30


def token_path() -> Path:
    """The bridge token file of this user's ``$AGENT_HOME`` (default ``~/.local/share/agent``)."""
    override = os.environ.get("AGENT_HOME", "")
    agent_home = Path(override).expanduser() if override else Path.home() / ".local" / "share" / "agent"
    return agent_home / TOKEN_FILE_NAME


def read_token() -> str:
    """The bridge token from ``AGENT_CLI_BRIDGE_TOKEN``, else from the token file."""
    configured = os.environ.get(TOKEN_ENV, "").strip()
    if configured:
        return configured
    path = token_path()
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise SystemExit(f"cli-bridge: cannot read the bridge token {path}; set {TOKEN_ENV}") from exc
    if text == "":
        raise SystemExit(f"cli-bridge: the bridge token {path} is empty; set {TOKEN_ENV}")
    return text


def request_proof(token: str, nonce: str, argv: object) -> str:
    """HMAC-SHA256 under ``token`` of the connection nonce and the JSON form of ``argv``, as hex."""
    message = nonce.encode("utf-8") + b"\n" + json.dumps(argv, separators=(",", ":")).encode("ascii")
    return hmac.new(token.encode("utf-8"), message, hashlib.sha256).hexdigest()


def parse_endpoint(raw: str) -> tuple[str, int]:
    text = raw.strip()
    if text == "":
        raise SystemExit("cli-bridge endpoint is empty")
    if ":" not in text:
        raise SystemExit("cli-bridge endpoint must be host:port")
    host, _, port_s = text.rpartition(":")
    if host == "":
        raise SystemExit("cli-bridge endpoint must be host:port")
    try:
        port = int(port_s)
    except ValueError as exc:
        raise SystemExit("cli-bridge endpoint must be host:port") from exc
    if port <= 0 or port > 65535:
        raise SystemExit("cli-bridge endpoint must be host:port")
    return host, port


def call(argv: list[str], *, endpoint: str | None = None) -> int:
    raw = endpoint if endpoint is not None else os.environ.get("AGENT_CLI_BRIDGE", "")
    if raw is None or raw == "":
        host, port = DEFAULT_HOST, DEFAULT_PORT
    else:
        host, port = parse_endpoint(raw)
    payload = _exchange(host, port, read_token(), argv)
    if not isinstance(payload, dict):
        raise SystemExit("cli-bridge: invalid response")
    stdout = payload.get("stdout")
    stderr = payload.get("stderr")
    code = payload.get("exit_code")
    if isinstance(stdout, str) and stdout:
        sys.stdout.write(stdout)
        if not stdout.endswith("\n"):
            sys.stdout.write("\n")
    if isinstance(stderr, str) and stderr:
        sys.stderr.write(stderr)
        if not stderr.endswith("\n"):
            sys.stderr.write("\n")
    if not isinstance(code, int):
        return 2
    return code


def _exchange(host: str, port: int, token: str, argv: list[str]) -> object:
    """Read the bridge nonce, send ``argv`` with its proof, and return the decoded answer line."""
    try:
        with contextlib.closing(socket.create_connection((host, port), timeout=CHALLENGE_TIMEOUT)) as sock:
            try:
                challenge = _read_line(sock)
            except TimeoutError as exc:
                # A bridge from before the request proof sends nothing first and waits for the request.
                raise SystemExit(NO_CHALLENGE) from exc
            nonce = challenge.get("nonce") if isinstance(challenge, dict) else None
            if not isinstance(nonce, str) or nonce == "":
                raise SystemExit("cli-bridge: invalid response")
            sock.settimeout(ANSWER_TIMEOUT)
            request = {"proof": request_proof(token, nonce, argv), "argv": argv}
            sock.sendall((json.dumps(request) + "\n").encode("utf-8"))
            answer = _read_line(sock)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SystemExit("cli-bridge: invalid response") from exc
    return answer


def _read_line(sock: socket.socket) -> object:
    """Decode the next JSON line the bridge sends."""
    chunks: list[bytes] = []
    total = 0
    while True:
        piece = sock.recv(4096)
        if not piece:
            break
        chunks.append(piece)
        total += len(piece)
        if total > MAX_REQUEST_BYTES:
            raise SystemExit("cli-bridge response too large")
        if b"\n" in piece:
            break
    line: object = json.loads(b"".join(chunks).split(b"\n", 1)[0].decode("utf-8"))
    return line


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    raise SystemExit(call(args))


if __name__ == "__main__":
    main()
