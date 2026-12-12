"""The sealed fields of the central repository overview (ADR-1035 section 5, 04-crypto.md section 4.11c).

Every key derives from the workgroup key `WK_e` of the watched entry's workgroup:

- `k_rw = HKDF(WK_e, info=P || "repo-watch")`: the name of a watched repository, `canonical({"repo": "<owner>/<name>"})`
  padded with zero bytes to `WATCH_BYTES`, sealed `nonce(12) || AES-256-GCM(k_rw, padded, AAD)` with
  `AAD = P || "repo-watch\0" || org || "\0" || wg || "\0" || epoch || "\0" || watch_id`;
- `k_rp = HKDF(WK_e, info=P || "repo-pull")`: the body of a pull request (`PULL_KEYS`; body JSON, UTF-8, sorted keys,
  no whitespace; the title cut to `TITLE_MAX` characters), padded with zero bytes to the next multiple of `PULL_BLOCK`
  (at most `PULL_MAX`), sealed under `AAD = P || "repo-pull\0" || watch_id || "\0" || epoch || "\0" || tag`;
- `k_rt = HKDF(WK_e, info=P || "repo-pull-tag")`: the tag of a pull request,
  `b64u(HMAC-SHA256(k_rt, canonical({"number": n, "repo": "<owner>/<name>"})))` with the repository in lower case;
- `k_rf = HKDF(WK_e, info=P || "repo-pull-fp")`: `fp = b64u(HMAC-SHA256(k_rf, body))` over the unpadded body, so the hub
  sees whether a pull request changed without reading it.

`open_watch` and `open_pull` refuse a text of another form (`header_invalid`) and one that does not open
(`decrypt_failed`); `open_pull` also refuses a body whose recomputed tag is not the row's tag, so a hub can move a body
to no other pull request, repository entry or epoch.
"""

from __future__ import annotations

import json
import re
from typing import Any

from cryptography.hazmat.primitives import hashes, hmac

from agent_runner.crypto import aead, fields
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical, require_bytes, require_int
from agent_runner.crypto.errors import fail
from agent_runner.crypto.kdf import KEY_BYTES, hkdf

WATCH, PULL, TAG, FP = b"repo-watch", b"repo-pull", b"repo-pull-tag", b"repo-pull-fp"
WATCH_BYTES = 160
WATCH_SEALED_BYTES = aead.NONCE_BYTES + WATCH_BYTES + aead.TAG_BYTES
PULL_BLOCK = 256
PULL_MAX = 2048
TITLE_MAX = 300
MAX_EPOCH = 2**31 - 1
PULL_KEYS = frozenset({"author", "base", "head", "number", "repo", "title", "updated_at"})
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
_BRANCH_MAX = 255
_LOGIN_MAX = 64


def keys(workgroup_key: bytes) -> dict[str, bytes]:
    """The four keys of the overview under one workgroup epoch (module docstring)."""
    found = require_bytes(workgroup_key, KEY_BYTES)
    return {
        name: hkdf(found, P + label) for name, label in (("watch", WATCH), ("pull", PULL), ("tag", TAG), ("fp", FP))
    }


def repo_name(repo: object) -> str:
    """`<owner>/<name>` as GitHub allows it, else `header_invalid`."""
    if not isinstance(repo, str) or _REPO_RE.fullmatch(repo) is None:
        fail("header_invalid")
    return repo


def watch_aad(org: object, wg: object, epoch: object, watch_id: object) -> bytes:
    parts = (fields.uuid(org), fields.uuid(wg), str(require_int(epoch, 1, MAX_EPOCH)), fields.uuid(watch_id))
    return P + WATCH + b"\x00" + b"\x00".join(part.encode("ascii") for part in parts)


def seal_watch(
    key: bytes, *, org: str, wg: str, epoch: int, watch_id: str, repo: str, nonce: bytes | None = None
) -> str:
    """The b64u `sealed` name of a watched repository; `nonce` is fixed only by tests."""
    text = canonical({"repo": repo_name(repo)})
    padded = text + bytes(WATCH_BYTES - len(text))
    return b64u_encode(
        aead.seal_blob(require_bytes(key, KEY_BYTES), padded, watch_aad(org, wg, epoch, watch_id), nonce)
    )


def open_watch(key: bytes, *, org: str, wg: str, epoch: int, watch_id: str, sealed: object) -> str:
    """The repository of a sealed name (module docstring)."""
    blob = b64u_decode(sealed, WATCH_SEALED_BYTES)
    text = aead.open_blob(require_bytes(key, KEY_BYTES), blob, watch_aad(org, wg, epoch, watch_id)).rstrip(b"\x00")
    try:
        data = json.loads(text)
    except ValueError:
        fail("header_invalid")
    if not isinstance(data, dict) or set(data) != {"repo"} or canonical({"repo": repo_name(data["repo"])}) != text:
        fail("header_invalid")
    return str(data["repo"])


def tag(key: bytes, repo: str, number: int) -> str:
    """The tag of pull request `number` of `repo` (module docstring)."""
    mac = hmac.HMAC(require_bytes(key, KEY_BYTES), hashes.SHA256())
    mac.update(canonical({"number": require_int(number, 1), "repo": repo_name(repo).lower()}))
    return b64u_encode(mac.finalize())


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        fail("header_invalid")
    return value


def pull_body(body: dict[str, Any]) -> bytes:
    """The body JSON of a pull request (`PULL_KEYS`, the title cut to `TITLE_MAX` characters), checked."""
    if set(body) != PULL_KEYS:
        fail("header_invalid")
    title = body["title"] if isinstance(body["title"], str) else None
    found = {
        "author": _text(body["author"], _LOGIN_MAX),
        "base": _text(body["base"], _BRANCH_MAX),
        "head": _text(body["head"], _BRANCH_MAX),
        "number": require_int(body["number"], 1),
        "repo": repo_name(body["repo"]),
        "title": _text(None if title is None else title[:TITLE_MAX], TITLE_MAX),
        "updated_at": _text(body["updated_at"], 32),
    }
    text = json.dumps(found, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(text) > PULL_MAX:
        fail("size_exceeded")
    return text


def pull_aad(watch_id: object, epoch: object, pull_tag: object) -> bytes:
    parts = (fields.uuid(watch_id), str(require_int(epoch, 1, MAX_EPOCH)), fields.b64u_bytes(pull_tag, 32))
    return P + PULL + b"\x00" + b"\x00".join(part.encode("ascii") for part in parts)


def fingerprint(key: bytes, body: bytes) -> str:
    mac = hmac.HMAC(require_bytes(key, KEY_BYTES), hashes.SHA256())
    mac.update(body)
    return b64u_encode(mac.finalize())


def seal_pull(
    found: dict[str, bytes], *, watch_id: str, epoch: int, body: dict[str, Any], nonce: bytes | None = None
) -> tuple[str, str, str]:
    """`(tag, sealed, fp)` of a pull request's body under the keys of `keys` (module docstring)."""
    text = pull_body(body)
    pull_tag = tag(found["tag"], body["repo"], body["number"])
    size = -(-len(text) // PULL_BLOCK) * PULL_BLOCK
    padded = text + bytes(size - len(text))
    sealed = aead.seal_blob(require_bytes(found["pull"], KEY_BYTES), padded, pull_aad(watch_id, epoch, pull_tag), nonce)
    return pull_tag, b64u_encode(sealed), fingerprint(found["fp"], text)


def open_pull(found: dict[str, bytes], *, watch_id: str, epoch: int, pull_tag: str, sealed: object) -> dict[str, Any]:
    """The body of a sealed pull request whose recomputed tag is `pull_tag` (module docstring)."""
    if not isinstance(sealed, str):
        fail("header_invalid")
    blob = b64u_decode(sealed)
    if (len(blob) - aead.NONCE_BYTES - aead.TAG_BYTES) % PULL_BLOCK or len(blob) > PULL_MAX + 28:
        fail("header_invalid")
    padded = aead.open_blob(require_bytes(found["pull"], KEY_BYTES), blob, pull_aad(watch_id, epoch, pull_tag))
    text = padded.rstrip(b"\x00")
    try:
        data = json.loads(text.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        fail("header_invalid")
    if (
        not isinstance(data, dict)
        or pull_body(data) != text
        or tag(found["tag"], data["repo"], data["number"]) != pull_tag
    ):
        fail("header_invalid")
    return data
