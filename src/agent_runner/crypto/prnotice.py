"""The conflict key and the sealed conflict notice of a pull-request link (04-crypto.md section 4.11b, ADR-608).

The hub keeps the merge state of every linked pull request (`agent_hub.contexts.watch`) without learning the pull
request, its base or its head, and a conflict notice for a task whose session is not live goes through the hub to the
device that runs the task's next session. Each uses its own key of the workgroup epoch of the link (one key per
purpose, as the tag and the body of a link in section 4.11a):

- `k_conflict = HKDF(ikm=WK_e, info=P || "pr-notice-key")` and `k_notice = HKDF(ikm=WK_e, info=P || "pr-notice-body")`;
- `conflict_key = b64u(HMAC-SHA256(k_conflict, canonical({"base": base_sha, "head": head_sha, "tag": tag})))`: equal
  keys are the same conflict state of the same link (a new base tip or a new head is a new key), and the hub cannot
  tell which commits a key names;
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

The auto-fix of a conflict (ADR-1088 section 5) adds two more, each under its own key of the workgroup epoch:

- `k_fix_head = HKDF(ikm=WK_e, info=P || "pr-fix-head")`, `fix_head_key = b64u(HMAC-SHA256(k_fix_head,
  canonical({"head": head_sha, "tag": tag})))`: the hub tells "same head, other base" from "other head" without
  learning either (`fix_head_key`);
- `k_fix_step = HKDF(ikm=WK_e, info=P || "pr-fix-step")`, `sealed_step = b64u(nonce(12) || AES-256-GCM(k_fix_step,
  pad(canonical({"owner": owner, "reason": reason, "url": url})), AAD))`, padded with zero bytes to `STEP_BYTES`, with
  `AAD = P || "pr-fix-step\\0" || wg_id || "\\0" || epoch || "\\0" || tag || "\\0" || task_id`: the step that unblocks a
  branch the task cannot write (for a fork without the platform's GitHub App: its install link and the fork's owner),
  which the hub keeps and a person's client opens (`seal_step`, `open_step`).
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
FIX_HEAD_INFO = b"pr-fix-head"
FIX_STEP_INFO = b"pr-fix-step"
LABEL = b"pr-notice\x00"
STEP_LABEL = b"pr-fix-step\x00"
STEP_BYTES = 1024
"""The padded plaintext of a sealed step (its length tells nothing about the step)."""
STEP_SEALED_BYTES = aead.NONCE_BYTES + STEP_BYTES + aead.TAG_BYTES
STEP_REASONS = frozenset({"fork_unwritable", "branch_protected", "repo_not_allowed", "identity", "not_connected"})
"""The reasons a branch is not writable (`enums/auto-fix-reasons.json` of the facts, ADR-1088 section 5)."""
NOTICE_BYTES = 16384
"""The padded plaintext of a sealed notice."""
SEALED_BYTES = aead.NONCE_BYTES + NOTICE_BYTES + aead.TAG_BYTES
TEXT_MAX = 12000
"""The longest notice text (characters). The keeper's notice names at most 50 paths, but a path may be long and the
migration note is added: a text that does not fit (this or the padded body) is sealed in its short form, without its
file list and notes (`agent_runner.github.watch._seal`)."""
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


def conflict_key(key: bytes, *, base_sha: str, head_sha: str, tag: str) -> str:
    """The opaque key of one conflict state of a link under `k_conflict` (module docstring)."""
    mac = hmac.HMAC(require_bytes(key, KEY_BYTES), hashes.SHA256())
    mac.update(canonical({"base": _sha(base_sha), "head": _sha(head_sha), "tag": tag}))
    return b64u_encode(mac.finalize())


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


def fix_head_mac_key(workgroup_key: bytes) -> bytes:
    """`k_fix_head = HKDF(WK_e, info=P || "pr-fix-head")`: the HMAC key of `fix_head_key` (ADR-1088)."""
    return hkdf(require_bytes(workgroup_key, KEY_BYTES), P + FIX_HEAD_INFO)


def fix_head_key(key: bytes, *, head_sha: str, tag: str) -> str:
    """The opaque key of one head of a link under `k_fix_head` (module docstring)."""
    return _mac(key, {"head": _sha(head_sha), "tag": tag})


def fix_step_key(workgroup_key: bytes) -> bytes:
    """`k_fix_step = HKDF(WK_e, info=P || "pr-fix-step")`: the AEAD key of a sealed step (ADR-1088)."""
    return hkdf(require_bytes(workgroup_key, KEY_BYTES), P + FIX_STEP_INFO)


def _step_body(reason: str, url: str, owner: str) -> bytes:
    if reason not in STEP_REASONS or not all(isinstance(value, str) for value in (url, owner)):
        fail("header_invalid")
    body = canonical({"owner": owner, "reason": reason, "url": url})
    if len(body) > STEP_BYTES:
        fail("header_invalid")
    return body


def seal_step(
    key: bytes,
    *,
    wg_id: str,
    epoch: int,
    tag: str,
    task_id: str,
    reason: str,
    url: str,
    owner: str,
    nonce: bytes | None = None,
) -> str:
    """The b64u sealed step (module docstring); `nonce` is fixed only by tests."""
    body = _step_body(reason, url, owner)
    padded = body + bytes(STEP_BYTES - len(body))
    aad = _aad(wg_id, epoch, tag, task_id, STEP_LABEL)
    return b64u_encode(aead.seal_blob(require_bytes(key, KEY_BYTES), padded, aad, nonce))


def open_step(key: bytes, *, wg_id: str, epoch: int, tag: str, task_id: str, sealed: object) -> dict[str, str]:
    """`{owner, reason, url}` of a sealed step; refused as `open_notice` refuses a notice."""
    blob = b64u_decode(sealed, STEP_SEALED_BYTES)
    padded = aead.open_blob(require_bytes(key, KEY_BYTES), blob, _aad(wg_id, epoch, tag, task_id, STEP_LABEL))
    text = padded.rstrip(b"\x00")
    found: dict[str, Any] = require_keys(parse_json(text), frozenset({"owner", "reason", "url"}))
    if _step_body(found["reason"], found["url"], found["owner"]) != text:
        fail("header_invalid")
    return {"owner": found["owner"], "reason": found["reason"], "url": found["url"]}


def _aad(wg_id: str, epoch: int, tag: str, task_id: str, label: bytes = LABEL) -> bytes:
    if not isinstance(epoch, int) or isinstance(epoch, bool) or epoch < 1:
        fail("header_invalid")
    parts = (fields.uuid(wg_id), str(epoch), tag, fields.uuid(task_id))
    return P + label + "\x00".join(parts).encode("ascii")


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
