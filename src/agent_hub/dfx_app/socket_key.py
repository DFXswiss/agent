"""The hub's key of the one GitHub App of DFX Agent from the per-device secrets socket (ADR-1759 section 5).

The credentials policy of the infrastructure (principle 0, per-device age encryption) keeps a secret only as an
age entry for exactly one device, decrypted with that device's YubiKey and handed to the consuming process through the
device's Unix socket; plaintext exists only in process memory. This module is the hub's client of that socket: it
keeps the contract of the existing client of the socket (`container/fetch.js` and `container/start.sh` of the
infrastructure's `secrets-socket`), so the same per-connection service serves the hub as it serves the other stacks.

- **Socket**: `AGENT_HUB_DFX_APP_KEY_SOCKET`, an absolute path, a Unix socket - a regular file, a missing path or
  anything else is refused (`delivery_unavailable`), so no plaintext file can stand in for it.
- **Answer** (as `fetch.js`): read until the service closes the connection, at most `MAX_BYTES` and `TIMEOUT_SECONDS`
  in total (one monotonic deadline across the connect and every read, so a trickled answer ends as well);
  valid only when it is UTF-8, not empty, ends with `\\n`, and every line is `NAME=value` with `NAME` of
  `[A-Z_][A-Z0-9_]*` and a value without `\\r`, `\\n` or NUL.
- **Names** (as `start.sh` with `DFX_SECRETS_REQUIRED=AGENT_HUB_DFX_APP_KEY`): exactly one line, `NAME` the required
  name; another name, a repeated one or a missing one is refused (`delivery_invalid`).
- **Value**: the base64 of the RSA private key in PEM (one line, as the socket carries one line per value), 2048 bits or
  more; anything else is `delivery_invalid`.
- **Memory only**: the answer is read into a buffer that is overwritten once the key is parsed; nothing is written to a
  file, to `os.environ`, to a log or to an error. Every refusal names a code and at most a count, never a value.

There is no fallback: without the socket's answer the hub has no key of the App, and every user of the provider stays
fail-closed until the next attempt of the job `dfx_app.verify` succeeds.
"""

from __future__ import annotations

import base64
import os
import re
import socket
import stat
import time
from collections.abc import Callable
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app.provider import DfxAppError

NAME = "AGENT_HUB_DFX_APP_KEY"
MAX_BYTES = 1024 * 1024
TIMEOUT_SECONDS = 180.0
"""The bound of one answer, the default of the existing client (`DFX_SECRETS_TIMEOUT_MS` 180000)."""
MIN_KEY_BITS = 2048
_LINE_RE = re.compile(rb"([A-Z_][A-Z0-9_]*)=([^\r\n\x00]+)")


def _wipe(buffer: bytearray) -> None:
    for index in range(len(buffer)):
        buffer[index] = 0


def _connected(path: str, timeout: float) -> socket.socket:
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(timeout)
    try:
        conn.connect(path)
    except OSError:
        conn.close()
        raise DfxAppError("delivery_unavailable") from None
    return conn


def _answer(
    path: Path, timeout: float, connect: Callable[[str, float], socket.socket], clock: Callable[[], float]
) -> bytearray:
    """The service's whole answer within one deadline of `timeout` seconds from the first step: the connect and every
    read get only the time that remains, so a service that trickles its answer ends with `delivery_timeout` as one
    that never answers (`TIMEOUT_SECONDS`, the bound of one answer)."""
    deadline = clock() + timeout
    try:
        mode = os.stat(path).st_mode
    except OSError:
        raise DfxAppError("delivery_unavailable") from None
    if not stat.S_ISSOCK(mode):
        raise DfxAppError("delivery_unavailable")
    buffer = bytearray()
    remaining = deadline - clock()
    if remaining <= 0:
        raise DfxAppError("delivery_timeout")
    conn = connect(str(path), remaining)
    try:
        while True:
            remaining = deadline - clock()
            if remaining <= 0:
                raise TimeoutError
            conn.settimeout(remaining)
            chunk = conn.recv(65536)
            if not chunk:
                return buffer
            buffer += chunk
            if len(buffer) > MAX_BYTES:
                _wipe(buffer)
                raise DfxAppError("delivery_invalid")
    except TimeoutError:
        _wipe(buffer)
        raise DfxAppError("delivery_timeout") from None
    except OSError:
        _wipe(buffer)
        raise DfxAppError("delivery_unavailable") from None
    finally:
        conn.close()


def _value(buffer: bytearray) -> bytes:
    """The one value of `NAME` in a valid answer (module docstring), else `delivery_invalid`."""
    try:
        bytes(buffer).decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise DfxAppError("delivery_invalid") from None
    if not buffer or not buffer.endswith(b"\n"):
        raise DfxAppError("delivery_invalid")
    lines = bytes(buffer[:-1]).split(b"\n")
    match = _LINE_RE.fullmatch(lines[0]) if len(lines) == 1 else None
    if match is None or match.group(1) != NAME.encode():
        raise DfxAppError("delivery_invalid")
    return match.group(2)


def _key(value: bytes) -> rsa.RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(base64.b64decode(value, validate=True), None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise DfxAppError("delivery_invalid") from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < MIN_KEY_BITS:
        raise DfxAppError("delivery_invalid")
    return key


def fetch(
    path: Path,
    *,
    timeout: float = TIMEOUT_SECONDS,
    connect: Callable[[str, float], socket.socket] = _connected,
    clock: Callable[[], float] = time.monotonic,
) -> rsa.RSAPrivateKey:
    """The App's key from the socket at `path` (module docstring), the whole answer within `timeout` seconds;
    `DfxAppError` with `delivery_unavailable`, `delivery_timeout` or `delivery_invalid` otherwise, never with a
    value."""
    buffer = _answer(path, timeout, connect, clock)
    try:
        return _key(_value(buffer))
    finally:
        _wipe(buffer)
