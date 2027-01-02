"""The trusted configuration of the release gate (ADR-1821, owner's correction of 2026-12-19): which approval keys
count and which deploy target is the one real production target, read only from operator files on the hub's host.

A release counts only with signatures of keys that the receiving device itself allowlists, for exactly the one target
an operator bound by hand: a key a person registered on the platform, or a target a member created through the API,
never authorizes a release by itself.

**The files.** The directory `AGENT_HUB_RELEASE_TRUST_DIR` (`HubConfig.release_trust_dir`) on the hub's
production host holds three files, each a copy an operator made by hand of the public data of the device of
`agent-core/agent-hub`:

- `allowed_signers`: the gate's own `allowed_signers` of that target, unchanged (OpenSSH format);
- `device_sig.pub`: the device's public `ssh-ed25519` signing key line (`device_ed25519.pub`);
- `target`: the hub's ID of the deploy target bound to that device (one UUID line).

The directory and every file are owned by root (`OWNER_UID`), regular files and not symbolic links, and writable by
neither group nor others; the hub runs as another user and reads them only. Nothing of the hub writes them: no route,
no job, no database row. Any deviation - a missing, unreadable, foreign-owned or group/other-writable file, a link, an
empty allowlist, an unparsable line, more than `MAX_BYTES` - leaves the gate without trust: no release counts
(`release_untrusted`).

**The reading.** The job `release.trust` (`load` into memory, `install`) reads the directory every
`jobs.TRUST_SECONDS`; a request and the executor read only memory (`current`), never the file system (ADR-1191).

**The allowlist.** A line is `principals [options] keytype base64 [comment]`; blank lines and `#` comments are
skipped. A line counts only when its key type is `sk-ecdsa-sha2-nistp256@openssh.com` with the platform's RP ID as
application and its options name `namespaces` containing `dfx-deploy-prd`; a `cert-authority` line or another key
type never counts, principals are ignored. A line that does not parse makes the whole file untrusted.

**The keys of agents.** The approval key of a person's agent with full access is the agent's own Ed25519 key
(ADR-5312). A line of the type `ssh-ed25519` whose options name `namespaces` containing `dfx-deploy-prd` lists such a
key (`agent_allowlisted`, `Trust.agent_fingerprints`). It counts only for an approval the hub holds of exactly that
active agent; a listed key of this type that is no approval key of an active agent counts nowhere.
"""

from __future__ import annotations

import base64
import os
import re
import stat
import struct
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID

from agent_hub.crypto.errors import CryptoError
from agent_hub.deploy import sshsig

ALLOWED_SIGNERS = "allowed_signers"
DEVICE_KEY = "device_sig.pub"
TARGET = "target"
FILES = (ALLOWED_SIGNERS, DEVICE_KEY, TARGET)
OWNER_UID = 0
MAX_BYTES = 65536
NAMESPACE = sshsig.NS_PRD
SK_TYPE = sshsig.SK_ECDSA.decode("ascii")
AGENT_TYPE = "ssh-ed25519"
_TARGET_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TOKEN_RE = re.compile(r'(?:[^\s"]|"[^"]*")+')
_OPTION_RE = re.compile(r'([A-Za-z0-9-]+)(?:="([^"]*)")?')


@dataclass(frozen=True)
class Trust:
    """The trusted configuration in memory: the bound target, its device's signing key and the fingerprints of the
    allowlisted approval keys."""

    target: UUID
    device_key: bytes
    fingerprints: frozenset[str]
    loaded_at: datetime | None = None
    agent_fingerprints: frozenset[str] = frozenset()
    """The fingerprints of the allowlisted approval keys of agents (`agent_allowlisted`), kept apart from the
    passkeys: a key of one kind never counts as the other."""


class Untrusted(Exception):
    """The configuration does not hold: its `code` (`not_configured`, `missing`, `unsafe`, `unreadable`, `invalid`,
    `empty`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Memory:
    trust: Trust | None = None
    problem: str = "not_loaded"


def current() -> Trust | None:
    """The trust in memory, None while it does not hold (memory only)."""
    return _Memory.trust


def problem() -> str | None:
    """Why there is no trust (`Untrusted.code` or `not_loaded`), None while it holds."""
    return None if _Memory.trust is not None else _Memory.problem


def install(found: Trust | None, problem_: str = "not_loaded") -> None:
    """Put a reload's result into memory (`None` with its problem: no release counts)."""
    _Memory.trust = found
    _Memory.problem = problem_


def _safe(path: Path, owner: int, *, directory: bool) -> None:
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        raise Untrusted("missing") from None
    except OSError:
        raise Untrusted("unreadable") from None
    kind = stat.S_ISDIR(found.st_mode) if directory else stat.S_ISREG(found.st_mode)
    if not kind or found.st_uid != owner or found.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise Untrusted("unsafe")


def _read(path: Path, owner: int) -> str:
    _safe(path, owner, directory=False)
    try:
        raw = path.read_bytes()
    except OSError:
        raise Untrusted("unreadable") from None
    if len(raw) > MAX_BYTES:
        raise Untrusted("invalid")
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        raise Untrusted("invalid") from None


def _options(text: str) -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    rest = text
    while rest:
        match = _OPTION_RE.match(rest)
        if match is None:
            raise Untrusted("invalid")
        found[match.group(1).lower()] = match.group(2)
        rest = rest[match.end() :]
        if rest.startswith(","):
            rest = rest[1:]
            if not rest:
                raise Untrusted("invalid")
        elif rest:
            raise Untrusted("invalid")
    return found


def _blob(text: str) -> bytes:
    try:
        raw = base64.b64decode(text, validate=True)
    except ValueError:
        raise Untrusted("invalid") from None
    if not raw:
        raise Untrusted("invalid")
    return raw


def _sk_application(blob: bytes) -> tuple[bytes, str] | None:
    """The point and application of an `sk-ecdsa` key blob, None for one that does not have exactly that form."""
    fields: list[bytes] = []
    pos = 0
    while pos < len(blob) and len(fields) < 4:
        if pos + 4 > len(blob):
            return None
        (size,) = struct.unpack(">I", blob[pos : pos + 4])
        fields.append(blob[pos + 4 : pos + 4 + size])
        pos += 4 + size
    if len(fields) != 4 or pos != len(blob) or fields[0] != sshsig.SK_ECDSA or fields[1] != sshsig.NISTP256:
        return None
    if len(fields[2]) != 65 or fields[2][0] != 0x04:
        return None
    try:
        return fields[2], fields[3].decode("ascii")
    except UnicodeDecodeError:
        return None


def allowlisted(text: str, rp_id: str) -> frozenset[str]:
    """The fingerprints of the lines of an `allowed_signers` text that count (module docstring); `Untrusted("invalid")`
    for a line that does not parse."""
    found: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = _TOKEN_RE.findall(stripped)
        if len(tokens) < 3:
            raise Untrusted("invalid")
        options: dict[str, str | None] = {}
        if tokens[1].startswith(("sk-", "ssh-", "ecdsa-")):
            keytype, encoded = tokens[1], tokens[2]
        else:
            if len(tokens) < 4:
                raise Untrusted("invalid")
            options, keytype, encoded = _options(tokens[1]), tokens[2], tokens[3]
        blob = _blob(encoded)
        if keytype != SK_TYPE or "cert-authority" in options:
            continue
        point_app = _sk_application(blob)
        if point_app is None:
            raise Untrusted("invalid")
        namespaces = (options.get("namespaces") or "").split(",")
        if point_app[1] != rp_id or NAMESPACE not in [item.strip() for item in namespaces]:
            continue
        found.add(sshsig.fingerprint(blob))
    return frozenset(found)


def agent_allowlisted(text: str) -> frozenset[str]:
    """The fingerprints of the lines of an `allowed_signers` text that name the approval key of an agent (module
    docstring): the type `ssh-ed25519`, no `cert-authority`, and `namespaces` containing `dfx-deploy-prd`. Only after
    `allowlisted`, which refuses a text with a line that does not parse."""
    found: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = _TOKEN_RE.findall(stripped)
        if len(tokens) < 4 or tokens[1].startswith(("sk-", "ssh-", "ecdsa-")) or tokens[2] != AGENT_TYPE:
            continue
        options, blob = _options(tokens[1]), _blob(tokens[3])
        namespaces = [item.strip() for item in (options.get("namespaces") or "").split(",")]
        if "cert-authority" in options or NAMESPACE not in namespaces:
            continue
        if len(blob) < 32 or blob != sshsig.ed25519_key_blob(blob[-32:]):
            raise Untrusted("invalid")
        found.add(sshsig.fingerprint(blob))
    return frozenset(found)


def load(directory: Path | None, rp_id: str, *, owner: int = OWNER_UID, now: datetime | None = None) -> Trust:
    """Read the trusted configuration (module docstring); `Untrusted` with its code when it does not hold."""
    if directory is None:
        raise Untrusted("not_configured")
    _safe(directory, owner, directory=True)
    texts = {name: _read(directory / name, owner) for name in FILES}
    target_text = texts[TARGET].strip()
    if not _TARGET_RE.fullmatch(target_text):
        raise Untrusted("invalid")
    lines = [line for line in texts[DEVICE_KEY].splitlines() if line.strip()]
    if len(lines) != 1:
        raise Untrusted("invalid")
    device_key: bytes | None
    try:
        device_key = sshsig.parse_ed25519_key_line(lines[0])
    except CryptoError:
        device_key = None
    if device_key is None:
        raise Untrusted("invalid")
    fingerprints = allowlisted(texts[ALLOWED_SIGNERS], rp_id)
    agents = agent_allowlisted(texts[ALLOWED_SIGNERS])
    if not fingerprints and not agents:
        raise Untrusted("empty")
    return Trust(UUID(target_text), device_key, fingerprints, now, agents)


def reload(directory: Path | None, rp_id: str, *, owner: int = OWNER_UID, now: datetime | None = None) -> str | None:
    """Load the configuration and install the result (the job `release.trust`): None when it holds, else the code."""
    try:
        found = load(directory, rp_id, owner=owner, now=now)
    except Untrusted as refused:
        install(None, refused.code)
        return refused.code
    install(found)
    return None
