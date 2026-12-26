"""Copied from src/agent_hub/deploy/mailbox.py.

The sealed mailbox of a deploy target (ADR-849 section 3), reference functions.

An entry is `{"header": {...}, "boxes": {<recipient>: b64u(enc || ct)}}`. Each box is the HPKE single-shot seal of
04-crypto.md section 1 of the body JSON to the recipient's X25519 key with
`info = P || "deploy-entry\\0" || <recipient> || "\\0" || canonical(header)` and empty AAD. Entries carry no envelope
signature: the body holds the signature a reader relies on (ADR-849 section 3.4).

`check_entry` is what the hub checks (it opens nothing); `seal_entry` and `open_entry` are what the device, the web
client and the agent tool do. `device_request_text` and `verify_device_request` are the device authentication of
section 3.6 without the clock and the nonce store, which the hub's route holds.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import fields, hpke
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, body_json, canonical, parse_json, require_keys
from agent_runner.crypto.errors import fail

VERSION = 1
ENC_ALG = "HPKE-X25519-A256GCM"
LABEL_ENTRY = b"deploy-entry\0"
HEADER_KEYS = frozenset({"v", "id", "target", "kind", "ts", "meta", "enc_alg"})
ENTRY_KEYS = frozenset({"header", "boxes"})
META_KEYS = {
    "proposal": frozenset({"request", "not_after"}),
    "signature": frozenset({"request", "fingerprint"}),
    "status": frozenset({"deployed"}),
}
RECIPIENTS = {
    "proposal": frozenset({"reader"}),
    "signature": frozenset({"device", "reader"}),
    "status": frozenset({"reader"}),
}
BODY_KEYS = {
    "proposal": frozenset({"v", "text", "sig"}),
    "signature": frozenset({"v", "sig"}),
    "status": frozenset({"v", "text", "sig"}),
}
NAMESPACES = {"proposal": sshsig.NS_PROPOSAL, "signature": sshsig.NS_PRD, "status": sshsig.NS_STATUS}
MAX_TEXT = {"proposal": 1024, "status": 16384}
MAX_BODY_BYTES = 65536
"""A request body of the device API (`size_exceeded`, 413)."""
MAX_VALIDITY = timedelta(hours=24)
MAX_SKEW = timedelta(minutes=5)
MIN_BOX_BYTES = hpke.ENC_BYTES + 16

REQUEST_ID_RE = re.compile(r"[0-9a-f]{64}")
FINGERPRINT_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
SECOND_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
NONCE_RE = re.compile(r"[0-9a-f]{32}")
PATH_RE = re.compile(r"/[\x21-\x7e]*")
METHODS = frozenset({"GET", "POST", "PUT"})
HUB_REQUEST_VERSION = "dfx-deploy-hub-request-v1"


def request_id(text: str) -> str:
    """The request ID of a request text: the lower-case hex SHA-256 of its bytes, as the gate computes it."""
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def parse_second_time(value: object) -> datetime:
    """A time `YYYY-MM-DDTHH:MM:SSZ` (the gate's form) as a naive UTC datetime, `header_invalid` otherwise."""
    if not isinstance(value, str) or not SECOND_TIME_RE.fullmatch(value):
        fail("header_invalid")
    moment: datetime | None
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        moment = None
    if moment is None:
        fail("header_invalid")
    return moment


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _check_meta(kind: str, meta: object) -> dict[str, object]:
    data = require_keys(meta, META_KEYS[kind])
    if kind in ("proposal", "signature") and not _matches(REQUEST_ID_RE, data["request"]):
        fail("header_invalid")
    if kind == "proposal":
        parse_second_time(data["not_after"])
    if kind == "signature" and not _matches(FINGERPRINT_RE, data["fingerprint"]):
        fail("header_invalid")
    if kind == "status" and data["deployed"] != "" and not _matches(REQUEST_ID_RE, data["deployed"]):
        fail("header_invalid")
    return data


def check_header(value: object) -> dict[str, object]:
    """Exact key sets and value formats of an entry header."""
    header = fields.header_dict(value, HEADER_KEYS)
    fields.literal(header["v"], VERSION)
    fields.literal(header["enc_alg"], ENC_ALG)
    fields.uuid(header["id"])
    fields.uuid(header["target"])
    fields.time(header["ts"])
    kind = header["kind"]
    if not isinstance(kind, str) or kind not in META_KEYS:
        fail("header_invalid")
    _check_meta(kind, header["meta"])
    return header


def box_info(recipient: str, header: dict[str, object]) -> bytes:
    """The HPKE `info` of one box: `P || "deploy-entry\\0" || recipient || "\\0" || canonical(header)`."""
    return P + LABEL_ENTRY + recipient.encode("ascii") + b"\0" + canonical(header)


def _boxes(kind: str, value: object) -> dict[str, bytes]:
    if not isinstance(value, dict) or frozenset(value) != RECIPIENTS[kind]:
        fail("header_invalid")
    boxes: dict[str, bytes] = {}
    for name in sorted(value):
        raw = b64u_decode(value[name])
        if len(raw) < MIN_BOX_BYTES:
            fail("header_invalid")
        boxes[name] = raw
    return boxes


def check_entry(
    entry: object, *, kind: str, target: str, now: datetime | None = None
) -> tuple[dict[str, object], dict[str, bytes]]:
    """What the hub checks before it stores an entry of an endpoint of `kind` for `target` (it opens nothing).

    Exact key sets, formats, the endpoint's kind and target, exactly the boxes of the kind, each at least 48 bytes,
    and for a proposal with `now` (naive UTC) a `not_after` after `now` and at most 24 hours and 5 minutes ahead.
    """
    data = require_keys(entry, ENTRY_KEYS)
    header = check_header(data["header"])
    if header["kind"] != kind or header["target"] != target:
        fail("header_invalid")
    boxes = _boxes(kind, data["boxes"])
    if kind == "proposal" and now is not None:
        meta = require_keys(header["meta"], META_KEYS[kind])
        not_after = parse_second_time(meta["not_after"])
        if not_after <= now or not_after > now + MAX_VALIDITY + MAX_SKEW:
            fail("header_invalid")
    return header, boxes


def _check_body(kind: str, body: object) -> dict[str, object]:
    data = require_keys(body, BODY_KEYS[kind])
    fields.literal(data["v"], VERSION)
    sig = data["sig"]
    if not isinstance(sig, str):
        fail("header_invalid")
    sshsig.blob_of_armored(sig)
    if "text" in data and not is_gate_text(data["text"], MAX_TEXT[kind]):
        fail("header_invalid")
    return data


def is_gate_text(text: object, limit: int) -> bool:
    """Printable ASCII with LF line ends and a final LF, at most `limit` bytes (the gate's rule for its texts)."""
    if not isinstance(text, str) or not text.endswith("\n") or len(text) > limit:
        return False
    return all(c == "\n" or " " <= c <= "~" for c in text)


def seal_entry(
    header: object,
    body: dict[str, object],
    recipients: dict[str, bytes],
    ephemerals: dict[str, X25519PrivateKey] | None = None,
) -> dict[str, object]:
    """Seal `body` to every recipient of the header's kind (`recipients`: name -> 32-byte X25519 public key).

    `ephemerals` fixes the HPKE ephemeral keys for the shared vectors only.
    """
    checked = check_header(header)
    kind = str(checked["kind"])
    if frozenset(recipients) != RECIPIENTS[kind]:
        fail("header_invalid")
    _check_body(kind, body)
    plaintext = body_json(body)
    fixed = ephemerals or {}
    boxes: dict[str, str] = {}
    for name in sorted(recipients):
        sealed = hpke.seal(recipients[name], box_info(name, checked), plaintext, fixed.get(name))
        boxes[name] = b64u_encode(sealed)
    entry: dict[str, object] = {"header": checked, "boxes": boxes}
    if len(canonical(entry)) > MAX_BODY_BYTES:
        fail("size_exceeded")
    return entry


def open_entry(entry: object, recipient: str, key: X25519PrivateKey) -> tuple[dict[str, object], dict[str, object]]:
    """Open the box of `recipient` with its X25519 private key; returns `(header, body)`.

    The caller then checks the signature inside the body (ADR-849 section 3.4, "Checks of a reader after opening");
    `verify_device_body` does that for a proposal or a status.
    """
    data = require_keys(entry, ENTRY_KEYS)
    header = check_header(data["header"])
    kind = str(header["kind"])
    boxes = data["boxes"]
    if not isinstance(boxes, dict) or recipient not in RECIPIENTS[kind] or recipient not in boxes:
        fail("header_invalid")
    sealed = b64u_decode(boxes[recipient])
    plaintext = hpke.open_(key, box_info(recipient, header), sealed)
    body = _check_body(kind, parse_json(plaintext))
    return header, body


def verify_device_body(header: dict[str, object], body: dict[str, object], device_sig_raw: bytes) -> str:
    """For a proposal or a status: the device's SSHSIG over `text` in the kind's namespace, and for a proposal that
    `meta.request` is the text's SHA-256; returns the text."""
    kind = str(header["kind"])
    if kind not in ("proposal", "status"):
        fail("header_invalid")
    text = str(body["text"])
    blob = sshsig.blob_of_armored(str(body["sig"]))
    sshsig.verify_ed25519(blob, text.encode("utf-8"), device_sig_raw, NAMESPACES[kind])
    meta = require_keys(header["meta"], META_KEYS[kind])
    if kind == "proposal" and meta["request"] != request_id(text):
        fail("signature_invalid")
    return text


def device_request_text(*, method: str, path: str, target: str, time: str, nonce: str, body: bytes) -> bytes:
    """The text a device signs for one hub request (ADR-849 section 3.6), in the namespace `dfx-deploy-hub`."""
    if method not in METHODS or not PATH_RE.fullmatch(path):
        fail("header_invalid")
    fields.uuid(target)
    parse_second_time(time)
    if not NONCE_RE.fullmatch(nonce):
        fail("header_invalid")
    lines = [
        HUB_REQUEST_VERSION,
        "method " + method,
        "path " + path,
        "target " + target,
        "time " + time,
        "nonce " + nonce,
        "body-sha256 " + hashlib.sha256(body).hexdigest(),
    ]
    return ("\n".join(lines) + "\n").encode("ascii")


def verify_device_request(
    *, method: str, path: str, target: str, time: str, nonce: str, body: bytes, signature: str, device_sig_raw: bytes
) -> None:
    """The signature check of section 3.6: the header `X-Deploy-Signature` verifies with the target's device key in
    `dfx-deploy-hub` over the text rebuilt from the request. Clock and nonce are the route's checks."""
    text = device_request_text(method=method, path=path, target=target, time=time, nonce=nonce, body=body)
    blob = sshsig.blob_of_header(signature)
    sshsig.verify_ed25519(blob, text, device_sig_raw, sshsig.NS_HUB)
