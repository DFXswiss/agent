"""The conflict key and the sealed conflict notice of a pull-request link (04-crypto.md section 4.11b, ADR-608).

The hub keeps the merge state of every linked pull request (`agent_hub.contexts.watch`) without learning the pull
request, its base or its head, and a conflict notice for a task whose session is not live goes through the hub to the
device that runs the task's next session. Each uses its own key of the workgroup epoch of the link (one key per
purpose, as the tag and the body of a link in section 4.11a):

- `k_conflict = HKDF(ikm=WK_e, info=P || "pr-notice-key")` and `k_notice = HKDF(ikm=WK_e, info=P || "pr-notice-body")`;
- `conflict_key = b64u(HMAC-SHA256(k_conflict, canonical({"head": head_sha, "tag": tag})))`: equal keys are the conflict
  of the same head of the same link, whatever its base tip - a commit of the base is no new conflict -, and the hub
  cannot tell which commit a key names; it forgets which key was told once the link is read `clean`;
- `sealed = b64u(nonce(12) || AES-256-GCM(k_notice, pad(body_json({"actor": actor, "key": conflict_key, "text":
  text})), AAD))` (body JSON of section 1: UTF-8, any character of a path or branch and the text's line breaks kept),
  padded with zero bytes to `NOTICE_BYTES` (the length tells nothing about the conflict), with
  `AAD = P || "pr-notice\\0" || wg_id || "\\0" || epoch || "\\0" || tag || "\\0" || task_id`: the hub can move a
  notice to no other link, workgroup or task. `actor` is the person the turn of the notice acts for (the person of the
  last turn of the session that could not take it, or null), so the hub never chooses who a session acts for.

`open_notice` refuses a sealed text of another length (`header_invalid`), a body that does not open
(`decrypt_failed`) and a padding or plaintext that is not exactly the sealed form (`header_invalid`).

The auto-merge keys of a link (ADR-695 section 10 point 3) are made the same way as the conflict key, each under its
own key of the workgroup epoch, so the hub compares heads and facts without learning either:

- `k_head = HKDF(ikm=WK_e, info=P || "pr-automerge-head")`, `head_key = b64u(HMAC-SHA256(k_head, canonical({"head":
  head_sha, "tag": tag})))`: equal keys are the same head of the same link;
- `k_facts = HKDF(ikm=WK_e, info=P || "pr-automerge-facts")`, `facts_key = b64u(HMAC-SHA256(k_facts,
  canonical({"facts": facts, "head": head_sha, "tag": tag})))` over the reported facts without the two keys and
  without `head_at` (`UNKEYED`), with the head: equal keys are the same facts of the same head. `head_at` may be the
  time of the read and would change the key on every read, so an ordered merge would always be `outdated`; the head
  key pins the head, and the hub checks the quiet time on the reported `head_at` (a read-time `head_at` never lets a
  quiet time pass: fail closed).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cryptography.hazmat.primitives import hashes, hmac

from agent_runner.crypto import aead, fields
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    body_json,
    canonical,
    parse_json,
    require_bytes,
    require_keys,
)
from agent_runner.crypto.errors import fail
from agent_runner.crypto.kdf import KEY_BYTES, hkdf

CONFLICT_INFO = b"pr-notice-key"
NOTICE_INFO = b"pr-notice-body"
HEAD_INFO = b"pr-automerge-head"
FACTS_INFO = b"pr-automerge-facts"
LABEL = b"pr-notice\x00"
NOTICE_BYTES = 16384
"""The padded plaintext of a sealed notice."""
SEALED_BYTES = aead.NONCE_BYTES + NOTICE_BYTES + aead.TAG_BYTES
TEXT_MAX = 12000
"""The longest notice text (characters). The watch's conflict notice names no files and stays far below
it (`agent_runner.github.watch._notice`); an older runner's notice with up to 50 paths and a migration note fits too."""
_SHA_LENGTHS = (40, 64)
UNKEYED = frozenset({"head_at"})
"""The facts `facts_key` leaves out: `head_at` may be the time of the read (no push time found) and so differ on every
read; the head key pins the head, and the hub checks a quiet time on the reported `head_at` itself."""


def conflict_mac_key(workgroup_key: bytes) -> bytes:
    """`k_conflict = HKDF(WK_e, info=P || "pr-notice-key")`: the HMAC key of `conflict_key`."""
    return hkdf(require_bytes(workgroup_key, KEY_BYTES), P + CONFLICT_INFO)


def notice_key(workgroup_key: bytes) -> bytes:
    """`k_notice = HKDF(WK_e, info=P || "pr-notice-body")`: the AEAD key of the sealed notice."""
    return hkdf(require_bytes(workgroup_key, KEY_BYTES), P + NOTICE_INFO)


def _sha(value: str) -> str:
    if len(value) not in _SHA_LENGTHS or value.strip("0123456789abcdef"):
        fail("header_invalid")
    return value


def conflict_key(key: bytes, *, head_sha: str, tag: str) -> str:
    """The opaque key of the conflict of one head of a link under `k_conflict` (module docstring)."""
    return _mac(key, {"head": _sha(head_sha), "tag": tag})


def former_conflict_key(key: bytes, *, base_sha: str, head_sha: str, tag: str) -> str:
    """The key a runner before the rule "the head alone" gave the same conflict on the base tip `base_sha`. Never
    reported any more: a conflict the hub keeps as told under it is recognized (`agent_runner.github.watch`)."""
    return _mac(key, {"base": _sha(base_sha), "head": _sha(head_sha), "tag": tag})


def head_mac_key(workgroup_key: bytes) -> bytes:
    """`k_head = HKDF(WK_e, info=P || "pr-automerge-head")`: the HMAC key of `head_key`."""
    return hkdf(require_bytes(workgroup_key, KEY_BYTES), P + HEAD_INFO)


def facts_mac_key(workgroup_key: bytes) -> bytes:
    """`k_facts = HKDF(WK_e, info=P || "pr-automerge-facts")`: the HMAC key of `facts_key`."""
    return hkdf(require_bytes(workgroup_key, KEY_BYTES), P + FACTS_INFO)


def _mac(key: bytes, value: dict[str, Any]) -> str:
    mac = hmac.HMAC(require_bytes(key, KEY_BYTES), hashes.SHA256())
    mac.update(canonical(value))
    return b64u_encode(mac.finalize())


def head_key(key: bytes, *, head_sha: str, tag: str) -> str:
    """The opaque key of one head of a link under `k_head` (module docstring)."""
    return _mac(key, {"head": _sha(head_sha), "tag": tag})


def facts_key(key: bytes, *, facts: Mapping[str, Any], head_sha: str, tag: str) -> str:
    """The opaque key of the facts of one head of a link under `k_facts` (module docstring): flags, state words and
    counts only, as canonical JSON takes them; `head_at` is left out (`UNKEYED`)."""
    kept = {name: value for name, value in facts.items() if name not in UNKEYED}
    return _mac(key, {"facts": kept, "head": _sha(head_sha), "tag": tag})


def _aad(wg_id: str, epoch: int, tag: str, task_id: str) -> bytes:
    if not isinstance(epoch, int) or isinstance(epoch, bool) or epoch < 1:
        fail("header_invalid")
    parts = (fields.uuid(wg_id), str(epoch), tag, fields.uuid(task_id))
    return P + LABEL + "\x00".join(parts).encode("ascii")


def _body(actor: str | None, key: str, text: str) -> bytes:
    if actor is not None:
        fields.uuid(actor)
    if not isinstance(text, str) or not 1 <= len(text) <= TEXT_MAX or not isinstance(key, str):
        fail("header_invalid")
    # body JSON (UTF-8, the plaintext of ciphertexts, 04-crypto.md section 1): a notice names paths and branches that
    # may hold any character, and its text has line breaks - canonical JSON would refuse both
    body = body_json({"actor": actor, "key": key, "text": text})
    if len(body) > NOTICE_BYTES:
        fail("header_invalid")
    return body


def seal_notice(
    key: bytes,
    *,
    wg_id: str,
    epoch: int,
    tag: str,
    task_id: str,
    actor: str | None,
    conflict: str,
    text: str,
    nonce: bytes | None = None,
) -> str:
    """The b64u sealed notice (module docstring); `nonce` is fixed only by tests."""
    body = _body(actor, conflict, text)
    padded = body + bytes(NOTICE_BYTES - len(body))
    return b64u_encode(aead.seal_blob(require_bytes(key, KEY_BYTES), padded, _aad(wg_id, epoch, tag, task_id), nonce))


def open_notice(
    key: bytes, *, wg_id: str, epoch: int, tag: str, task_id: str, sealed: object
) -> tuple[str | None, str, str]:
    """`(actor, conflict_key, text)` of a sealed notice; every refusal as in the module docstring."""
    blob = b64u_decode(sealed, SEALED_BYTES)
    padded = aead.open_blob(require_bytes(key, KEY_BYTES), blob, _aad(wg_id, epoch, tag, task_id))
    text = padded.rstrip(b"\x00")
    found: dict[str, Any] = require_keys(parse_json(text), frozenset({"actor", "key", "text"}))
    actor, conflict, body = found["actor"], found["key"], found["text"]
    if not isinstance(conflict, str) or not isinstance(body, str) or (actor is not None and not isinstance(actor, str)):
        fail("header_invalid")
    if _body(actor, conflict, body) != text:
        fail("header_invalid")
    return actor, conflict, body
