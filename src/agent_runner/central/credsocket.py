"""The credentials of an external image rule, read from the secrets socket of the central executor's own device
(ADR-538 section 4c, amendment of #1632; the DFX credentials rule, DFXServer/server `docs/policy/credentials.md`).

DFX keeps the secrets of a device in the operator's per-device secrets repository (`secrets/README.md`): one age file
per value, encrypted for exactly one recipient, the attested YubiKey of that device (`secrets/devices/<device>/`:
`device.conf`, `recipient.txt`, `attestation/`). A daemon of the device (on its Macs a launchd LaunchDaemon,
`infrastructure/<device>/secrets-socket/bin/serve.sh`) decrypts them for each connection and answers every value of
its stack as `NAME=value` lines on a Unix socket; the plaintext is only in memory, and a failure answers nothing. This
module is the executor's client of that socket, the same reading as the secrets repository's own clients
(`container/fetch.js`, `container/files.py`):

- **Where** (`read`): the path of the executor's setting `BUILD_CREDENTIALS_SOCKET`
  (`RunnerConfig.build_credentials_socket`). Unset is refused. The path must be a socket itself (no link to one),
  owned by this process's user and open to nobody else (no permission bit for group or others), in a directory owned by
  this user or root that nobody else may write.
- **The answer**: one connection, at most `MAX_BYTES` within `TIMEOUT_S` (the secrets repository's clients wait as
  long: two connections at once share the device's one YubiKey, `serve.sh`'s lock). It is UTF-8, ends with a line
  break, and every line is `NAME=value` with a name of `NAME_RE` and a value without CR or NUL, each name once.
- **What is kept**: only the values the rule names (`agent_hub.central.buildrule`, `credentials`); every other value of
  the answer and the raw answer are dropped before `read` returns. Nothing is written to a file, and no value enters an
  error, a log line or a report: a refusal names its code only.
- **The forms of the values** (`external`): the registry token and its account one printable line each
  (`TOKEN_RE`); the signing key (an unencrypted ECDSA P-256 key) and the build App's private key each the standard
  base64 of its PEM text in one line, because the socket carries one line per value (`base64 -w0 key.pem` piped into
  the secrets repository's `secrets/bin/add-secret`).

Every failure is a refusal of the step, never a fall back to another source (the executor holds central records for
the branch rules only, and an external rule never reads them):

- `UNAVAILABLE` (`credential_socket_unavailable`): the setting unset; no socket at the path, a path that is no socket,
  of another owner or open to others; the connection or the read failed or timed out; an empty answer (what
  `serve.sh` sends on every failure of its own) or one larger than `MAX_BYTES`;
- `INVALID` (`credential_socket_invalid`): an answer out of form, a name twice in it, or a named value out of the form
  its use needs;
- `MISSING` (`credential_missing`): a named value the answer does not hold, or holds empty.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import socket
import stat
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner.central.builds import Refused
from agent_runner.crypto.centralsecrets import secretformat

UNAVAILABLE = "credential_socket_unavailable"
"""The refusal of a step whose credentials the socket did not answer (module docstring)."""
INVALID = "credential_socket_invalid"
"""The refusal of a step whose socket answered out of form (module docstring)."""
MISSING = "credential_missing"
"""The refusal of a step whose socket holds no value, or an empty one, under a name the rule gives."""
MAX_BYTES = 1024 * 1024
"""The largest answer taken, as the secrets repository's `fetch.js` and `files.py`."""
TIMEOUT_S = 180.0
"""How long one answer may take, as the secrets repository's `fetch.js` and `files.py` wait."""
NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
LINE_RE = re.compile(r"^([A-Z_][A-Z0-9_]*)=([^\r\n\x00]*)$")
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
"""The registry token and its account: one printable line, as the central record of a branch rule holds them."""
MAX_KEY_CHARS = 16 * 1024
"""The longest base64 of a key's PEM text taken."""


def _refuse_unsafe(path: Path) -> None:
    """`UNAVAILABLE` unless `path` is a socket of this user that nobody else may open, in a directory nobody else may
    write (module docstring, **Where**)."""
    uid = os.geteuid()
    try:
        found = path.lstat()
        parent = path.parent.lstat()
    except OSError:
        raise Refused(UNAVAILABLE) from None
    if not stat.S_ISSOCK(found.st_mode) or found.st_uid != uid or found.st_mode & 0o077:
        raise Refused(UNAVAILABLE)
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid not in (uid, 0) or parent.st_mode & 0o022:
        raise Refused(UNAVAILABLE)


def ready(path: Path | None) -> bool:
    """The socket at `path` passes the checks of **Where** now (set, a socket of this user open to nobody else, in a
    directory nobody else may write), without connecting: the executor announces `central.builds.socket` only then
    (`agent_runner.central.buildrun.socket_ready`). Its values are read and checked at each step (`read`)."""
    if path is None:
        return False
    try:
        _refuse_unsafe(path)
    except Refused:
        return False
    return True


def _answer(path: Path, timeout: float) -> bytes:
    """The whole answer of one connection (module docstring, **The answer**)."""
    deadline = time.monotonic() + timeout
    chunks: list[bytes] = []
    size = 0
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(timeout)
        connection.connect(str(path))
        while True:
            connection.settimeout(max(deadline - time.monotonic(), 0.001))
            chunk = connection.recv(65536)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BYTES:
                raise Refused(UNAVAILABLE)
            chunks.append(chunk)
    except OSError:  # refused, gone, reset or timed out
        raise Refused(UNAVAILABLE) from None
    finally:
        connection.close()
    return b"".join(chunks)


def _lines(raw: bytes) -> dict[str, str]:
    """Every `NAME=value` of an answer; `UNAVAILABLE` for an empty one, `INVALID` for one out of form."""
    if not raw:
        raise Refused(UNAVAILABLE)  # serve.sh answers nothing on every failure of its own
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(INVALID) from None
    if not text.endswith("\n"):
        raise Refused(INVALID)
    values: dict[str, str] = {}
    for line in text[:-1].split("\n"):
        found = LINE_RE.fullmatch(line)
        if found is None or found.group(1) in values:
            values.clear()
            raise Refused(INVALID)
        values[found.group(1)] = found.group(2)
    return values


def read(path: Path | None, names: Sequence[str], *, timeout: float = TIMEOUT_S) -> dict[str, str]:
    """The values `names` from the secrets socket at `path`, in memory only (module docstring); `Refused` with
    `UNAVAILABLE`, `INVALID` or `MISSING`."""
    if path is None:
        raise Refused(UNAVAILABLE)
    if not names or len(set(names)) != len(names) or not all(NAME_RE.fullmatch(name) for name in names):
        raise Refused(INVALID)
    _refuse_unsafe(path)
    values = _lines(_answer(path, timeout))
    try:
        if any(not values.get(name) for name in names):
            raise Refused(MISSING)
        return {name: values[name] for name in names}
    finally:
        values.clear()


@dataclass(frozen=True)
class Credentials:
    """The credentials of an external rule for one step (module docstring, **The forms of the values**); never shown."""

    registry_username: str = field(repr=False)
    registry_token: str = field(repr=False)
    signing_key: str = field(repr=False)
    """The signing key's PEM text (`agent_runner.ci.signing.load_key`)."""
    app_key: str = field(repr=False)
    """The build App's private key, PEM text."""


def _pem(value: str) -> str:
    """The PEM text of a key the socket carries as the base64 of its PEM (module docstring); `INVALID` otherwise."""
    if len(value) > MAX_KEY_CHARS:
        raise Refused(INVALID)
    try:
        text = base64.b64decode(value, validate=True).decode("ascii")
    except (binascii.Error, ValueError):
        raise Refused(INVALID) from None
    found = secretformat.pem(text)
    if found is None:
        raise Refused(INVALID)
    return found


def external(path: Path | None, credentials: Mapping[str, Any], *, timeout: float = TIMEOUT_S) -> Credentials:
    """The credentials of an external rule whose `credentials` name the four values (module docstring): read once from
    the socket at `path` and checked in their forms; `Refused` with `UNAVAILABLE`, `INVALID` or `MISSING`."""
    from agent_runner.ci import signing  # noqa: PLC0415 - only the external rules sign

    names = {
        value: str(credentials[value]) for value in ("registry_username", "registry_token", "signing_key", "app_key")
    }
    values = read(path, list(names.values()), timeout=timeout)
    try:
        username, token = values[names["registry_username"]], values[names["registry_token"]]
        if not TOKEN_RE.fullmatch(username) or not TOKEN_RE.fullmatch(token):
            raise Refused(INVALID)
        key, app_key = _pem(values[names["signing_key"]]), _pem(values[names["app_key"]])
        try:
            signing.load_key(key)
        except signing.SignatureInvalid:
            raise Refused(INVALID) from None
        return Credentials(registry_username=username, registry_token=token, signing_key=key, app_key=app_key)
    finally:
        values.clear()
