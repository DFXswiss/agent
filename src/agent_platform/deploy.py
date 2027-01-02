"""Deploy targets of a workgroup and the one-step release request of DFXswiss/agent (ADR-849 section 4, ADR-1821): the
agent tool's twins of the web client's `web/src/core/deploy/targets.ts`, `deploy/mailbox.ts`, `deploy/sshsig.ts`,
`release/releaseText.ts` and the reads of `release/releaseApproval.ts`, through the hub routes of the deploy mailbox.

- `deploy targets --wg [--id]`: every deploy target of the workgroup (`GET /v1/workgroups/{wg}/deploy-targets`, page by
  page along `before`), or one (`GET /v1/deploy-targets/{id}`), each with its public keys, the three fingerprints a
  person compares with the gate's installer at the device, the reader's line for `reader.pub`, the people to ask, and
  its sealed record opened with the workgroup key: label, repository, target string and whether it is the release
  target. The reader's private key stays in the record and on this computer; no output carries it.
- `deploy target-add --wg --label --repository --target --device-sig --device-kem [--ask]... [--check]`: checks the
  draft as the web client does; `--check` answers the two device fingerprints and stores nothing and makes no reader
  key (compare them with the installer's output first); without it the reader's key pair is made here, the record is
  sealed under the workgroup key's newest epoch, signed by the actor, and stored
  (`POST /v1/workgroups/{wg}/deploy-targets`), and the stored target answers all three fingerprints and the reader
  line.
- `deploy target-retire --wg --id`: the target is read first (one of another workgroup is refused before anything is
  sent), then `POST /v1/deploy-targets/{id}/retire` (kept, never deleted, E-66).
- `deploy target-ask --wg --id [--ask]... | --nobody`: the people to ask, at the version read
  (`PUT /v1/deploy-targets/{id}/ask`; `version_conflict` when somebody changed them meanwhile).
- `deploy pending [--wg]`: the open requests of every target the user reads (ADR-849 section 7): each target's
  entries opened with its reader key and checked by `agent_runner.crypto.deploy.approval`, the copy of the hub's
  reference the approval page follows (the device's signature over the proposal, the gate's parser, expiry,
  supersession by a newer proposal or a deployed status), with label, repository, commit, expiry, the compare link and
  the signatures on the platform (distinct fingerprints that verify over the text; the signature of an agent's own key
  only for an agent with full access that the verified logs prove, `_agents`); and in `asked` the hub's list of
  the requests that wait for the person (`GET /v1/orgs/{org}/deploy-attention`), each with its approval page.
- `deploy sign <request ID> --key <file> [--wg]`: the same checks for that request and that the key has not signed it,
  then the full text, the compare link and a confirmation read from stdin (the text on stderr); then
  `ssh-keygen -Y sign -f <file> -n dfx-deploy-prd` on this computer, the signature verified again, sealed to the
  device and the reader (section 3.4) and stored with `POST /v1/deploy-targets/{id}/signatures`. The key never leaves
  this computer; the platform verifies Ed25519 keys itself, so only they are taken here (a passkey signs on the page).
- `release request --wg --pull`: the workgroup's release target, its newest proposal for the pull request (read from
  `GET /v1/deploy-targets/{id}/entries`, opened with the reader key, the device's Ed25519 SSHSIG checked in
  `dfx-deploy-proposal`, the text parsed strictly as `dfx-agent-release-v1`), and the hub's state of its approval
  request (`GET /v1/workgroups/{wg}/release-approvals`) as answered. Without a proposal for the pull request the answer
  says why (`reason`: `no_entries` - the mailbox holds no entry, the device never stored one; `no_proposal` - only
  statuses or proposals that do not open with the reader key or carry another device signature; `other_text` - the
  newest proposal is no release text, for example the post-merge `dfx-deploy-approval-v1`; `other_pull` - the newest
  release text names another pull request, `pull`), and `device` names how many entries were read, when the newest of
  them arrived and whether the read stopped before the newest entries (`cut`, then all three describe older entries).
  Giving an approval is not here: it is the person's gesture with their own passkey (ADR-849 section 5, ADR-1528
  section 3; `release keys` lists the keys).
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_platform import refusals
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import seal_epoch
from agent_platform.vault import Collection, _org_of, _writer_key
from agent_runner.crypto import fields, hpke, signed
from agent_runner.crypto.deploy import approval, gate
from agent_runner.crypto.deploy import mailbox as deploy_mailbox
from agent_runner.crypto.deploysig import sshsig as deploy_sshsig
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    body_json,
    canonical,
    format_time,
    parse_json,
    parse_time,
    require_bytes,
    require_int,
    require_keys,
)
from agent_runner.crypto.errors import CryptoError, fail
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.kdf import KEY_BYTES, SALT_BYTES, hkdf
from agent_runner.crypto.keys import ed25519_verify, x25519_private, x25519_private_raw, x25519_public_raw
from agent_runner.crypto.log.state import WG
from agent_runner.crypto.log.wraps import require_full_agent

# --- the sealed record of a target (04-crypto.md section 4.4b, `agent_hub.deploy.record`) ---

RECORD_VERSION = 1
RECORD_ALG = "A256GCM-HKDF"
RECORD_HEADER_KEYS = frozenset({"v", "alg", "id", "wg", "epoch", "author", "ts", "salt", "nonce"})
DEPLOY_TARGET = b"deploy-target"
LABEL_TARGET_SIG = b"deploy-target-sig\x00"
MAX_EPOCH = 2**31 - 1
MAX_CT_BYTES = 4096
BODY_KEYS = frozenset({"label", "repository", "environment", "branch", "target", "reader_sk"})
REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
TARGET_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}(/[a-z0-9@][a-z0-9.@-]{0,62}){1,3}")
MAX_LABEL = 100
ENVIRONMENT, BRANCH = "prd", "main"
RELEASE_REPOSITORY, RELEASE_TARGET = "DFXswiss/agent", "agent-core/agent-hub"
MAX_ASK = 20
PAGE = 50
MAX_PAGES = 10
DEVICE_LINE_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{68}")
KEY_LINE_RE = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]+={0,2})(?: [\x21-\x7e][\x20-\x7e]*)?")
ROW_KEYS = frozenset(
    {
        "id",
        "wg",
        "device_sig",
        "device_kem",
        "reader_kem",
        "ask",
        "version",
        "record",
        "created_by",
        "created_at",
        "updated_by",
        "updated_at",
        "retired_at",
    }
)


def _target_key(workgroup_key: bytes, salt: bytes) -> bytes:
    """`k_target = HKDF(WK_e, salt=header.salt, info=P||"deploy-target")`."""
    require_bytes(workgroup_key, KEY_BYTES)
    return hkdf(workgroup_key, P + DEPLOY_TARGET, salt=require_bytes(salt, SALT_BYTES))


def _check_record_header(value: object) -> dict[str, object]:
    header = fields.header_dict(value, RECORD_HEADER_KEYS)
    fields.literal(header["v"], RECORD_VERSION)
    fields.literal(header["alg"], RECORD_ALG)
    fields.uuid(header["id"])
    fields.uuid(header["wg"])
    require_int(header["epoch"], 1, MAX_EPOCH)
    fields.uuid(header["author"])
    fields.time(header["ts"])
    fields.b64u_bytes(header["salt"], SALT_BYTES)
    fields.b64u_bytes(header["nonce"], 12)
    return header


FORMAT = signed.Format(
    check_header=_check_record_header,
    derive_key=_target_key,
    sig_label=LABEL_TARGET_SIG,
    max_ct=lambda _header: MAX_CT_BYTES,
)


def is_release(repository: str, target: str) -> bool:
    """Whether a repository and gate target are the one target of the one-step release (ADR-1821)."""
    return (repository, target) == (RELEASE_REPOSITORY, RELEASE_TARGET)


def _valid_label(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= MAX_LABEL and value.isprintable()


def check_body(value: object) -> dict[str, object]:
    """The body of a target (`agent_hub.deploy.record.check_body`): `{label, repository, environment: "prd",
    branch: "main", target, reader_sk, release?}`; `release` only true and only for the release target."""
    if not isinstance(value, dict):
        fail("header_invalid")
    optional = {"release"} & set(value)
    data = require_keys({key: item for key, item in value.items() if key not in optional}, BODY_KEYS)
    if not _valid_label(data["label"]) or data["environment"] != ENVIRONMENT or data["branch"] != BRANCH:
        fail("header_invalid")
    for key, pattern in (("repository", REPOSITORY_RE), ("target", TARGET_RE)):
        item = data[key]
        if not isinstance(item, str) or pattern.fullmatch(item) is None:
            fail("header_invalid")
    if not isinstance(data["reader_sk"], str) or len(b64u_decode(data["reader_sk"])) != 32:
        fail("header_invalid")
    if optional and (value["release"] is not True or not is_release(str(data["repository"]), str(data["target"]))):
        fail("header_invalid")
    return dict(value)


# --- keys and fingerprints (ADR-849 section 3.1, `web/src/core/deploy/sshsig.ts`) ---

SSH_ED25519 = b"ssh-ed25519"


def _ssh_string(raw: bytes) -> bytes:
    return struct.pack(">I", len(raw)) + raw


def _std_b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _from_std_b64(text: str) -> bytes:
    """Strict, canonical standard base64 with padding; `header_invalid` otherwise."""
    if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", text) or len(text) % 4:
        fail("header_invalid")
    raw = base64.b64decode(text)
    if _std_b64(raw) != text:
        fail("header_invalid")
    return raw


def _read(buf: bytes, pos: int) -> tuple[bytes, int]:
    if pos + 4 > len(buf):
        fail("header_invalid")
    size = struct.unpack(">I", buf[pos : pos + 4])[0]
    end = pos + 4 + size
    if end > len(buf):
        fail("header_invalid")
    return buf[pos + 4 : end], end


def ed25519_key_blob(public_raw: bytes) -> bytes:
    if len(public_raw) != 32:
        fail("header_invalid")
    return _ssh_string(SSH_ED25519) + _ssh_string(public_raw)


def parse_ed25519_line(line: str) -> bytes:
    """The 32-byte key of one `ssh-ed25519 <base64>[ comment]` line (the device's signing key)."""
    match = KEY_LINE_RE.fullmatch(line)
    if match is None:
        fail("header_invalid")
    blob = _from_std_b64(match.group(1))
    kind, pos = _read(blob, 0)
    key, pos = _read(blob, pos)
    if kind != SSH_ED25519 or len(key) != 32 or pos != len(blob):
        fail("header_invalid")
    return key


def fingerprint(blob: bytes) -> str:
    """`SHA256:` and the standard base64 without padding of the SHA-256 of `blob`."""
    return "SHA256:" + _std_b64(hashlib.sha256(blob).digest()).rstrip("=")


def fingerprints(device_key: bytes, device_kem: bytes, reader_kem: bytes) -> dict[str, str]:
    """The three fingerprints of ADR-849 section 3.1, compared with the gate's installer at the device."""
    return {
        "device_sig": fingerprint(ed25519_key_blob(device_key)),
        "device_kem": fingerprint(device_kem),
        "reader": fingerprint(reader_kem),
    }


# --- the device's signatures (ADR-849 section 3.2, `agent_hub.deploy.sshsig`) ---

ARMOR_BEGIN, ARMOR_END = "-----BEGIN SSH SIGNATURE-----", "-----END SSH SIGNATURE-----"
MAX_SIGNATURE_BYTES = 16384
NS_PROPOSAL = "dfx-deploy-proposal"
HASHES = {"sha512": hashlib.sha512, "sha256": hashlib.sha256}


def _armored_blob(armored: str) -> bytes:
    if len(armored) > MAX_SIGNATURE_BYTES:
        fail("size_exceeded")
    lines = armored.strip("\n").split("\n")
    if len(lines) < 3 or lines[0] != ARMOR_BEGIN or lines[-1] != ARMOR_END:
        fail("header_invalid")
    return _from_std_b64("".join(lines[1:-1]))


def _ascii(raw: bytes) -> str:
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        text = None
    if text is None or not text.isprintable():
        fail("header_invalid")
    return text


def verify_device_signature(armored: str, message: bytes, namespace: str, device_key: bytes) -> None:
    """An SSHSIG made by exactly the device's Ed25519 key in exactly `namespace` over `message` (`sha512` or `sha256`);
    a malformed signature is `header_invalid`, every other mismatch `signature_invalid`."""
    blob = _armored_blob(armored)
    if blob[:6] != b"SSHSIG" or blob[6:10] != struct.pack(">I", 1):
        fail("header_invalid")
    key_blob, pos = _read(blob, 10)
    found_namespace, pos = _read(blob, pos)
    reserved, pos = _read(blob, pos)
    hash_alg, pos = _read(blob, pos)
    signature, pos = _read(blob, pos)
    if pos != len(blob) or reserved:
        fail("header_invalid")
    algorithm = _ascii(hash_alg)
    if algorithm not in HASHES:
        fail("header_invalid")
    if key_blob != ed25519_key_blob(device_key) or _ascii(found_namespace) != namespace:
        fail("signature_invalid")
    kind, pos = _read(signature, 0)
    raw, pos = _read(signature, pos)
    if kind != SSH_ED25519 or len(raw) != 64 or pos != len(signature):
        fail("signature_invalid")
    data = (
        b"SSHSIG"
        + _ssh_string(namespace.encode("ascii"))
        + _ssh_string(b"")
        + _ssh_string(hash_alg)
        + _ssh_string(HASHES[algorithm](message).digest())
    )
    ed25519_verify(device_key, raw, data)


# --- the mailbox (ADR-849 section 3.4, `agent_hub.deploy.mailbox`) ---

ENC_ALG = "HPKE-X25519-A256GCM"
ENTRY_HEADER_KEYS = frozenset({"v", "id", "target", "kind", "ts", "meta", "enc_alg"})
REQUEST_ID_RE = re.compile(r"[0-9a-f]{64}")
SECOND_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
MAX_PROPOSAL_TEXT = 1024
ENTRY_PAGES = 40


def _second_time(value: object) -> datetime:
    """A time `YYYY-MM-DDTHH:MM:SSZ` (the gate's form) as an aware UTC datetime, `header_invalid` otherwise."""
    moment = None
    if isinstance(value, str) and SECOND_TIME_RE.fullmatch(value):
        try:
            moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except ValueError:
            moment = None
    if moment is None:
        fail("header_invalid")
    return moment


def _is_gate_text(text: object, limit: int) -> bool:
    if not isinstance(text, str) or not text.endswith("\n") or len(text) > limit:
        return False
    return all(c == "\n" or " " <= c <= "~" for c in text)


def open_proposal(entry: object, target: str, reader: X25519PrivateKey) -> tuple[dict[str, object], str, str]:
    """A proposal entry of `target` as the hub checks it, opened with the reader key: `(meta, text, sig)`."""
    data = require_keys(entry, frozenset({"header", "boxes"}))
    header = fields.header_dict(data["header"], ENTRY_HEADER_KEYS)
    fields.literal(header["v"], 1)
    fields.literal(header["enc_alg"], ENC_ALG)
    fields.uuid(header["id"])
    fields.time(header["ts"])
    if header["kind"] != "proposal" or header["target"] != target:
        fail("header_invalid")
    meta = require_keys(header["meta"], frozenset({"not_after", "request"}))
    if not isinstance(meta["request"], str) or REQUEST_ID_RE.fullmatch(meta["request"]) is None:
        fail("header_invalid")
    _second_time(meta["not_after"])
    boxes = data["boxes"]
    if not isinstance(boxes, dict) or set(boxes) != {"reader"}:
        fail("header_invalid")
    info = P + b"deploy-entry\0" + b"reader\0" + canonical(header)
    opened = parse_json(hpke.open_(reader, info, b64u_decode(boxes["reader"])))
    body = require_keys(opened, frozenset({"sig", "text", "v"}))
    fields.literal(body["v"], 1)
    if not isinstance(body["sig"], str) or not _is_gate_text(body["text"], MAX_PROPOSAL_TEXT):
        fail("header_invalid")
    return meta, str(body["text"]), body["sig"]


# --- the release request (`dfx-agent-release-v1`, ADR-1821 section 3, `web/src/core/release/releaseText.ts`) ---

RELEASE_LINE = "dfx-agent-release-v1"
RELEASE_ORDER = (
    "repository",
    "environment",
    "target",
    "pull",
    "branch",
    "base",
    "head-branch",
    "head",
    "tree",
    "artifact",
    "issued",
    "not-after",
    "nonce",
)
RELEASE_FIXED = {
    "repository": RELEASE_REPOSITORY,
    "environment": ENVIRONMENT,
    "target": RELEASE_TARGET,
    "branch": BRANCH,
    "head-branch": "staging",
    "artifact": "source",
}
SHA_RE = re.compile(r"[0-9a-f]{40}")
PULL_RE = re.compile(r"[1-9][0-9]{0,9}")
NONCE_RE = re.compile(r"[0-9a-f]{32}")
MAX_VALIDITY = timedelta(hours=24)
MAX_SKEW = timedelta(minutes=5)


@dataclass(frozen=True)
class Release:
    request_id: str
    lines: list[list[str]]
    pull: int
    base: str
    head: str
    tree: str
    issued: datetime
    not_after: datetime


def parse_release(text: str) -> Release:
    """The release of exactly `text` as the gate takes it; `ValueError` with the refusal for anything else."""
    if len(text) > MAX_PROPOSAL_TEXT or not _is_gate_text(text, MAX_PROPOSAL_TEXT):
        raise ValueError("text")
    lines = text[:-1].split("\n")
    if len(lines) != len(RELEASE_ORDER) + 1 or lines[0] != RELEASE_LINE:
        raise ValueError("line")
    values: dict[str, str] = {}
    for line, name in zip(lines[1:], RELEASE_ORDER, strict=True):
        if not line.startswith(name + " "):
            raise ValueError("line")
        values[name] = line[len(name) + 1 :]
    if any(values[name] != value for name, value in RELEASE_FIXED.items()):
        raise ValueError("fixed_value")
    if not PULL_RE.fullmatch(values["pull"]) or int(values["pull"]) > 2_147_483_647:
        raise ValueError("pull")
    if not all(SHA_RE.fullmatch(values[name]) for name in ("base", "head", "tree")) or values["base"] == values["head"]:
        raise ValueError("sha")
    try:
        issued, not_after = _second_time(values["issued"]), _second_time(values["not-after"])
    except CryptoError:
        raise ValueError("time") from None
    if not_after < issued:
        raise ValueError("not_after_before_issued")
    if not_after - issued > MAX_VALIDITY:
        raise ValueError("too_long")
    if not NONCE_RE.fullmatch(values["nonce"]):
        raise ValueError("nonce")
    return Release(
        request_id=hashlib.sha256(text.encode("ascii")).hexdigest(),
        lines=[[name, values[name]] for name in RELEASE_ORDER],
        pull=int(values["pull"]),
        base=values["base"],
        head=values["head"],
        tree=values["tree"],
        issued=issued,
        not_after=not_after,
    )


# --- the hub's rows (the workgroup's organization and the record's author as the vault reads them) ---


def _valid_ask(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= MAX_ASK
        and all(is_uuid7(item) for item in value)
        and len(set(value)) == len(value)
    )


def _row(value: object, wg: str) -> dict[str, Any]:
    """The plaintext row of a target, checked strictly; `response_invalid` otherwise."""
    if not isinstance(value, dict) or set(value) != ROW_KEYS or value["wg"] != wg or not is_uuid7(value["id"]):
        raise unverified("response_invalid")
    sig = value["device_sig"]
    version = value["version"]
    if not isinstance(sig, str) or DEVICE_LINE_RE.fullmatch(sig) is None or not _valid_ask(value["ask"]):
        raise unverified("response_invalid")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise unverified("response_invalid")
    try:
        for name in ("created_at", "updated_at"):
            parse_time(value[name])
        if value["retired_at"] is not None:
            parse_time(value["retired_at"])
        device_key = parse_ed25519_line(sig)
        device_kem = b64u_decode(value["device_kem"], 32)
        reader_kem = b64u_decode(value["reader_kem"], 32)
    except CryptoError:
        raise unverified("response_invalid") from None
    if not (is_uuid7(value["created_by"]) and is_uuid7(value["updated_by"])):
        raise unverified("response_invalid")
    return {**value, "device_key": device_key, "device_kem_raw": device_kem, "reader_kem_raw": reader_kem}


@dataclass(frozen=True)
class Target:
    """One target, opened: the shown fields and, for a record that opened, the reader key (never shown)."""

    shown: dict[str, Any]
    reader: X25519PrivateKey | None
    device_key: bytes
    release: bool


def _open(account: Account, org: str, wg: str, value: object) -> Target:
    """A row with its record opened with the workgroup key (the author wrote to the workgroup at the record's epoch,
    the body has its exact form, the reader key belongs to `reader_kem`); a record that does not open is shown with
    the reason as `code`."""
    row = _row(value, wg)
    shown: dict[str, Any] = {
        "id": row["id"],
        "wg": wg,
        "device_sig": row["device_sig"],
        "device_kem": row["device_kem"],
        "reader_kem": row["reader_kem"],
        "reader_line": b64u_encode(row["reader_kem_raw"]),
        "fingerprints": fingerprints(row["device_key"], row["device_kem_raw"], row["reader_kem_raw"]),
        "ask": row["ask"],
        "version": row["version"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "retired_at": row["retired_at"],
    }
    try:
        record = row["record"]
        header = record.get("header") if isinstance(record, dict) else None
        if not isinstance(header, dict) or header.get("id") != row["id"] or header.get("wg") != wg:
            fail("header_invalid")
        epoch = header.get("epoch")
        if not isinstance(epoch, int) or isinstance(epoch, bool):
            fail("header_invalid")
        author = _writer_key(account.org_log(org), Collection(WG, wg, org), header.get("author"), epoch)
        if author is None:
            fail("author_not_writer")
        key = account.keys(org).get((WG, wg, epoch))
        if key is None:
            fail("epoch_stale")
        body = check_body(parse_json(signed.open_(FORMAT, key, record, author)))
        reader = x25519_private(b64u_decode(body["reader_sk"], 32))
        if x25519_public_raw(reader) != row["reader_kem_raw"]:
            fail("header_invalid")
    except CryptoError as error:
        return Target({**shown, "opened": False, "code": error.code}, None, row["device_key"], False)
    release = body.get("release") is True
    secret = {key: body[key] for key in ("label", "repository", "environment", "branch", "target")}
    return Target({**shown, **secret, "release": release, "opened": True}, reader, row["device_key"], release)


def _targets(account: Account, org: str, wg: str) -> list[Target]:
    """Every target of the workgroup, newest first, page by page along `before` (at most `MAX_PAGES` pages)."""
    return _target_pages(account, org, wg)[0]


def _target_pages(account: Account, org: str, wg: str) -> tuple[list[Target], bool]:
    """`_targets` and whether the hub held more targets than `MAX_PAGES` pages (the list was cut)."""
    found: list[Target] = []
    before: str | None = None
    for _ in range(MAX_PAGES):
        query = {"limit": str(PAGE), **({"before": before} if before is not None else {})}
        answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/deploy-targets?{urlencode(query)}")
        rows, more = answer.get("targets"), answer.get("more")
        if set(answer) != {"targets", "more"} or not isinstance(rows, list) or not isinstance(more, bool):
            raise unverified("response_invalid")
        found.extend(_open(account, org, wg, row) for row in rows)
        if not more or not rows:
            return found, False
        before = found[-1].shown["id"]
    return found, True


def _target(account: Account, org: str, wg: str, target: str) -> Target:
    """One target of `wg`; a target the hub keeps in another workgroup is `not_found` (`target`), before any write."""
    answer = account.call("GET", f"/v1/deploy-targets/{segment(target)}")
    if set(answer) != {"target"}:
        raise unverified("response_invalid")
    row = answer["target"]
    if isinstance(row, dict) and row.get("wg") != wg and is_uuid7(row.get("wg")):
        raise PlatformError("not_found", reason="target")
    opened = _open(account, org, wg, answer["target"])
    if opened.shown["id"] != target:
        raise unverified("response_invalid")
    return opened


# --- the commands' work ---


def deploy_targets(account: Account, wg: str, target: str | None = None) -> dict[str, Any]:
    """`deploy targets`: every target of the workgroup, or the one of `--id`."""
    org = _org_of(account, wg)
    if target is not None:
        return {"targets": [_target(account, org, wg, target).shown]}
    return {"targets": [item.shown for item in _targets(account, org, wg)]}


def _ask_list(values: list[str] | None) -> list[str]:
    ask = [uuid_argument(value) for value in values or []]
    if not _valid_ask(ask):
        raise PlatformError("invalid_argument", reason="ask")
    return ask


def target_add(account: Account, args: Any) -> dict[str, Any]:
    """`deploy target-add`: the draft checked as the web client checks it, the reader's key pair made here; with
    `--check` only the fingerprints, else the sealed record stored and the stored target answered."""
    wg = uuid_argument(args.wg)
    org = _org_of(account, wg)
    label, repository, gate_target = args.label, args.repository, args.target
    if not _valid_label(label) or REPOSITORY_RE.fullmatch(repository) is None:
        raise PlatformError("invalid_argument", reason="draft")
    if TARGET_RE.fullmatch(gate_target) is None:
        raise PlatformError("invalid_argument", reason="draft")
    ask = _ask_list(args.ask)
    try:
        device_key = parse_ed25519_line(args.device_sig.strip())
        device_kem = b64u_decode(args.device_kem.strip(), 32)
    except CryptoError:
        raise PlatformError("invalid_argument", reason="draft") from None
    if args.check:
        # no reader key yet: the stored target's own reader key and its fingerprint come with the stored target
        found = fingerprints(device_key, device_kem, bytes(32))
        return {
            "stored": False,
            "fingerprints": {"device_sig": found["device_sig"], "device_kem": found["device_kem"]},
            "reader": "made when the target is stored; its fingerprint and line come with the stored target",
        }
    reader = X25519PrivateKey.generate()
    reader_kem = x25519_public_raw(reader)
    epoch = seal_epoch(account.org_log(org).state, WG, wg)
    key = account.keys(org).get((WG, wg, epoch))
    if key is None:
        raise PlatformError("hub_refused", reason="epoch_stale")
    target = uuid7()
    body: dict[str, object] = {
        "branch": BRANCH,
        "environment": ENVIRONMENT,
        "label": label,
        "reader_sk": b64u_encode(x25519_private_raw(reader)),
        "repository": repository,
        "target": gate_target,
        **({"release": True} if is_release(repository, gate_target) else {}),
    }
    header = {
        "v": RECORD_VERSION,
        "alg": RECORD_ALG,
        "id": target,
        "wg": wg,
        "epoch": epoch,
        "author": account.actor,
        "ts": format_time(datetime.now(UTC)),
    }
    record = signed.seal(FORMAT, key, header, body_json(body), account.signer.sig)
    request = {
        "record": record,
        "device_sig": "ssh-ed25519 " + _std_b64(ed25519_key_blob(device_key)),
        "device_kem": b64u_encode(device_kem),
        "reader_kem": b64u_encode(reader_kem),
        "ask": ask,
    }
    answer = account.call("POST", f"/v1/workgroups/{segment(wg)}/deploy-targets", request)
    if answer != {"id": target}:
        raise unverified("response_invalid")
    stored = _target(account, org, wg, target)
    if not stored.shown["opened"]:
        raise unverified("response_invalid")
    return {"stored": True, "target": stored.shown}


def target_retire(account: Account, wg: str, target: str) -> dict[str, Any]:
    """`deploy target-retire`: the hub keeps it readable and takes no entry for it any more. The target is read first:
    one of another workgroup is refused before anything is sent."""
    org = _org_of(account, wg)
    _target(account, org, wg, target)
    answer = account.call("POST", f"/v1/deploy-targets/{segment(target)}/retire", {})
    if answer != {}:
        raise unverified("response_invalid")
    retired = _target(account, org, wg, target)
    if retired.shown["retired_at"] is None:
        raise unverified("response_invalid")
    return {"target": retired.shown}


def target_ask(account: Account, wg: str, target: str, ask: list[str]) -> dict[str, Any]:
    """`deploy target-ask`: the people to ask, at the version read (`version_conflict` after a change meanwhile)."""
    org = _org_of(account, wg)
    current = _target(account, org, wg, target)
    version = current.shown["version"]
    answer = account.call("PUT", f"/v1/deploy-targets/{segment(target)}/ask", {"ask": ask, "expected_version": version})
    found = answer.get("version")
    if set(answer) != {"version"} or not isinstance(found, int) or isinstance(found, bool) or found <= version:
        raise unverified("response_invalid")
    return {"target": _target(account, org, wg, target).shown}


def _entries(account: Account, target: str) -> tuple[list[tuple[int, object]], bool, str | None]:
    """Every entry of a target from the start, page by page while `more` (at most `ENTRY_PAGES` pages, then `cut`),
    and when the newest entry read arrived (`received` as the hub answered it; None without an entry)."""
    found: list[tuple[int, object]] = []
    received: str | None = None
    after = 0
    for _ in range(ENTRY_PAGES):
        answer = account.call("GET", f"/v1/deploy-targets/{segment(target)}/entries?after={after}&limit={PAGE}")
        items, more, last = answer.get("entries"), answer.get("more"), after
        if set(answer) != {"entries", "more", "next"} or not isinstance(items, list) or not isinstance(more, bool):
            raise unverified("response_invalid")
        for item in items:
            if not isinstance(item, dict) or set(item) != {"entry", "received", "seq"}:
                raise unverified("response_invalid")
            seq = item["seq"]
            if not isinstance(seq, int) or isinstance(seq, bool) or seq <= last:
                raise unverified("response_invalid")
            if not isinstance(item["received"], str):
                raise unverified("response_invalid")
            last = seq
            found.append((seq, item["entry"]))
            received = item["received"]
        if answer["next"] != last:
            raise unverified("response_invalid")
        after = last
        if not more:
            return found, False, received
    return found, True, received


def _release_of(seq: int, meta: dict[str, object], text: str, pull: int, now: datetime) -> dict[str, Any]:
    """The newest signed proposal as a release request of `pull` (`web/src/core/release/releaseApproval.ts`
    `findProposal`): another kind of text is `none` with the reason `other_text`, another pull request `none` with the
    reason `other_pull` and its number; a text the gate refuses, a `meta` that does not match it or an issue time ahead
    is `refused`; an expired request is still `found`, marked `expired`."""
    if not text.startswith(RELEASE_LINE + "\n"):
        return {"kind": "none", "reason": "other_text"}
    try:
        release = parse_release(text)
    except ValueError as refused:
        return {"kind": "refused", "reason": str(refused)}
    not_after = next(value for name, value in release.lines if name == "not-after")
    if release.request_id != meta["request"] or not_after != meta["not_after"]:
        return {"kind": "refused", "reason": "meta"}
    if release.pull != pull:
        return {"kind": "none", "reason": "other_pull", "pull": release.pull}
    if release.issued > now + MAX_SKEW:
        return {"kind": "refused", "reason": "issued_in_future"}
    return {
        "kind": "found",
        "seq": seq,
        "request_id": release.request_id,
        "lines": release.lines,
        "base": release.base,
        "head": release.head,
        "tree": release.tree,
        "expired": now > release.not_after,
    }


def _proposal(
    target: Target, reader: X25519PrivateKey, entries: list[tuple[int, object]], pull: int, now: datetime
) -> dict[str, Any]:
    """The newest proposal the device signed (an entry that does not open or verify is skipped), as a release
    request of `pull`: `found`, `none` or `refused`. Without such a proposal `none` says why: `no_entries` when the
    mailbox holds no entry at all, `no_proposal` otherwise."""
    if not entries:
        return {"kind": "none", "reason": "no_entries"}
    for seq, entry in reversed(entries):
        header = entry.get("header") if isinstance(entry, dict) else None
        if not isinstance(header, dict) or header.get("kind") != "proposal":
            continue
        try:
            meta, text, sig = open_proposal(entry, str(target.shown["id"]), reader)
            verify_device_signature(sig, text.encode("ascii"), NS_PROPOSAL, target.device_key)
        except CryptoError:
            continue
        return _release_of(seq, meta, text, pull, now)
    return {"kind": "none", "reason": "no_proposal"}


APPROVAL_STATES = frozenset({"open", "ordered", "void"})
FINGERPRINT_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
MS_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
REQUEST_KEYS = frozenset({"request_id", "pull", "approvals", "count", "state", "merge_request"})


def _is_count(value: object, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= 2**53 - 1


def _approval(value: object) -> dict[str, Any]:
    """One release approval request of the hub, checked as the web client's `approvalOf` checks it; the hub's state,
    count and reason as answered (a void request counts 0, the hub's rule)."""
    if not isinstance(value, dict) or not REQUEST_KEYS <= set(value) <= REQUEST_KEYS | {"reason", "github_approval"}:
        raise unverified("response_invalid")
    approvals, count, state = value["approvals"], value["count"], value["state"]
    if not isinstance(value["request_id"], str) or REQUEST_ID_RE.fullmatch(value["request_id"]) is None:
        raise unverified("response_invalid")
    if state not in APPROVAL_STATES or not isinstance(approvals, list) or not _is_count(value["pull"], 1):
        raise unverified("response_invalid")
    if not _is_count(count, 0) or count > len(approvals):
        raise unverified("response_invalid")
    for item in approvals:
        if not isinstance(item, dict) or set(item) != {"fingerprint", "person_id", "at"}:
            raise unverified("response_invalid")
        if not isinstance(item["fingerprint"], str) or FINGERPRINT_RE.fullmatch(item["fingerprint"]) is None:
            raise unverified("response_invalid")
        if not is_uuid7(item["person_id"]) or not isinstance(item["at"], str) or not MS_TIME_RE.fullmatch(item["at"]):
            raise unverified("response_invalid")
    if len({item["fingerprint"] for item in approvals}) != len(approvals):
        raise unverified("response_invalid")
    reason = value.get("reason")
    if reason is not None and (not isinstance(reason, str) or re.fullmatch(r"[a-z_]{1,40}", reason) is None):
        raise unverified("response_invalid")
    if value["merge_request"] is not None and not isinstance(value["merge_request"], dict):
        raise unverified("response_invalid")
    return {
        "request_id": value["request_id"],
        "state": state,
        "count": count,
        "reason": reason,
        "approvals": approvals,
        "merge_request": value["merge_request"],
    }


def release_approvals(account: Account, wg: str, pull: int) -> tuple[list[dict[str, Any]], str | None]:
    """The hub's release requests of `pull` in `wg`, newest first, and the ID of the production target an operator
    bound there (`GET .../release-approvals`), None when the hub names none (an older hub names none either)."""
    query = urlencode({"repo": RELEASE_REPOSITORY, "number": str(pull)}, quote_via=quote)
    answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/release-approvals?{query}")
    requests, target = answer.get("requests"), answer.get("target")
    if not {"requests"} <= set(answer) <= {"requests", "target", "canary"} or not isinstance(requests, list):
        raise unverified("response_invalid")
    if target is not None and not is_uuid7(target):
        raise unverified("response_invalid")
    found = [(item, _approval(item)) for item in requests]
    return [shown for item, shown in found if item["pull"] == pull], target


def release_request(account: Account, wg: str, pull: int, now: datetime | None = None) -> dict[str, Any]:
    """`release request`: the release target of the workgroup, its newest proposal for `pull` and the hub's state of
    that request (module docstring). Approving is the person's gesture with their passkey and is not offered."""
    org = _org_of(account, wg)
    candidates = [
        (item, item.reader)
        for item in _targets(account, org, wg)
        if item.release and item.reader is not None and item.shown["retired_at"] is None
    ]
    if not candidates:
        return {"target": None, "proposal": {"kind": "no_target"}, "approval": None, "device": None}
    target, reader = candidates[0]
    entries, cut, received = _entries(account, str(target.shown["id"]))
    # `cut`: the read stopped before the newest entries; `entries`, `last_received` and the reason describe older ones
    device = {"entries": len(entries), "last_received": received, "cut": cut}
    proposal = _proposal(target, reader, entries, pull, now or datetime.now(UTC))
    if cut:
        proposal = {**proposal, "cut": True}
    approval = None
    if proposal["kind"] == "found":
        listed, _bound = release_approvals(account, wg, pull)
        approval = next((item for item in listed if item["request_id"] == proposal["request_id"]), None)
    return {"target": target.shown["id"], "proposal": proposal, "approval": approval, "device": device}


# --- open requests and signing them (ADR-849 section 7, `agent_runner.crypto.deploy.approval`) ---

KEY_LIST_RE = re.compile(r"[0-9]+ (SHA256:[A-Za-z0-9+/]{43}) .*\(([A-Z0-9-]+)\)")
SUPPORTED_KEY_TYPES = frozenset({"ED25519"})
"""Key types whose signatures the platform verifies itself (`approval.verify_approval`); a passkey signs on the page."""
SIGN_TIMEOUT = 300
CONFIRM_WORDS = frozenset({"y", "yes", "j", "ja"})


@dataclass(frozen=True)
class Place:
    """A target with its workgroup and organization."""

    org: str
    wg: str
    target: Target
    reader: X25519PrivateKey


def _now() -> datetime:
    """Naive UTC, the form of `approval` and the gate's parser."""
    return datetime.now(UTC).replace(tzinfo=None)


def _readable_wgs(account: Account, wg: str | None) -> list[tuple[str, str]]:
    """`(org, wg)` of every workgroup the user reads, or of `wg` alone."""
    if wg is not None:
        return [(_org_of(account, wg), wg)]
    found: list[tuple[str, str]] = []
    for item in account.me().get("orgs", []):
        org = item.get("org_id") if isinstance(item, dict) else None
        if not is_uuid7(org):
            raise unverified("response_invalid")
        state = account.org_log(str(org)).state
        found.extend((str(org), wg_id) for wg_id in sorted(state.workgroups) if state.wg_access(account.user_id, wg_id))
    return found


def _places(account: Account, wg: str | None) -> tuple[list[Place], list[str], list[str]]:
    """Every target that is not retired and whose record opened, of every workgroup the user reads (or of `wg`), the
    workgroups whose list of targets was cut (more than `MAX_PAGES` pages), and the targets that are not retired but
    whose record did not open (their mapping is unknown, so they may hold any request)."""
    places: list[Place] = []
    cut: list[str] = []
    unreadable: list[str] = []
    for org, wg_id in _readable_wgs(account, wg):
        found, was_cut = _target_pages(account, org, wg_id)
        if was_cut:
            cut.append(wg_id)
        for item in found:
            if item.shown["retired_at"] is not None:
                continue
            if item.reader is None:
                unreadable.append(str(item.shown["id"]))
                continue
            places.append(Place(org, wg_id, item, item.reader))
    return places, cut, unreadable


def _reader_target(place: Place) -> approval.Target:
    shown = place.target.shown
    return approval.Target(
        id=str(shown["id"]),
        device_sig_raw=place.target.device_key,
        reader=place.reader,
        repository=str(shown["repository"]),
        environment=str(shown["environment"]),
        branch=str(shown["branch"]),
        target=str(shown["target"]),
        release=place.target.release,
    )


def _agents(account: Account, org: str) -> approval.Agents:
    """What this reader's own verified logs say of an Ed25519 key that signed in `org` (`approval.Agents`, ADR-5312
    section 9): the key of an agent counts only for an active agent with full access of its person that no verified
    log of the user revokes (`require_full_agent`). While a log of the user is missing - the hub did not answer, refused
    it or it did not verify - no key of an agent counts, because a revocation may stand in the log that was not read;
    the refusal then names the missing log (`log_unavailable`), never the agent (`agent_unproven`)."""
    state = account.org_log(org).state
    logs = account.all_user_logs()
    others = [] if logs is None else [log.state for log in logs if log.state.org != org]

    def standing(raw: bytes) -> bool | None:
        key = b64u_encode(raw)
        owners = [found for found in state.principals.values() if found.parent is not None and found.sig == key]
        if not owners:
            return None
        if logs is None:
            raise approval.Refused("log_unavailable")
        for found in owners:
            try:
                require_full_agent(state, org, str(found.parent), found.id, others)
            except CryptoError:
                continue
            return True
        return False

    return standing


def _mailbox(account: Account, place: Place) -> tuple[approval.Mailbox, bool]:
    entries, cut, _received = _entries(account, str(place.target.shown["id"]))
    items = [{"entry": entry, "seq": seq} for seq, entry in entries]
    return approval.read(items, _reader_target(place), _agents(account, place.org)), cut


def _request_view(place: Place, state: approval.RequestState) -> dict[str, Any]:
    request = state.request
    return {
        "wg": place.wg,
        "target": place.target.shown["id"],
        "label": place.target.shown["label"],
        "repository": request.repository,
        "request_id": request.request_id,
        "commit": request.commit,
        "base": request.base,
        "release": request.release,
        "issued": gate.format_second(request.issued),
        "not_after": gate.format_second(request.not_after),
        "signatures": len(state.fingerprints),
        "required": approval.REQUIRED,
        "fingerprints": list(state.fingerprints),
        "compare": approval.compare_url(request),
    }


def deploy_pending(account: Account, wg: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """`deploy pending`: the open requests of the targets the user reads (the newest proposal the reader accepted that
    is neither expired, superseded nor deployed), each with its signatures on the platform (distinct fingerprints that
    verify over the text, the page's count); a target whose entries were cut is named in `cut` and lists no request,
    because a newer proposal or a deployed status may lie past the cut. A release request (`dfx-agent-release-v1`) is
    left out: its approvals are counted by the hub (ADR-1821, `release request`), never here; an ordinary request of the
    release target is listed like any other. A workgroup whose list of targets was cut is named in `targets_cut`: a
    request of a target past the cut is not listed. A target that is not retired but whose record does not open is
    named in `unreadable` and lists no request: its mapping and reader key are unknown here."""
    moment = now or _now()
    requests: list[dict[str, Any]] = []
    cut: list[str] = []
    places, targets_cut, unreadable = _places(account, wg)
    for place in places:
        box, was_cut = _mailbox(account, place)
        if was_cut:
            cut.append(str(place.target.shown["id"]))
            continue
        requests.extend(
            _request_view(place, state) for state in approval.open_requests(box, moment) if not state.request.release
        )
    requests.sort(key=lambda item: (item["not_after"], item["request_id"]))
    listed = {(item["target"], item["request_id"]) for item in requests}
    asked = [{**item, "listed": (item["target"], item["request_id"]) in listed} for item in _attention(account, wg)]
    return {"requests": requests, "asked": asked, "cut": cut, "targets_cut": targets_cut, "unreadable": unreadable}


def _attention(account: Account, wg: str | None) -> list[dict[str, Any]]:
    """The hub's own list of the open requests that wait for the user, longest waiting first (`GET
    /v1/orgs/{org}/deploy-attention`, the web client's list; `web/src/core/deploy/attention.ts` is its twin): of every
    organization, or of the workgroup `wg` alone. An organization whose list cannot be read, or holds a row of another
    form, is named in `not_read`; the rows before it are kept."""
    orgs = [str(item["org_id"]) for item in account.me().get("orgs", [])] if wg is None else [_org_of(account, wg)]
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for org in orgs:
        try:
            for row in _attention_rows(account, org):
                if wg in (None, row["wg"]):
                    found.setdefault((row["target"], row["request_id"]), row)
        except PlatformError as error:
            refusals.not_read("deploy_attention", error, org_id=org)
    return list(found.values())


def _attention_rows(account: Account, org: str) -> Iterator[dict[str, Any]]:
    before: str | None = None
    passed: set[str] = set()
    while True:
        query = urlencode({"limit": PAGE, **({} if before is None else {"before": before})})
        page = account.call("GET", f"/v1/orgs/{segment(org)}/deploy-attention?{query}")
        items, following = page.get("items"), page.get("next_before")
        if not isinstance(items, list) or not (following is None or isinstance(following, str)):
            raise unverified("response_invalid")
        for item in items:
            yield _attention_row(account, item)
        if following is None:
            return
        if following in passed:  # a hub that never ends its list
            raise unverified("response_invalid")
        passed.add(following)
        before = following


def _attention_row(account: Account, item: object) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise unverified("response_invalid")
    target, request, wg = item.get("target"), item.get("request"), item.get("wg")
    known = is_uuid7(target) and is_uuid7(wg) and isinstance(request, str) and REQUEST_ID_RE.fullmatch(request)
    if not known or item.get("link") != f"/deploy/{target}/{request}":
        raise unverified("response_invalid")
    return {
        "wg": wg,
        "target": target,
        "request_id": request,
        "since": item.get("since"),
        "not_after": item.get("not_after"),
        "url": f"{account.origin}{item['link']}",
    }


def _refused(error: approval.Refused) -> PlatformError:
    fields_: dict[str, object] = {"reason": error.code}
    if error.detail:
        # the gate's fixed refusal texts (`agent_runner.crypto.deploy.gate`), never text of the request
        fields_["gate"] = error.detail
    return PlatformError("deploy_refused", **fields_)


def _find(
    account: Account, request_id: str, wg: str | None, now: datetime | None
) -> tuple[Place, approval.RequestState]:
    """The target whose mailbox holds the proposal of `request_id`; the reason of its proposal entry when the reader
    refused it, `not_found` when no target the user reads has it. A target whose entries were cut is never signed for
    (`mailbox_cut`): a newer proposal, a deployed status or this key's signature may lie past the cut. Nothing is
    signed when a workgroup's list of targets was cut (`targets_cut`), or when more than one target holds the request
    (`request_ambiguous`: the request ID names the text, not the target), or when another target of the same mapping
    has a cut mailbox (`mailbox_cut`: a second copy of the text may lie past that cut), or when a target that is not
    retired has a record that does not open (`target_unreadable`: its mailbox cannot be read, so it may hold the
    request). `_recheck` runs this scan again, so the same rules hold after the confirmation and after signing. Without
    `now` the request is checked at a time taken after the last mailbox is read, so a slow scan of any target never
    checks it at a time before the scan ended."""
    places, targets_cut, unreadable = _places(account, wg)
    if targets_cut:
        raise PlatformError("deploy_refused", reason="targets_cut")
    if unreadable:
        raise PlatformError("deploy_refused", reason="target_unreadable")
    matches, cut, refusal = _scan(account, places, request_id, now)
    if len(matches) > 1:
        raise PlatformError("deploy_refused", reason="request_ambiguous")
    if matches:
        place, box, was_cut = matches[0]
        # the time after the whole scan: a later target's mailbox read may have passed the request's `not-after`
        state = approval.state_of(box, request_id, now or _now())
        if state.request.release:
            # a release is approved with a passkey on the pull request page and counted by the hub
            # (ADR-1821 sections 4 and 5); a signature stored here would never count
            raise PlatformError("deploy_refused", reason="release_request")
        if was_cut or any(_same_mapping(other, state.request) for other in cut):
            raise PlatformError("deploy_refused", reason="mailbox_cut")
        return place, state
    if refusal is not None:
        raise _refused(refusal)
    if cut:
        raise PlatformError("deploy_refused", reason="mailbox_cut")
    raise PlatformError("not_found", reason="request")


def _scan(
    account: Account, places: list[Place], request_id: str, now: datetime | None
) -> tuple[list[tuple[Place, approval.Mailbox, bool]], list[Place], approval.Refused | None]:
    """Every mailbox of `places` read once: the targets that hold the request with their mailbox and whether it was
    cut, the targets whose mailbox was cut, and the reader's refusal of a proposal entry of the request."""
    matches: list[tuple[Place, approval.Mailbox, bool]] = []
    cut: list[Place] = []
    refusal: approval.Refused | None = None
    for place in places:
        box, was_cut = _mailbox(account, place)
        if was_cut:
            cut.append(place)
        try:
            approval.state_of(box, request_id, now or _now())
        except approval.Refused as error:
            if error.code != "request_unknown":
                refusal = error
        else:
            matches.append((place, box, was_cut))
    return matches, cut, refusal


def _same_mapping(place: Place, request: gate.Request) -> bool:
    """Whether the target's repository, environment, branch and gate target are the request's."""
    shown = place.target.shown
    mapping = (shown["repository"], shown["environment"], shown["branch"], shown["target"])
    return mapping == (request.repository, request.environment, request.branch, request.target)


def _recheck(
    account: Account, place: Place, request_id: str, fingerprint: str, *, wg: str | None, now: datetime | None
) -> approval.RequestState:
    """The target and the request read again at `now` and checked as before signing: the target not retired, the
    whole scan of `_find` again (`targets_cut`, `request_ambiguous`, a cut mailbox of the same mapping) with the same
    target as its answer, the request still open and not signed by this key meanwhile; `deploy_refused` otherwise."""
    if _target(account, place.org, place.wg, str(place.target.shown["id"])).shown["retired_at"] is not None:
        raise PlatformError("deploy_refused", reason="target_retired")
    found, state = _find(account, request_id, wg, now)
    if found.target.shown["id"] != place.target.shown["id"]:
        raise PlatformError("deploy_refused", reason="request_ambiguous")
    try:
        approval.check_signable(state, fingerprint)
    except approval.Refused as error:
        raise _refused(error) from None
    return state


def _keygen() -> str:
    found = shutil.which("ssh-keygen")
    if found is None:
        raise PlatformError("signing_failed", reason="ssh_keygen_missing")
    return found


def key_fingerprint(key: str) -> tuple[str, str]:
    """`(fingerprint, type)` of the key file as `ssh-keygen -l` prints them; the private key is not read."""
    try:
        done = subprocess.run(
            [_keygen(), "-l", "-E", "sha256", "-f", key], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError):
        raise PlatformError("signing_failed", reason="key_unreadable") from None
    match = KEY_LIST_RE.fullmatch(done.stdout.strip()) if done.returncode == 0 else None
    if match is None:
        raise PlatformError("signing_failed", reason="key_unreadable")
    return match.group(1), match.group(2)


def sign_text(key: str, text: str) -> str:
    """`ssh-keygen -Y sign -f <key> -n dfx-deploy-prd` over exactly `text`; the armored signature. The text is written
    to a private temporary directory, so the terminal stays free for a passphrase; the key stays on this computer."""
    with tempfile.TemporaryDirectory(prefix="agent-deploy-") as folder:
        path = os.path.join(folder, "request.txt")
        with open(path, "w", encoding="ascii", newline="") as handle:
            handle.write(text)
        try:
            done = subprocess.run(
                [_keygen(), "-Y", "sign", "-f", key, "-n", deploy_sshsig.NS_PRD, path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=SIGN_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise PlatformError("signing_failed", reason="ssh_keygen") from None
        if done.returncode != 0 or not os.path.exists(path + ".sig"):
            raise PlatformError("signing_failed", reason="ssh_keygen")
        with open(path + ".sig", encoding="ascii") as handle:
            return handle.read()


def terminal(context: Context) -> bool:
    """Whether a person answers: the confirmation is read only from a terminal, never from a pipe of a session or a
    script (ADR-849: sessions and automation never sign)."""
    isatty = getattr(context.stdin, "isatty", None)
    return bool(isatty is not None and isatty())


def _confirm(context: Context, place: Place, state: approval.RequestState, fingerprint: str) -> bool:
    """Show the full request text, the compare link and the count on stderr and read the answer from stdin."""
    request = state.request
    shown = [
        "agent-platform: PRODUCTION deploy request of the target "
        f"{place.target.shown['label']} ({place.target.shown['id']})",
        f"request {request.request_id}",
        "",
        *request.text.rstrip("\n").split("\n"),
        "",
        f"compare {approval.compare_url(request)}",
        f"signatures on the platform: {len(state.fingerprints)} of {approval.REQUIRED}",
        f"sign with {fingerprint} in the namespace {deploy_sshsig.NS_PRD}? Type yes to sign: ",
    ]
    if not terminal(context):
        raise PlatformError("deploy_refused", reason="no_terminal")
    print("\n".join(shown), end="", file=sys.stderr, flush=True)
    answer = context.stdin.readline(64)
    return answer.strip().lower() in CONFIRM_WORDS


def deploy_sign(
    account: Account, context: Context, request_id: str, key: str, *, wg: str | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """`deploy sign`: the checks of the approval page, the text and the compare link, the person's confirmation, the
    local `ssh-keygen` signature checked again, sealed to the device and the reader (ADR-849 section 3.4) and stored
    with `POST /v1/deploy-targets/{id}/signatures`. Only the signature leaves this computer. The store is a step of the
    person (ADR-1750): a `403 confirmation_required` is confirmed with the passkey in the web client, and
    `AgentClient.call` then sends the same sealed entry once more."""
    if REQUEST_ID_RE.fullmatch(request_id) is None:
        raise PlatformError("invalid_argument", reason="request")
    # the request first: a release request is refused before `ssh-keygen` reads the key
    place, state = _find(account, request_id, wg, now)
    fingerprint, key_type = key_fingerprint(key)
    if key_type not in SUPPORTED_KEY_TYPES:
        raise PlatformError("deploy_refused", reason="key_type_unsupported")
    try:
        approval.check_signable(state, fingerprint)
    except approval.Refused as error:
        raise _refused(error) from None
    if not _confirm(context, place, state, fingerprint):
        raise PlatformError("deploy_refused", reason="not_confirmed")
    # the confirmation and ssh-keygen may take minutes: read the mailbox again before signing and before storing
    state = _recheck(account, place, request_id, fingerprint, wg=wg, now=now)
    armored = sign_text(key, state.request.text)
    try:
        if approval.verify_approval(armored, state.request.text) != fingerprint:
            raise approval.Refused("signature_invalid")
    except approval.Refused as error:
        raise _refused(error) from None
    state = _recheck(account, place, request_id, fingerprint, wg=wg, now=now)
    shown = place.target.shown
    header = {
        "enc_alg": deploy_mailbox.ENC_ALG,
        "id": uuid7(),
        "kind": "signature",
        "meta": {"fingerprint": fingerprint, "request": request_id},
        "target": shown["id"],
        "ts": format_time(datetime.now(UTC)),
        "v": deploy_mailbox.VERSION,
    }
    recipients = {"device": b64u_decode(shown["device_kem"], 32), "reader": b64u_decode(shown["reader_kem"], 32)}
    entry = deploy_mailbox.seal_entry(header, {"sig": armored, "v": deploy_mailbox.VERSION}, recipients)
    answer = account.call("POST", f"/v1/deploy-targets/{segment(str(shown['id']))}/signatures", entry)
    seq = answer.get("seq")
    if set(answer) != {"seq"} or not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise unverified("response_invalid")
    counted = len(state.fingerprints) + 1
    return {
        "stored": True,
        "seq": seq,
        "target": shown["id"],
        "request_id": request_id,
        "fingerprint": fingerprint,
        "signatures": counted,
        "required": approval.REQUIRED,
        "compare": approval.compare_url(state.request),
    }


# --- commands ---


def _deploy_pending(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return deploy_pending(account, None if args.wg is None else uuid_argument(args.wg))


def _deploy_sign(account: Account, args: Any, context: Context) -> dict[str, Any]:
    wg = None if args.wg is None else uuid_argument(args.wg)
    return deploy_sign(account, context, args.request_id, args.key, wg=wg)


def _deploy_targets(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return deploy_targets(account, uuid_argument(args.wg), None if args.id is None else uuid_argument(args.id))


def _target_add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return target_add(account, args)


def _target_retire(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return target_retire(account, uuid_argument(args.wg), uuid_argument(args.id))


def _target_ask(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.nobody and args.ask:
        raise PlatformError("invalid_argument", reason="ask")
    if not args.nobody and not args.ask:
        raise PlatformError("invalid_argument", reason="ask")
    return target_ask(account, uuid_argument(args.wg), uuid_argument(args.id), _ask_list(args.ask))


def _release_request(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.pull < 1:
        raise PlatformError("invalid_argument", reason="pull")
    return release_request(account, uuid_argument(args.wg), args.pull)


def register(tree: Tree) -> None:
    group = tree.group("deploy", "deploy targets of a workgroup (ADR-849)")
    sub = tree.command(
        group,
        "targets",
        _deploy_targets,
        "the deploy targets of a workgroup with their fingerprints, reader line and people to ask (records opened"
        " with the workgroup key)",
        example="agent-platform deploy targets --wg=<wg>",
        words="deploy ziel ziele produktion fingerprint reader gate empfangendes gerät targets",
    )
    sub.add_argument("--wg", required=True, help="the workgroup")
    sub.add_argument("--id", help="only this target")
    sub = tree.command(
        group,
        "target-add",
        _target_add,
        "a new deploy target from the gate installer's lines; --check shows the two device fingerprints first and"
        " stores nothing; the stored target shows all three, the reader's made when it is stored",
        writes=True,
        example="agent-platform deploy target-add --wg=<wg> --label=<label> --repository=<owner/name>"
        ' --target=<gate target> --device-sig="<ssh-ed25519 line>" --device-kem=<b64u> --check',
        words="deploy ziel anlegen neu target add create gate installer fingerprint",
        then="agent-platform deploy targets --wg=<wg>",
    )
    sub.add_argument("--wg", required=True, help="the workgroup")
    sub.add_argument("--label", required=True, help="a name for the target (printable, at most 100 characters)")
    sub.add_argument("--repository", required=True, help="owner/name of the repository")
    sub.add_argument("--target", required=True, help="the gate's target string, for example agent-core/agent-hub")
    sub.add_argument("--device-sig", required=True, help="the device's ssh-ed25519 line as the installer printed it")
    sub.add_argument("--device-kem", required=True, help="the device's X25519 receive key (b64u)")
    sub.add_argument("--ask", action="append", help="a person to ask (repeatable, at most 20)")
    sub.add_argument(
        "--check", action="store_true", help="only show the two device fingerprints; store nothing, make no reader key"
    )
    sub = tree.command(
        group,
        "target-retire",
        _target_retire,
        "retire a deploy target (kept readable, takes no entry any more)",
        writes=True,
        example="agent-platform deploy target-retire --wg=<wg> --id=<target>",
        words="deploy ziel stilllegen außer betrieb retire target",
    )
    sub.add_argument("--wg", required=True, help="the workgroup")
    sub.add_argument("--id", required=True, help="the target")
    sub = tree.command(
        group,
        "target-ask",
        _target_ask,
        "the people a deploy target asks (replaces them at the version read)",
        writes=True,
        example="agent-platform deploy target-ask --wg=<wg> --id=<target> --ask=<person>",
        words="deploy ziel personen fragen ask people target",
    )
    sub.add_argument("--wg", required=True, help="the workgroup")
    sub.add_argument("--id", required=True, help="the target")
    sub.add_argument("--ask", action="append", help="a person to ask (repeatable, at most 20)")
    sub.add_argument("--nobody", action="store_true", help="ask nobody")
    sub = tree.command(
        group,
        "pending",
        _deploy_pending,
        "the open production deploy requests of the targets you read: target, repository, commit, expiry and the"
        " signatures on the platform",
        example="agent-platform deploy pending [--wg=<wg>]",
        words="deploy freigabe offen antrag produktion signieren pending open requests approvals",
        then="agent-platform deploy sign <request_id> --key=<private key file>",
    )
    sub.add_argument("--wg", help="only the targets of this workgroup")
    sub = tree.command(
        group,
        "sign",
        _deploy_sign,
        "sign a production deploy request with your SSH key after the approval page's checks and your confirmation"
        " (ssh-keygen -Y sign on this computer; only the sealed signature is stored)",
        writes=True,
        example="agent-platform deploy sign <request_id> --key=<private key file> [--wg=<wg>]",
        words="deploy freigeben signieren unterschreiben ssh schlüssel produktion approve sign request",
        then="agent-platform deploy pending",
    )
    sub.add_argument("request_id", help="the request ID (64 lower-case hex) from `deploy pending`")
    sub.add_argument("--key", required=True, help="your Ed25519 private key file (or its .pub with an agent)")
    sub.add_argument("--wg", help="look only in the targets of this workgroup")
    group = tree.group("release", "the one-step production release of DFXswiss/agent (ADR-1821)")
    sub = tree.command(
        group,
        "request",
        _release_request,
        "the release request the device proposed for a pull request, checked as the gate checks it, and the hub's"
        " state of its approvals (you approve with your passkey in the web client)",
        example="agent-platform release request --wg <wg_id> --pull <n>",
        words="freigabe release antrag produktion approvals status staging main request",
    )
    sub.add_argument("--wg", required=True, help="the workgroup with the release target")
    sub.add_argument("--pull", required=True, type=int, help="the number of the release pull request")
