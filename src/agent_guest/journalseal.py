"""The guest journal's content of a session, sealed under a key of its task (ADR-776 section 4).

The journal database of a workgroup VM (``agent_guest.journal``) lies outside the sessions' encrypted folders: one file
for every session of the VM. What a session's records carry - its output, tool calls, hook events, requests and the
answers of its operations - and the payload columns of its rows (``pending.request`` and ``pending.answer``, the sender
line ``prompt_registry.speaker``, the prompt digest ``prompt_registry.sha256``, and in ``guest_meta`` the text of a
notice until it is settled, ``agent_guest.prompts``, ADR-5761) are therefore written sealed with the session's journal
key, which comes from the task's key: the purge zeroes the rows and empties the WAL, and whatever
bytes of them are left in the VM disk's free space are ciphertext no key opens once the runner destroyed the task's key.

**Key.** ``journal_key(fs_key)`` = HKDF-SHA256(the session's folder key, info ``INFO``, 64 bytes): the folder key the
runner sends with every start and resume (``fs_key``, ``taskwipe.folders.session_key``), so the runner derives the same
key from the task's key and no new key travels. The guest keeps it in the session's own encrypted folder
(``<session dir>/journal.key``, root's, 0400, in the root-owned base the session cannot write): readable exactly while
the kernel holds the folder key - across restarts of the control process, gone with the purge, and after a restart of
the VM until the next resume brings the folder key again.

**Cipher** (standard library only, as every guest module but `bootkey`; the kernel's AEAD socket is disabled in the
golden image):
the first 32 bytes of the key encrypt, the last 32 authenticate. A random 16-byte nonce; the keystream is SHAKE256 of
``STREAM`` || the encryption key || the nonce (a keyed SHAKE256 stream, the construction of KMAC, NIST SP 800-185);
the tag is HMAC-SHA256(authentication key, ``VERSION`` || len(aad) || aad || nonce || ciphertext), checked before
anything is decrypted (encrypt-then-MAC). The associated data binds a sealed text to its session and its purpose (the
record's kind, or the column), so it opens nowhere else. Text form: ``v1.`` + base64url(nonce || ciphertext || tag).

**Records.** A record of a kind that carries content (every kind but ``CLEAR_KINDS``: output, tool calls, hook events,
file changes, requests, reads, refusals, relays) keeps ``seq``, ``ts``, ``session_id`` and ``kind`` and has the body
``{"sealed": text}`` (``envelope``); the runner opens it with the key it derives (``agent_runner.sessions.sealed``),
the guest where it reads such a body itself (``Sealer.body``: the counters of ``metrics``, the transcript reader). The
kinds of ``CLEAR_KINDS`` carry codes, times, IDs and counts only and stay in clear, so the guest's own queries on them
(a refused prompt, a session's state) work as before. A session without a folder key (an older runner) is written as
before. A session whose folder is encrypted but whose key file cannot be read (a restarted VM before the session's
resume) can produce no content - its agent cannot read its folder - so a record with content is refused (``Locked``).

**Marks.** That a session has a journal key is kept outside its folder too: an empty file ``<session>.sealed`` in the
sessions' meta directory (``MARK_DIR``), written before the key file and removed only by the session's purge, with its
rows (``Sealer.unmark``). So a session whose folder was removed after it ended (the cleanup removes the folder and its
meta file, the rows stay until the purge) stays locked - also when the folder was never unlocked in this process (a
restarted VM) and after a restart of the control process - and no late answer of a pending call of it is written in
clear.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import threading
from collections.abc import Callable
from typing import Any

from agent_guest import fscrypt

KEY_BYTES = 64
INFO = b"agent-guest-journal\0v1"
STREAM = b"agent-guest-journal-stream\0"
VERSION = b"v1\0"
PREFIX = "v1."
NONCE_BYTES = 16
TAG_BYTES = 32
KEY_FILE = "journal.key"
MARK_DIR = "/var/lib/agent-guest/sessions"
"""Where the marks of the sessions with a journal key lie: the sessions' meta directory (``sessions.META_DIR``)."""
MARK_SUFFIX = ".sealed"
FIELD = "sealed"
CLEAR_KINDS = frozenset(
    {"session.state", "guest.error", "usage", "session.tools_ready", "session.pr_missing", "ping.delivered", "metrics"}
)
"""The kinds written in clear: codes, times, IDs and counts, no content of the session (``03-api.md`` section 7.2)."""
ANSWER = "pending.answer"
REQUEST = "pending.request"
SPEAKER = "prompt.speaker"
PROMPT = "prompt.digest"
NOTICE = "prompt.notice"
"""Purposes of the sealed columns (their associated data)."""


class SealError(ValueError):
    """A sealed text that is not one, or does not open with the key (changed, of another session or purpose)."""


class Locked(Exception):
    """The session's folder is encrypted, but its journal key cannot be read (module docstring)."""


def _hkdf(ikm: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(bytes(32), ikm, hashlib.sha256).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def journal_key(fs_key: bytes) -> bytes:
    """The session's journal key from its folder key (module docstring)."""
    return _hkdf(fs_key, INFO, KEY_BYTES)


def _aad(session_id: str, purpose: str) -> bytes:
    return session_id.encode("ascii") + b"\0" + purpose.encode("ascii")


def _xor(data: bytes, stream: bytes) -> bytes:
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(data), "big") if data else b""


def _tag(key: bytes, aad: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
    message = VERSION + len(aad).to_bytes(8, "big") + aad + nonce + ciphertext
    return hmac.new(key[32:], message, hashlib.sha256).digest()


def seal(key: bytes, session_id: str, purpose: str, plaintext: bytes) -> str:
    """``plaintext`` sealed for the session and purpose (module docstring)."""
    if len(key) != KEY_BYTES:
        raise ValueError("a journal key is 64 bytes")
    nonce = os.urandom(NONCE_BYTES)
    stream = hashlib.shake_256(STREAM + key[:32] + nonce).digest(len(plaintext)) if plaintext else b""
    ciphertext = _xor(plaintext, stream)
    tag = _tag(key, _aad(session_id, purpose), nonce, ciphertext)
    return PREFIX + base64.urlsafe_b64encode(nonce + ciphertext + tag).rstrip(b"=").decode("ascii")


def open_text(key: bytes, session_id: str, purpose: str, text: str) -> bytes:
    """The plaintext of a sealed text; ``SealError`` when it is none or does not open."""
    if len(key) != KEY_BYTES or not isinstance(text, str) or not text.startswith(PREFIX):
        raise SealError("not a sealed text")
    body = text[len(PREFIX) :]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except ValueError:  # binascii.Error
        raise SealError("not a sealed text") from None
    if len(raw) < NONCE_BYTES + TAG_BYTES:
        raise SealError("not a sealed text")
    nonce, ciphertext, tag = raw[:NONCE_BYTES], raw[NONCE_BYTES:-TAG_BYTES], raw[-TAG_BYTES:]
    if not hmac.compare_digest(tag, _tag(key, _aad(session_id, purpose), nonce, ciphertext)):
        raise SealError("does not open")
    stream = hashlib.shake_256(STREAM + key[:32] + nonce).digest(len(ciphertext)) if ciphertext else b""
    return _xor(ciphertext, stream)


def envelope(text: str) -> dict[str, str]:
    """The body of a sealed record."""
    return {FIELD: text}


def sealed_text(body: Any) -> str | None:
    """The sealed text of a record body or column that is an envelope, else None."""
    if isinstance(body, dict) and len(body) == 1 and isinstance(body.get(FIELD), str):
        return str(body[FIELD])
    return None


def digest(key: bytes | None, text: str) -> str:
    """The digest of a prompt the registry matches by (``prompt_registry.sha256``): HMAC-SHA256 under the journal
    key when the session has one, so no digest of a prompt outlives the task's key; SHA-256 as before without."""
    data = text.encode("utf-8", "surrogatepass")
    if key is None:
        return hashlib.sha256(data).hexdigest()
    return hmac.new(key[32:], _aad("", PROMPT) + data, hashlib.sha256).hexdigest()


def write_key(base: str, key: bytes) -> None:
    """Keep the journal key in the session's encrypted base (module docstring); the same key again changes nothing."""
    path = os.path.join(base, KEY_FILE)
    if read_key(base) == key:
        return
    part = path + ".part"
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o400)
    try:
        os.write(fd, key)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(part, path)


def read_key(base: str) -> bytes | None:
    """The journal key kept in the session's base; None when there is none or the folder is locked (no folder key in
    the kernel: the name is not found or the content not readable)."""
    try:
        fd = os.open(os.path.join(base, KEY_FILE), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        data = os.read(fd, KEY_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return data if len(data) == KEY_BYTES else None


class Sealer:
    """The journal keys of the sessions of one control process (``Journal.sealer``); thread-safe."""

    def __init__(
        self,
        session_dir: Callable[[str], str],
        encrypted: Callable[[str], bool] | None = None,
        marks: str | None = None,
    ) -> None:
        """``marks``: the directory of the sessions' marks (module docstring, ``MARK_DIR``); None keeps none (tests)."""
        self._session_dir = session_dir
        self._is_encrypted = fscrypt.encrypted if encrypted is None else encrypted
        self._marks = marks
        self._keys: dict[str, bytes] = {}
        self._plain: set[str] = set()
        self._had_key: set[str] = set()
        """Sessions known to have a key (in this process, or by their mark): once their key cannot be read they stay
        locked, also when their base is gone, so nothing of them is written in clear afterwards."""
        self._lock = threading.Lock()

    def _mark_path(self, session_id: str) -> str | None:
        return None if self._marks is None else os.path.join(self._marks, session_id + MARK_SUFFIX)

    def _mark(self, session_id: str) -> None:
        """Keep the session's mark (module docstring); an ``OSError`` when it cannot be written (the caller's undo)."""
        path = self._mark_path(session_id)
        if path is None or os.path.exists(path):
            return
        os.makedirs(self._marks or "", mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _marked(self, session_id: str) -> bool:
        path = self._mark_path(session_id)
        return path is not None and os.path.lexists(path)

    def unmark(self, session_id: str) -> None:
        """The session's purge removed its rows: its mark goes (one left behind only keeps it locked)."""
        path = self._mark_path(session_id)
        if path is not None:
            with contextlib.suppress(OSError):
                os.unlink(path)

    def put(self, session_id: str, fs_key: bytes) -> bytes | None:
        """The journal key of a session's folder key, kept in its base and in this process (start and resume), the
        session marked first; None - nothing kept - when the base is not encrypted (a session started before its runner
        sent keys): the key file is never written in clear."""
        base = self._session_dir(session_id)
        if not self._encrypted(base):
            return None
        key = journal_key(fs_key)
        self._mark(session_id)
        write_key(base, key)
        with self._lock:
            self._keys[session_id] = key
            self._had_key.add(session_id)
            self._plain.discard(session_id)
        return key

    def forget(self, session_id: str) -> None:
        """The session's folder is locked (its purge, or its removal after it ended): its key leaves this process; the
        session stays known as one with a key (``locked``)."""
        with self._lock:
            if self._keys.pop(session_id, None) is not None:
                self._had_key.add(session_id)
            self._plain.discard(session_id)

    def key(self, session_id: str) -> bytes | None:
        """The session's journal key, None when it has none (or its folder is locked)."""
        with self._lock:
            found = self._keys.get(session_id)
            if found is not None or session_id in self._plain:
                return found
            had_key = session_id in self._had_key
        base = self._session_dir(session_id)
        found = read_key(base)
        if found is not None:
            with contextlib.suppress(OSError):
                self._mark(session_id)  # a session keyed by an earlier process (its key file came first)
        marked = had_key or self._marked(session_id)
        with self._lock:
            if found is not None:
                self._keys[session_id] = found
                self._had_key.add(session_id)
            elif marked:
                self._had_key.add(session_id)  # keyed once: locked, also when its base is gone
            elif not self._encrypted(base):
                self._plain.add(session_id)  # a folder never becomes encrypted later
        return found

    def _encrypted(self, base: str) -> bool:
        """Whether the base has an encryption policy; a refusal of the kernel counts as encrypted (nothing is then
        written in clear by mistake)."""
        try:
            return self._is_encrypted(base)
        except fscrypt.FscryptError:
            return True

    def locked(self, session_id: str) -> bool:
        """The session's folder is encrypted (or had a key in this process) but its key cannot be read now."""
        if self.key(session_id) is not None:
            return False
        with self._lock:
            if session_id in self._had_key:
                return True
            if session_id in self._plain:
                return False
        return self._encrypted(self._session_dir(session_id))

    def record(self, session_id: str, kind: str, text: str) -> str:
        """The stored body of a record of the session: a kind with content sealed with its key, in clear without one;
        ``Locked`` for such a kind of a session whose folder is locked; a kind of ``CLEAR_KINDS`` as it is (module
        docstring)."""
        if kind in CLEAR_KINDS:
            return text
        key = self.key(session_id)
        if key is not None:
            sealed = seal(key, session_id, kind, text.encode("utf-8", "surrogatepass"))
            return '{"' + FIELD + '":"' + sealed + '"}'
        if self.locked(session_id):
            raise Locked(session_id)
        return text

    def body(self, session_id: str, kind: str, stored: str) -> Any:
        """The body of a stored record as the guest reads it back: a sealed one opened (an empty object when it does
        not open - the session's folder locked, or changed), any other parsed as it is."""
        value = json.loads(stored)
        text = sealed_text(value)
        if text is None:
            return value
        key = self.key(session_id)
        if key is None:
            return {}
        try:
            return json.loads(open_text(key, session_id, kind, text))
        except (SealError, UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def column(self, session_id: str, purpose: str, text: str) -> str:
        """A payload column of the session's rows: an envelope under its key, in clear for a session without one;
        ``Locked`` for a session whose folder is locked (the caller refuses the write)."""
        key = self.key(session_id)
        if key is None:
            if self.locked(session_id):
                raise Locked(session_id)
            return text
        sealed = seal(key, session_id, purpose, text.encode("utf-8", "surrogatepass"))
        return '{"' + FIELD + '":"' + sealed + '"}'

    def opened(self, session_id: str, purpose: str, stored: str) -> str | None:
        """The clear text of a column written by ``column``; None when it is sealed and does not open (the folder is
        locked, or it was changed)."""
        if not stored.startswith('{"' + FIELD + '":"'):
            return stored
        text = stored[len(FIELD) + 5 : -2]
        key = self.key(session_id)
        if key is None:
            return None
        try:
            return open_text(key, session_id, purpose, text).decode("utf-8", "surrogatepass")
        except SealError:
            return None
